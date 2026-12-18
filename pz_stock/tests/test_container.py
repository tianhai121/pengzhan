from odoo import Command, fields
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
        # 带柜号按普通采购收货，直接按两条原生明细入库，不再等待费用或整柜放行。
        p = self._order(self.md, 'BOX-A / BOX-B')
        self.assertEqual(p.container_number, 'BOX-A / BOX-B')
        self.assertEqual(p.location_dest_id, self.md.lot_stock_id)
        first, second = self.env['stock.location'].create([
            {'name': name, 'location_id': self.md.lot_stock_id.id} for name in ('Bin1', 'Bin2')])
        p.move_line_ids.write({'quantity': 1, 'location_dest_id': first.id})
        self.env['stock.move.line'].create(dict(p.move_ids._prepare_move_line_vals(),
                                               quantity=2, location_dest_id=second.id))
        p.button_validate()
        self.assertEqual(p.state, 'done')
        self.assertEqual(self.product.with_context(location=first.id).qty_available, 1)
        self.assertEqual(self.product.with_context(location=second.id).qty_available, 2)
        self.assertEqual(self.product.value_svl, 300)

    def test_native_landed_cost(self):
        # 两单同柜可独立收货，库存经理仍可给已入库的一单按原生方式追加运费。
        receipt, other = self._order(self.md), self._order(self.gc)
        receipt.button_validate()
        self.assertEqual(receipt.state, 'done')
        self.assertEqual(other.state, 'assigned')
        bill = self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': self.vendor.id, 'invoice_date': fields.Date.today(),
            'invoice_line_ids': [Command.create({
                'product_id': self.freight.id, 'price_unit': 60, 'quantity': 1,
                'is_landed_costs_line': True, 'tax_ids': [Command.clear()]})]})
        bill.action_post()
        bill.button_create_landed_costs()
        cost = bill.landed_costs_ids
        cost.picking_ids = receipt
        cost.compute_landed_cost()
        cost.button_validate()
        self.assertEqual(cost.state, 'done')
        self.assertEqual(cost.account_move_id.state, 'posted')
        self.assertEqual(self.product.value_svl, 360)

    def test_normal(self):
        # 无柜号收货继续使用标准目的库位。
        p = self._order(self.gc, False)
        self.assertEqual(p.location_dest_id, self.gc.lot_stock_id)
        p.button_validate()
        self.assertEqual(p.state, 'done')
