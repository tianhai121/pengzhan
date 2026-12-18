from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPurchaseAdvance(TransactionCase):

    def setUp(self):
        # 使用事务内订单和无税商品验证金额边界，不占用真实采购订单。
        super().setUp()
        vendor = self.env['res.partner'].create({'name': 'Test Advance', 'partner_type': 'supplier'})
        product = self.env['product.product'].create({
            'name': 'Test Advance Item', 'default_code': 'QA-ADV-ITEM', 'detailed_type': 'consu',
            'categ_id': self.env.ref('product.cat_expense').id,
        })
        self.assertEqual(product.purchase_method, 'purchase')
        self.order = self.env['purchase.order'].create({
            'partner_id': vendor.id,
            'order_line': [Command.create({'product_id': product.id, 'product_qty': 10,
                                           'price_unit': 100, 'taxes_id': [Command.clear()]})],
        })
        self.order.button_confirm()

    def _bill(self, method='regular', **values):
        # 按照真实向导返回的动作获取草稿。
        wizard = self.env['pz.purchase.bill.wizard'].create({
            'order_id': self.order.id, 'method': method, **values})
        return self.env['account.move'].browse(wizard.action_create()['res_id'])

    def _post_bill(self, bill):
        # 模拟会计按实际账单日期过账。
        bill.invoice_date = fields.Date.today()
        bill.action_post()

    def test_advances_and_partial_deduction(self):
        # 多次预付款、部分开单、剩余抵扣及防重复开单。
        first = self._bill('fixed', amount=200)
        self.assertEqual(first.amount_total, 200)
        self.assertEqual(first.invoice_line_ids.account_id.code, '112300')
        self.assertFalse(first.invoice_line_ids.tax_ids)
        self.assertEqual(self.order.order_line.qty_to_invoice, 10)
        with self.assertRaises(UserError):
            self._bill()
        with self.assertRaises(UserError):
            self._bill('percent', percentage=90)
        second = self._bill('percent', percentage=30)
        self.assertEqual(second.amount_total, 300)
        self._post_bill(first)
        self._post_bill(second)
        regular = self._bill()
        self.assertEqual(regular.amount_total, 500)
        item = regular.invoice_line_ids.filtered('purchase_line_id')
        regular.write({'invoice_line_ids': [Command.update(item.id, {'quantity': 3})]})
        self.assertEqual(regular.amount_total, 0)
        self._post_bill(regular)
        final = self._bill()
        self.assertEqual(final.amount_total, 500)
        self.assertEqual(self.order.invoice_count, 4)
        self.assertEqual(self.order.order_line.qty_to_invoice, 0)
        with self.assertRaises(UserError):
            self._bill('fixed', amount=1)

    def test_print_and_cancel(self):
        # 草稿与已付清账单禁止打印，验证精简版签字区及取消后释放额度。
        bill = self._bill('fixed', amount=1000)
        with self.assertRaises(UserError):
            bill.action_pz_print_payment()
        bill.button_cancel()
        self.assertEqual(self.order._pz_remaining(), 1000)
        advance = self._bill('percent', percentage=100)
        self._post_bill(advance)
        self.assertEqual(advance.action_pz_print_payment()['report_type'], 'qweb-pdf')
        report = self.env.ref('pengzhan_base.action_vendor_payment_sheet')
        html, _ = report._render_qweb_html(report.report_name, advance.ids)
        self.assertIn(b'charset="utf-8"', html)
        self.assertIn(self.order.name.encode(), html)
        self.assertIn(b'Payment Date', report.env['report.pengzhan_base.vendor_payment_sheet']
                      .with_context(lang='en_US')._pz_labels()['paydate'].encode())
        self.assertIn('付款日期'.encode(), html)
        self.assertIn('接收人'.encode(), html)
        for removed in ('到期日', '供应商参考号', '本次实付', '复核人', '出纳', '内部付款依据'):
            self.assertNotIn(removed.encode(), html)
        regular = self._bill()
        self._post_bill(regular)
        with self.assertRaises(UserError):
            regular.action_pz_print_payment()
        with self.assertRaises(UserError):
            report._render_qweb_html(report.report_name, regular.ids)

    def test_cancelled_advance_and_invalid_amount(self):
        # 无效金额与已取消预付款不应影响正常开单。
        for amount in (0, -10, 1001):
            with self.assertRaises(UserError):
                self._bill('fixed', amount=amount)
        self._bill('fixed', amount=50).button_cancel()
        self.assertEqual(self._bill().amount_total, 1000)

    def test_regular_only(self):
        # 没有预付款时直接沿用原生订单开单。
        bill = self._bill()
        self.assertEqual(bill.amount_total, 1000)
        self.assertEqual(bill.invoice_line_ids.purchase_line_id, self.order.order_line)

    def test_purchase_price_lock(self):
        # 单价按四位精度校验，直接写行、账单命令和导入创建均不能绕过，数量仍可分次调整。
        self.order.order_line.price_unit = 123.4567
        bill = self._bill()
        line = bill.invoice_line_ids
        self.assertAlmostEqual(line.price_unit, 123.4567, places=4)
        with self.assertRaises(ValidationError):
            line.write({'price_unit': 123.4568})
        with self.assertRaises(ValidationError):
            bill.write({'invoice_line_ids': [Command.update(line.id, {'price_unit': 60000})]})
        with self.assertRaises(ValidationError):
            bill.copy({'invoice_line_ids': [Command.create(dict(
                self.order.order_line._prepare_account_move_line(), price_unit=1, quantity=1))]})
        line.quantity = 4
        self._post_bill(bill)
        self.assertEqual(self.order.order_line.qty_to_invoice, 6)

    def test_stale_price_and_rebill_after_receipt(self):
        # 已收货的旧草稿不能按旧价过账；取消后重新开单按新价，不覆盖已完成移动。
        receipt = self._receive()
        old = self._bill()
        old.invoice_date = fields.Date.today()
        # 先完成草稿日期的延迟重算，模拟采购员在另一笔操作中改价。
        self.env.flush_all()
        self.order.order_line.price_unit = 115
        with self.assertRaises(ValidationError):
            old.action_post()
        old.button_cancel()
        fresh = self._bill()
        self.assertEqual(fresh.invoice_line_ids.price_unit, 115)
        self._post_bill(fresh)
        self.assertEqual(receipt.move_ids.price_unit, 100)
        self.assertEqual(fresh.amount_total, 1150)

    def _receive(self):
        # 按订单全量确认收货，使用真实库存移动触发开单量计算。
        receipt = self.order.picking_ids
        receipt.move_ids.quantity = 10
        receipt.button_validate()
        self.assertEqual(receipt.state, 'done')
        return receipt

    def _return(self, picking, qty, update=True):
        # 通过原生退货向导生成退货或补发，等待验收前不计入有效数量。
        wizard = self.env['stock.return.picking'].create({'picking_id': picking.id})
        wizard.product_return_moves.write({'quantity': qty, 'to_refund': update})
        result = self.env['stock.picking'].browse(wizard._create_returns()[0])
        before = self.order.order_line.qty_to_invoice
        result.move_ids.quantity = qty
        self.assertEqual(self.order.order_line.qty_to_invoice, before)
        result.button_validate()
        self.assertEqual(result.state, 'done')
        return result

    def test_partial_return_and_replacement(self):
        # 未勾选更新数量也要扣减，补发后只恢复实际补发部分。
        receipt = self._receive()
        returned = self._return(receipt, 4, update=False)
        self.assertFalse(returned.move_ids.to_refund)
        self.assertEqual(self.order.order_line.qty_to_invoice, 6)
        self.assertEqual(self.order._pz_remaining(), 600)
        with self.assertRaises(UserError):
            self._bill('fixed', amount=601)
        self._return(returned, 2)
        self.assertEqual(self.order.order_line.qty_to_invoice, 8)
        self.assertEqual(self.order._pz_remaining(), 800)
        self.assertEqual(self._bill().amount_total, 800)

    def test_full_return_without_bill(self):
        # 没有账单的整单退货不产生退款，也不能预付。
        self._return(self._receive(), 10)
        self.assertEqual(self.order.order_line.qty_to_invoice, 0)
        self.assertFalse(self.order.pz_refund_required)
        self.assertEqual(self.order._pz_remaining(), 0)
        with self.assertRaises(UserError):
            self._bill()
        with self.assertRaises(UserError):
            self._bill('percent', percentage=10)

    def test_refund_only_after_return(self):
        # 已开票后退货仅允许冲回超开数量，退款后不能重复开票。
        receipt = self._receive()
        self._post_bill(self._bill())
        self._return(receipt, 4)
        self.assertTrue(self.order.pz_refund_required)
        with self.assertRaises(UserError):
            self._bill()
        with self.assertRaises(UserError):
            self._bill('fixed', amount=1)
        refund = self.env['account.move'].browse(self.order.action_pz_create_refund()['res_id'])
        self.assertEqual(refund.move_type, 'in_refund')
        self.assertEqual(refund.amount_total, 400)
        self._post_bill(refund)
        self.assertEqual(self.order.order_line.qty_to_invoice, 0)
        self.assertEqual(self.order._pz_remaining(), 0)
        with self.assertRaises(UserError):
            self.order.action_pz_create_refund()
