from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPosInvoiceRequired(TransactionCase):

    def setUp(self):
        # 测试商品系统单价与旧同步样本的 100 对齐，所有记录随事务回滚。
        super().setUp()
        self.customer = self.env.ref('pengzhan_base.partner_client_final')
        self.config = self.env['pos.config'].create({'name': 'Required Invoice Test'})
        self.session = self.env['pos.session'].create({'config_id': self.config.id})
        self.product = self.env['product.product'].create({
            'name': 'Required Invoice Test', 'default_code': 'TEST-POS-INVOICE',
            'detailed_type': 'service', 'categ_id': self.env.ref('product.cat_expense').id,
            'taxes_id': [Command.clear()], 'list_price': 100,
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

    def test_legacy_ticket_export(self):
        # 混合加载空号、非标准号、正常号，不能修改历史单据或复用同一前端标识。
        orders = self.env['pos.order'].create([
            dict(session_id=self.session.id, partner_id=self.customer.id, pos_reference=ref,
                 amount_total=0, amount_tax=0, amount_paid=0, amount_return=0)
            for ref in (False, 'Old ticket', 'Order 00001-002-0003')
        ])
        rows = orders.export_for_ui()
        self.assertEqual([r['name'] for r in rows], [orders[0].name, 'Old ticket', 'Order 00001-002-0003'])
        self.assertEqual(len({r['uid'] for r in rows}), 3)
        self.assertEqual(rows[2]['uid'], '00001-002-0003')
        self.assertFalse(orders[0].pos_reference)

    def test_default_customer_loaded(self):
        # 客户标识来自外部 ID；加载结果不重复且包含客户类型和税号。
        config = self.session._get_pos_ui_pos_config(self.session._loader_params_pos_config())
        self.assertEqual(config['pengzhan_client_final_id'], self.customer.id)
        rows = self.session._get_pos_ui_res_partner(self.session._loader_params_res_partner())
        default = [row for row in rows if row['id'] == self.customer.id]
        self.assertEqual(len(default), 1)
        self.assertEqual(default[0]['partner_type'], 'customer')
        self.assertTrue(default[0]['vat'])

    def test_price_and_discount_limits(self):
        # 从原生同步入口验证上限、越界、手改价、伪造价格表和退款引用。
        orders = self.env['pos.order']
        self.assertEqual(self.product.pos_max_discount, 0)
        for value in (-1, 1.234, 100.01):
            with self.assertRaises(ValidationError):
                self.product.product_tmpl_id.pos_max_discount = value
        for limit, changes in [(0, {'discount': 1}), (5, {'discount': 5.01}),
                               (5, {'discount': -1}), (5, {'price_unit': 99}), (5, {'price_unit': 101})]:
            self.product.product_tmpl_id.pos_max_discount = limit
            payload = self._payload(self.customer.id)
            payload['data']['lines'][0][2].update(changes)
            with self.assertRaises(ValidationError), self.cr.savepoint():
                orders._process_order(payload, False, False)
        other = self.env['product.pricelist'].create({'name': 'Other POS Test'})
        payload = self._payload(self.customer.id)
        payload['data']['pricelist_id'] = other.id
        with self.assertRaises(ValidationError), self.cr.savepoint():
            orders._process_order(payload, True, False)
        payload = self._payload(self.customer.id)
        data = payload['data']
        data.update(amount_total=95, amount_paid=95)
        data['statement_ids'][0][2]['amount'] = 95
        data['lines'][0][2].update(discount=5, price_subtotal=95, price_subtotal_incl=95)
        sale = orders.browse(orders._process_order(payload, False, False))
        self.assertEqual(sale.account_move.amount_total, 95)
        self.product.product_tmpl_id.write({'pos_max_discount': 0, 'list_price': 120})
        with self.assertRaises(ValidationError):
            sale.lines.price_unit = 120
        refund = self._payload(self.customer.id)
        row = refund['data']['lines'][0][2]
        row.update(qty=-1, refunded_orderline_id=sale.lines.id, discount=5,
                   price_subtotal=-95, price_subtotal_incl=-95)
        refund['data'].update(amount_total=-95, amount_paid=-95)
        refund['data']['statement_ids'][0][2]['amount'] = -95
        for field, value in [('price_unit', 99), ('discount', 4), ('qty', 1)]:
            original = row[field]
            row[field] = value
            with self.assertRaises(ValidationError), self.cr.savepoint():
                orders._process_order(refund, False, False)
            row[field] = original
        credit = orders.browse(orders._process_order(refund, False, False))
        self.assertEqual(credit.account_move.move_type, 'out_refund')
        self.assertEqual(credit.account_move.amount_total, 95)

    def test_quotation_line_discount_policy(self):
        # 报价行创建、直接编辑和更换产品均不可突破同一个产品折扣上限。
        self.product.product_tmpl_id.pos_max_discount = 5
        order = self.env['sale.order'].create({'partner_id': self.customer.id})
        lines = self.env['sale.order.line']
        vals = dict(order_id=order.id, product_id=self.product.id, price_unit=100, discount=5)
        line = lines.create(vals)
        self.assertEqual(line.price_subtotal, 95)
        other = self.product.copy({'default_code': 'TEST-NO-DISCOUNT', 'pos_max_discount': 0})
        for changes in [{'discount': 5.01}, {'discount': -1}, {'price_unit': -1},
                        {'product_uom_qty': -1}, {'product_id': other.id, 'discount': 5}]:
            with self.assertRaises(ValidationError), self.cr.savepoint():
                line.write(changes)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            lines.create(dict(vals, discount=6))
        with self.assertRaises(UserError):
            order.action_open_discount_wizard()
        for mode in ('so_discount', 'amount', 'sol_discount'):
            wizard = self.env['sale.order.discount'].create({
                'sale_order_id': order.id, 'discount_type': mode,
            })
            with self.assertRaises(UserError):
                wizard.action_apply_discount()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['pos.config'].create({'name': 'No global discount', 'module_pos_discount': True})

    def test_daily_discount_and_order_numbers(self):
        # 两笔同折扣销售合并，原价行分列，退款复用原价并冲减优惠和实收。
        self.product.product_tmpl_id.pos_max_discount = 5
        orders = self.env['pos.order']
        for index, rate in enumerate([5, 5, 0, 5], 1):
            payload = self._payload(self.customer.id)
            data = payload['data']
            row = data['lines'][0][2]
            amount = (100 - rate) * (-1 if index == 4 else 1)
            if index == 4:
                row.update(qty=-1, refunded_orderline_id=orders[0].lines.id)
            row.update(discount=rate, price_subtotal=amount, price_subtotal_incl=amount)
            data.update(name='Line discount %s' % index, sequence_number=index,
                        amount_paid=amount, amount_total=amount)
            data['statement_ids'][0][2]['amount'] = amount
            orders |= orders.browse(orders._process_order(payload, False, False))
        report = self.env['report.point_of_sale.report_saledetails']
        values = report._get_report_values(self.session.ids)
        rows = {row['discount']: row for row in values['products'][0]['products']}
        self.assertEqual(rows[5]['order_numbers'], sorted(orders[:2].mapped('name')))
        self.assertEqual(rows[5]['discount_amount'], 10)
        self.assertEqual(rows[0]['order_numbers'], [orders[2].name])
        refund = values['refund_products'][0]['products'][0]
        self.assertEqual(refund['order_numbers'], [orders[3].name])
        self.assertEqual(refund['discount_amount'], -5)
        self.assertEqual(values['discount_number'], 3)
        self.assertEqual(values['gross_sales'], 200)
        self.assertEqual(values['discount_amount'], 5)
        self.assertEqual(values['net_sales'], 195)
        self.assertEqual(values['payment_total'], 195)

    def test_order_line_search(self):
        # 核对日期和编码分组、单价与折扣不累加、部分编码匹配及变体改码后的同步。
        orders = self.env['pos.order']
        order = orders.browse(orders._process_order(self._payload(self.customer.id), True, False))
        order.date_order = '2025-03-14 11:00:00'
        lines = self.env['pos.order.line'].with_context(tz='UTC')
        domain = [('order_id', '=', order.id), ('pz_sku', 'ilike', 'pos-inv'),
                  ('pz_order_date', '>=', '2025-03-14'), ('pz_order_date', '<', '2025-03-15')]
        self.assertEqual(lines.search(domain), order.lines)
        self.assertEqual(order.lines.pz_unit_price, order.lines.price_unit)
        self.assertEqual(order.lines.pz_discount, order.lines.discount)
        for name in ('pz_unit_price', 'pz_discount'):
            self.assertFalse(lines._fields[name].group_operator)
        groups = lines._read_group(domain, ['pz_order_date:day', 'pz_sku'], ['qty:sum'])
        self.assertEqual(groups, [(fields.Datetime.to_datetime('2025-03-14'), self.product.default_code, 1)])
        self.product.default_code = 'UPDATED-SKU'
        self.assertFalse(lines.search(domain))
        self.assertEqual(order.lines.pz_sku, 'UPDATED-SKU')

    def test_discount_editor_roles(self):
        # 独立验证产品可编辑用户的授权、撤权及变体写入，管理员也不能绕过收银上限。
        groups = self.env.ref('base.group_user') | self.env.ref('stock.group_stock_manager')
        user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'POS Discount Test', 'login': 'pz_pos_discount_test',
            'groups_id': [Command.set(groups.ids)],
        })
        template = self.product.product_tmpl_id.with_user(user)
        for role in ('sales_team.group_sale_manager', 'point_of_sale.group_pos_manager'):
            group = self.env.ref(role)
            user.write({'groups_id': [Command.link(group.id)]})
            template.write({'pos_max_discount': 5.25})
            self.assertEqual(template.pos_max_discount, 5.25)
            user.write({'groups_id': [Command.unlink(group.id)]})
            with self.assertRaises(AccessError):
                template.write({'pos_max_discount': 0})
            with self.assertRaises(AccessError):
                self.product.with_user(user).write({'pos_max_discount': 100})
