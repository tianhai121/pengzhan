from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestContainer(TransactionCase):
    def setUp(self):
        # 在事务内使用本公司的实时计价类别和两仓，测试数据不会保留。
        super().setUp()
        self.vendor = self.env['res.partner'].create({'name': 'Container QA', 'partner_type': 'supplier'})
        self.md, self.gc = [self.env['stock.warehouse'].search([
            ('company_id', '=', self.env.company.id), ('code', '=', code)]) for code in ('MD', 'GC')]
        cat = self.env['product.category'].search([]).filtered(
            lambda c: c.property_valuation == 'real_time' and c.property_cost_method in ('average', 'fifo'))[:1]
        self.product = self.env['product.product'].create({
            'name': 'Container QA', 'detailed_type': 'product', 'default_code': 'QA-BOX', 'categ_id': cat.id})
        self.freight = self.env.ref('pengzhan_base.product_international_freight').product_variant_id

    def _order(self, wh, number='QA-BOX'):
        # 创建订单并由原生采购流程生成收货单。
        order = self.env['purchase.order'].create({
            'partner_id': self.vendor.id, 'container_number': number, 'picking_type_id': wh.in_type_id.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_qty': 3,
                                           'price_unit': 100, 'taxes_id': [Command.clear()]})]})
        order.button_confirm()
        return order.picking_ids

    def _bill(self, amount):
        # 创建有供应商来源的实际费用账单。
        return self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': self.vendor.id, 'invoice_date': fields.Date.today(),
            'pz_expense_container': 'qa-box', 'invoice_line_ids': [Command.create({
                'product_id': self.freight.id, 'price_unit': amount, 'quantity': 1,
                'is_landed_costs_line': True, 'tax_ids': [Command.clear()]})]})

    def test_release(self):
        # 两仓同柜、两笔费用确认均不入库，整柜放行才计价，同时支持同号复用。
        a, b = self._order(self.md), self._order(self.gc)
        a.button_validate()
        first, second = self._bill(60), self._bill(30)
        first.action_post()
        first.button_create_landed_costs()
        cost = first.landed_costs_ids
        with self.assertRaises(ValidationError):
            cost.button_validate()
        b.button_validate()
        cost.button_validate()
        self.assertEqual(cost.picking_ids, a | b)
        with self.assertRaises(ValidationError):
            cost.action_pz_release()
        second.action_post()
        with self.assertRaises(ValidationError):
            cost.action_pz_release()
        second.button_create_landed_costs()
        second.landed_costs_ids.button_validate()
        self.assertTrue(cost.pz_confirmed)
        self.assertFalse(cost.account_move_id)
        self.assertFalse((a | b).move_ids.stock_valuation_layer_ids)
        self.assertEqual(self.product.qty_available, 0)
        self.assertEqual(self.product.value_svl, 0)
        self.assertTrue(a.pz_arrival_at)
        with self.assertRaises(ValidationError):
            a.move_ids.write({'product_uom_qty': 2})
        user = new_test_user(self.env, login='box_keeper',
                             groups='stock.group_stock_manager,pengzhan_base.group_product_cost_reader')
        with self.assertRaises(AccessError):
            cost.with_user(user).action_pz_release()
        with self.assertRaises(AccessError):
            cost.pz_batch_id.with_user(user).write({'open_number': False})
        other = self.env['res.company'].create({'name': 'Container QA Other'})
        with self.assertRaises(AccessError):
            self.env['pz.container.batch'].with_user(user)._attach(other, 'QA-BOX')
        group = self.env.ref('account.group_account_user')
        user.write({'groups_id': [Command.link(group.id)]})
        self.assertTrue(user.has_group('account.group_account_user'))
        user.write({'groups_id': [Command.unlink(group.id)]})
        with self.assertRaises(AccessError):
            cost.with_user(user).action_pz_release()
        cost.action_pz_release()
        for receipt in (a, b):
            self.assertEqual(receipt.state, 'done')
            self.assertFalse(receipt.pz_release_id)
            wh = receipt.picking_type_id.warehouse_id
            self.assertEqual(receipt.location_dest_id, wh.lot_stock_id)
            self.assertEqual(self.product.with_context(location=wh.lot_stock_id.id).qty_available, 3)
            self.assertEqual(self.product.with_context(location=wh._pz_hold_location().id).qty_available, 0)
        self.assertAlmostEqual(self.product.value_svl, 690)
        with self.assertRaises(ValidationError):
            cost.action_pz_release()
        with self.assertRaises(ValidationError):
            self.env['stock.return.picking'].with_context(
                active_model='stock.picking', active_id=a.id, active_ids=a.ids).create({}).create_returns()
        self.assertNotEqual(self._order(self.md).purchase_id.pz_batch_id, cost.pz_batch_id)

    def test_guards(self):
        # 少收、退货、直接占用、无实际账单和篡改金额都不允许。
        p = self._order(self.md)
        p.move_ids.quantity = 2
        with self.assertRaises(ValidationError):
            p.with_context(skip_backorder=True).button_validate()
        p.move_ids.quantity = 3
        p.button_validate()
        self.assertTrue(p.location_dest_id.pz_hold)
        self.assertEqual(p.state, 'assigned')
        with self.assertRaises(ValidationError):
            self.env['stock.return.picking'].with_context(
                active_model='stock.picking', active_id=p.id, active_ids=p.ids).create({}).create_returns()
        with self.assertRaises(ValidationError):
            self.env['stock.quant']._update_available_quantity(self.product, p.location_dest_id, -1)
        with self.assertRaises(ValidationError):
            self.env['stock.quant']._update_reserved_quantity(self.product, p.location_dest_id, 1)
        bill = self._bill(60)
        bill.button_create_landed_costs()
        cost = bill.landed_costs_ids
        with self.assertRaises(ValidationError):
            cost.button_validate()
        bill.action_post()
        cost.cost_lines.price_unit = 61
        with self.assertRaises(ValidationError):
            cost.button_validate()

    def test_arrival_isolation(self):
        # 已有库存的平均价在待分摊期间不变；确认结果被改动则整笔放行回滚。
        old = self._order(self.gc, False)
        old.button_validate()
        p = self._order(self.md)
        p.purchase_id.order_line.price_unit = 200
        p.button_validate()
        bill = self._bill(60)
        bill.action_post()
        bill.button_create_landed_costs()
        cost = bill.landed_costs_ids
        cost.button_validate()
        self.assertEqual(self.product.standard_price, 100)
        self.assertEqual(self.product.qty_available, 3)
        self.assertEqual(self.product.value_svl, 300)
        self.assertFalse(p.move_ids.account_move_ids)
        cost.valuation_adjustment_lines.additional_landed_cost = 65
        # assertRaisesRegex 不带 Odoo 的保存点，显式模拟浏览器请求失败时的事务回滚。
        with self.assertRaisesRegex(ValidationError, 'Receipt values changed'), self.env.cr.savepoint():
            cost.with_context(lang='en_US').action_pz_release()
        self.assertEqual(p.state, 'assigned')
        self.assertEqual(self.product.value_svl, 300)
        cost.compute_landed_cost()
        self.assertFalse(cost.pz_confirmed)
        cost.button_validate()
        cost.action_pz_release()
        self.assertEqual(self.product.value_svl, 960)
        self.assertEqual(cost.account_move_id.state, 'posted')

    def test_issue_before_release(self):
        # 同商品门店到货且已确认费用时，工厂领用仍按旧成本计入项目；全部在测试事务内回滚。
        self._order(self.gc, False).button_validate()
        receipt = self._order(self.md)
        receipt.purchase_id.order_line.price_unit = 200
        receipt.button_validate()
        bill = self._bill(60)
        bill.action_post()
        bill.button_create_landed_costs()
        cost = bill.landed_costs_ids
        cost.button_validate()
        operation = self.env['stock.picking.type'].search([
            ('warehouse_id', '=', self.gc.id), ('sequence_code', '=', 'LY')], limit=1)
        project = self.env['account.analytic.account'].create({
            'name': 'Container QA', 'plan_id': next(self.env['account.analytic.plan']._get_all_plans()).id})
        keeper = new_test_user(self.env, login='arrival_keeper', groups='stock.group_stock_user')
        self.gc.pz_keeper_ids = [Command.link(keeper.id)]
        src, dst = self.gc.lot_stock_id, operation.default_location_dest_id
        issue = self.env['stock.picking'].create({
            'picking_type_id': operation.id, 'pz_project_id': project.id,
            'location_id': src.id, 'location_dest_id': dst.id,
            'move_ids': [Command.create({
                'product_id': self.product.id, 'name': 'Container QA', 'product_uom_qty': 1,
                'location_id': src.id, 'location_dest_id': dst.id})]})
        issue.action_pz_submit()
        issue.with_user(keeper).action_pz_dispatch()
        self.assertEqual(issue.move_ids.stock_valuation_layer_ids.value, -100)
        expense = issue.move_ids.account_move_ids.line_ids.filtered('analytic_distribution')
        self.assertEqual(expense.analytic_distribution, {str(project.id): 100.0})
        self.assertEqual(expense.debit, 100)
        self.assertEqual(self.product.value_svl, 200)
        cost.action_pz_release()
        self.assertEqual(self.product.value_svl, 860)
        self.assertEqual(expense.debit, 100)

    def test_issue_bins(self):
        # 只在下级货架有库存时跨两货位领用，分次退料应按原顺序还原并继承项目。
        p = self._order(self.gc, False)
        first, second = self.env['stock.location'].create([
            {'name': name, 'location_id': self.gc.lot_stock_id.id} for name in ('A1', 'A2')])
        p.move_line_ids.write({'quantity': 1, 'location_dest_id': first.id})
        self.env['stock.move.line'].create(dict(p.move_ids._prepare_move_line_vals(),
                                               quantity=2, location_dest_id=second.id))
        p.button_validate()
        op = self.env['stock.picking.type'].search([
            ('warehouse_id', '=', self.gc.id), ('sequence_code', '=', 'LY')], limit=1)
        project = self.env['account.analytic.account'].create({
            'name': 'Bin QA', 'plan_id': next(self.env['account.analytic.plan']._get_all_plans()).id})
        keeper = new_test_user(self.env, login='bin_keeper', groups='stock.group_stock_user')
        self.gc.pz_keeper_ids = [Command.link(keeper.id)]
        src, dst = self.gc.lot_stock_id, op.default_location_dest_id
        issue = self.env['stock.picking'].create({
            'picking_type_id': op.id, 'pz_project_id': project.id,
            'location_id': src.id, 'location_dest_id': dst.id,
            'move_ids': [Command.create({
                'product_id': self.product.id, 'name': 'Bin QA', 'product_uom_qty': 3,
                'location_id': src.id, 'location_dest_id': dst.id})]})
        issue.action_pz_submit()
        issue.with_user(keeper).action_pz_dispatch()
        self.assertEqual(issue.move_line_ids.location_id, first | second)
        original = issue.move_line_ids.sorted('id')[0]
        for qty in (0.5, 2.5):
            wizard = self.env['stock.return.picking'].with_context(
                active_model='stock.picking', active_id=issue.id, active_ids=issue.ids).create({})
            wizard.product_return_moves.quantity = qty
            back = self.env['stock.picking'].browse(wizard.create_returns()['res_id'])
            back.action_pz_submit()
            back.with_user(keeper).action_pz_receive()
            self.assertEqual(back.pz_project_id, project)
            if qty == 0.5:
                self.assertEqual(back.move_line_ids.location_dest_id, original.location_id)
                self.assertEqual(self.product.with_context(location=original.location_id.id).qty_available, qty)
        self.assertEqual(self.product.with_context(location=first.id).qty_available, 1)
        self.assertEqual(self.product.with_context(location=second.id).qty_available, 2)

    def test_storage_bins(self):
        # 分货位到货时只计实物，放行后按相同位置计入正式库存；禁止跨仓与确认后改动。
        p = self._order(self.md)
        first, second = self.env['stock.location'].create([
            {'name': name, 'location_id': self.md.lot_stock_id.id} for name in ('Bin1', 'Bin2')])
        line = p.move_line_ids
        self.assertEqual(line.pz_storage_id, self.md.lot_stock_id)
        with self.assertRaises(ValidationError):
            line.pz_storage_id = self.gc.lot_stock_id
        line.write({'quantity': 1, 'pz_storage_id': first.id})
        self.env['stock.move.line'].create(dict(p.move_ids._prepare_move_line_vals(),
                                               quantity=2, pz_storage_id=second.id))
        p.button_validate()
        with self.assertRaises(ValidationError):
            line.pz_storage_id = second
        self.assertEqual(self.product.pz_pending_qty, 3)
        self.assertEqual(self.product.pz_physical_qty, 3)
        self.assertEqual(self.product.with_context(location=first.id).pz_pending_qty, 1)
        self.assertEqual(self.product.with_context(warehouse=self.gc.id).pz_pending_qty, 0)
        bill = self._bill(60)
        bill.action_post()
        bill.button_create_landed_costs()
        cost = bill.landed_costs_ids
        cost.button_validate()
        cost.action_pz_release()
        self.assertEqual(self.product.pz_pending_qty, 0)
        self.assertEqual(self.product.pz_physical_qty, 3)
        self.assertEqual(self.product.with_context(location=first.id).qty_available, 1)
        self.assertEqual(self.product.with_context(location=second.id).qty_available, 2)
        self.assertEqual(self.product.value_svl, 360)

    def test_normal(self):
        # 无柜采购仍走正式库，带柜多编号阻止保存。
        p = self._order(self.gc, False)
        self.assertEqual(p.location_dest_id, self.gc.lot_stock_id)
        p.button_validate()
        self.assertEqual(p.state, 'done')
        with self.assertRaises(ValidationError):
            self._order(self.md, 'AB / CD')
