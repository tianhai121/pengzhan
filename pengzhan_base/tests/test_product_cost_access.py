from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestProductCostAccess(TransactionCase):

    def setUp(self):
        # 构造有、无成本组的产品管理员，区分产品编辑权限与成本读取权限。
        super().setUp()
        self.group = self.env.ref('pengzhan_base.group_product_cost_reader')
        groups = [self.env.ref('base.group_user').id,
                  self.env.ref('stock.group_stock_manager').id,
                  self.env.ref('base.group_system').id]
        self.reader = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Cost Reader Test', 'login': 'test_cost_reader',
            'company_id': self.env.company.id,
            'company_ids': [Command.set(self.env.company.ids)],
            'groups_id': [Command.set(groups + self.group.ids)],
        })
        self.nonreader = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Cost Restricted Test', 'login': 'test_cost_restricted',
            'company_id': self.env.company.id,
            'company_ids': [Command.set(self.env.company.ids)],
            'groups_id': [Command.set(groups)],
        })
        self.product = self.env['product.product'].create({
            'name': 'Cost Tracking Test', 'default_code': 'TEST-COST-TRACK',
            'categ_id': self.env.ref('product.cat_expense').id,
            'standard_price': 10, 'list_price': 20,
        })
        self.env.cr.precommit.run()

    def test_tracking_and_field_access(self):
        # 模板写入三个字段均留旧、新值；无成本组仍能查看价格与编码。
        template = self.product.product_tmpl_id
        template.with_user(self.reader).write({
            'standard_price': 12, 'list_price': 25, 'default_code': 'TEST-COST-UPDATED'})
        self.env.cr.precommit.run()
        tracks = template.message_ids.tracking_value_ids
        self.assertTrue({'standard_price', 'list_price', 'default_code'}.issubset(
            set(tracks.field_id.mapped('name'))))
        for record in (template, self.product):
            self.assertEqual(record.with_user(self.reader).read(['standard_price'])[0]['standard_price'], 12)
            restricted = record.with_user(self.nonreader)
            self.assertNotIn('standard_price', restricted.fields_get())
            with self.assertRaises(AccessError):
                restricted.read(['standard_price'])
            with self.assertRaises(AccessError):
                restricted.write({'standard_price': 99})
            self.assertTrue(restricted.read(['default_code', 'list_price']))
            arch = etree.fromstring(restricted.get_view(view_type='form')['arch'])
            self.assertFalse(arch.xpath('.//field[@name="standard_price"]'))
        cost_tracks = tracks.filtered(lambda track: track.field_id.name == 'standard_price')
        self.assertTrue(cost_tracks)
        self.assertTrue(cost_tracks.with_user(self.reader).read(['old_value_float', 'new_value_float']))
        with self.assertRaises(AccessError):
            cost_tracks.with_user(self.nonreader).read(['new_value_float'])
        messages = template.message_ids.with_user(self.nonreader).message_format()
        self.assertFalse(any(track['fieldName'] == 'standard_price'
                             for message in messages for track in message['trackingValues']))
        allowed_messages = template.message_ids.with_user(self.reader).message_format()
        self.assertTrue(any(track['fieldName'] == 'standard_price'
                            for message in allowed_messages for track in message['trackingValues']))
        template.with_user(self.nonreader).write({'list_price': 30})
        created = self.env['product.product'].with_user(self.nonreader).create({
            'name': 'Cost Restricted Creation', 'default_code': 'TEST-NO-COST-CREATE',
            'categ_id': self.env.ref('product.cat_expense').id,
        })
        self.assertTrue(created)

    def test_variant_cost_and_revocation(self):
        # 变体成本变化也显示在单变体模板；撤销组后字段和日志均立即拒绝读取。
        self.product.with_user(self.reader).standard_price = 13
        self.env.cr.precommit.run()
        tracks = self.product.product_tmpl_id.message_ids.tracking_value_ids.filtered(
            lambda track: track.field_id.name == 'standard_price')
        self.assertTrue(tracks)
        self.reader.groups_id = [Command.unlink(self.group.id)]
        with self.assertRaises(AccessError):
            self.product.with_user(self.reader).read(['standard_price'])
        with self.assertRaises(AccessError):
            tracks.with_user(self.reader).read(['new_value_float'])

    def test_tracking_company_boundary(self):
        # 共享产品的成本变化只向拥有对应公司访问权的成本组成员展示。
        other = self.env['res.company'].create({'name': 'Cost Tracking Other Company'})
        product = self.product.with_company(other)
        product.standard_price = 77
        self.env.cr.precommit.run()
        tracks = product.message_ids.tracking_value_ids.filtered(
            lambda track: track.field_id.name == 'standard_price'
            and track.cost_company_id == other)
        self.assertTrue(tracks)
        with self.assertRaises(AccessError):
            tracks.with_user(self.reader).read(['new_value_float'])
        self.assertFalse(tracks.with_user(self.reader).sudo()._tracking_value_format())
        self.reader.company_ids = [Command.link(other.id)]
        self.assertTrue(tracks.with_user(self.reader).read(['new_value_float']))
        self.assertTrue(tracks.with_user(self.reader).sudo()._tracking_value_format())

    def test_pos_loader_cost_visibility(self):
        # 收银商品加载按成本组裁剪字段，防止普通收银员加载时报权限错误或收到成本。
        session = self.env['pos.session'].new({})
        allowed = session.with_user(self.reader)._loader_params_product_product()
        denied = session.with_user(self.nonreader)._loader_params_product_product()
        self.assertIn('standard_price', allowed['search_params']['fields'])
        self.assertNotIn('standard_price', denied['search_params']['fields'])

    def test_cost_fields_and_export(self):
        # 验证移动单价等成本字段权限、缓存及关联导出和撤权行为。
        protected = {
            'sale.order.line': ['purchase_price', 'margin', 'margin_percent'],
            'sale.order': ['margin', 'margin_percent'],
            'pos.order.line': ['total_cost', 'margin', 'margin_percent'],
            'pos.order': ['margin', 'margin_percent'],
            'sale.report': ['margin'],
            'report.pos.order': ['margin'],
            'account.invoice.report': ['price_margin', 'inventory_value'],
            'stock.valuation.layer': ['unit_cost', 'value', 'remaining_value', 'price_diff_value', 'description'],
            'stock.quant': ['value'],
            'stock.move': ['price_unit'],
            'stock.report': ['stock_value', 'valuation'],
            'stock.landed.cost': ['amount_total'],
            'stock.landed.cost.lines': ['price_unit'],
            'stock.valuation.adjustment.lines': ['former_cost', 'final_cost', 'additional_landed_cost'],
        }
        for model, names in protected.items():
            with self.subTest(model=model):
                self.assertEqual(set(self.env[model].with_user(self.reader).fields_get(names)), set(names))
                restricted = self.env[model].with_user(self.nonreader)
                self.assertFalse(restricted.fields_get(names))
                for name in names:
                    with self.assertRaises(AccessError):
                        restricted.check_field_access_rights('read', [name])
        self.product.with_user(self.reader).read(['avg_cost', 'standard_price'])
        self.reader.groups_id = [Command.unlink(self.group.id)]
        with self.assertRaises(AccessError):
            self.product.with_user(self.reader)._export_rows([['avg_cost']])
        with self.assertRaises(AccessError):
            self.product.with_user(self.reader)._export_rows([['product_tmpl_id', 'standard_price']])

    def test_move_price_access(self):
        # 拆分与超收保留价格，直接读取、写入和缓存后的导出仍需成本组。
        move = self.env['stock.move'].create({
            'name': 'Cost Test', 'product_id': self.product.id, 'product_uom_qty': 2,
            'location_id': self.env.ref('stock.stock_location_suppliers').id,
            'location_dest_id': self.env.ref('stock.stock_location_stock').id,
            'price_unit': 12,
        })
        restricted = move.with_user(self.nonreader).with_context(pz_move_price=True)
        for prepare in (restricted._prepare_move_split_vals, restricted._prepare_extra_move_vals):
            move.invalidate_recordset(['price_unit'])
            self.assertEqual(prepare(1)['price_unit'], 12)
        with self.assertRaises(AccessError):
            restricted.read(['price_unit'])
        with self.assertRaises(AccessError):
            restricted.write({'price_unit': 20})
        with self.assertRaises(AccessError):
            restricted._export_rows([['price_unit']])
        self.assertEqual(move.with_user(self.reader).read(['price_unit'])[0]['price_unit'], 12)

    def test_cost_aggregates_and_actions(self):
        # 移动单价、特殊汇总和返回金额的公开方法均须拒绝无成本组的库存管理员。
        restricted = self.nonreader.with_user(self.nonreader).env
        with self.assertRaises(AccessError):
            restricted['stock.move'].read_group([], ['amount:sum(price_unit)'], [])
        with self.assertRaises(AccessError):
            restricted['stock.move']._export_rows([['price_unit']])
        for field in ['stock_value:sum', 'amount:sum(valuation)']:
            with self.assertRaises(AccessError):
                restricted['stock.report'].read_group([], [field], [])
        with self.assertRaises(AccessError):
            restricted['stock.quant'].read_group([], ['value:sum'], [])
        with self.assertRaises(AccessError):
            restricted['stock.landed.cost'].get_valuation_lines()
        with self.assertRaises(AccessError):
            restricted['ir.property'].search_multi('standard_price', 'product.product', '>', 0)
        with self.assertRaises(AccessError):
            self.product.with_user(self.nonreader).action_revaluation()
        self.assertTrue(self.product.with_user(self.reader).action_revaluation())
