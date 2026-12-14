from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPosInvoiceRequired(TransactionCase):

    def setUp(self):
        # 所有收银和会计记录均在事务测试中回滚，不使用真实营业会话。
        super().setUp()
        self.customer = self.env.ref('pengzhan_base.partner_client_final')
        self.config = self.env['pos.config'].create({'name': 'Required Invoice Test'})
        self.session = self.env['pos.session'].create({'config_id': self.config.id})
        self.product = self.env['product.product'].create({
            'name': 'Required Invoice Test', 'default_code': 'TEST-POS-INVOICE',
            'detailed_type': 'service', 'categ_id': self.env.ref('product.cat_expense').id,
            'taxes_id': [Command.clear()],
        })

    def _payload(self, partner_id=False):
        # 模拟旧前端显式取消开票的同步载荷，检验服务端是否仍然生成发票。
        method = self.config.payment_method_ids.filtered(lambda m: m.type != 'pay_later')[:1]
        self.assertTrue(method)
        return {'data': {
            'name': 'Required Invoice Test', 'user_id': self.env.uid,
            'pos_session_id': self.session.id, 'sequence_number': 1,
            'partner_id': partner_id, 'date_order': fields.Datetime.to_string(fields.Datetime.now()),
            'fiscal_position_id': False, 'pricelist_id': self.config.pricelist_id.id,
            'amount_paid': 100, 'amount_total': 100, 'amount_tax': 0, 'amount_return': 0,
            'to_invoice': False,
            'lines': [[0, 0, {'product_id': self.product.id, 'qty': 1, 'price_unit': 100,
                             'price_subtotal': 100, 'price_subtotal_incl': 100,
                             'tax_ids': [[6, 0, []]]}]],
            'statement_ids': [[0, 0, {'amount': 100, 'name': fields.Datetime.now(),
                                     'payment_method_id': method.id}]],
        }}

    def test_customer_required_and_draft_allowed(self):
        # 无客户和已不存在客户均在付款前拒绝，匿名草稿仍可保存。
        for partner_id in (False, 2147483647):
            with self.assertRaises(UserError):
                self.env['pos.order']._process_order(self._payload(partner_id), False, False)
        order_id = self.env['pos.order']._process_order(self._payload(), True, False)
        order = self.env['pos.order'].browse(order_id)
        self.assertEqual(order.state, 'draft')
        self.assertFalse(order.account_move)

    def test_payment_always_creates_invoice(self):
        # 正常客户付款走原生开票与记账流程，显式关闭标记不能绕过且不修改传入字典。
        payload = self._payload(self.customer.id)
        order_id = self.env['pos.order']._process_order(payload, False, False)
        order = self.env['pos.order'].browse(order_id)
        self.assertTrue(order.to_invoice)
        self.assertEqual(order.state, 'invoiced')
        self.assertEqual(order.account_move.state, 'posted')
        self.assertEqual(order.account_move.partner_id, self.customer)
        self.assertEqual(order.account_move.amount_total, 100)
        self.assertFalse(payload['data']['to_invoice'])

    def test_default_customer_loaded(self):
        # 客户标识来自外部 ID；加载结果不重复且包含客户类型和税号。
        config = self.session._get_pos_ui_pos_config(self.session._loader_params_pos_config())
        self.assertEqual(config['pengzhan_client_final_id'], self.customer.id)
        rows = self.session._get_pos_ui_res_partner(self.session._loader_params_res_partner())
        default = [row for row in rows if row['id'] == self.customer.id]
        self.assertEqual(len(default), 1)
        self.assertEqual(default[0]['partner_type'], 'customer')
        self.assertTrue(default[0]['vat'])
