from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestStockMenu(TransactionCase):

    def test_operations_menu(self):
        # 管理员在普通和调试模式下仍能使用调拨和调整，不显示补货和手动调度。
        menus = self.env['ir.ui.menu'].with_user(self.env.ref('base.user_admin'))
        for debug in (False, True):
            loaded = menus.load_menus(debug)
            for name in ('menu_stock_procurement', 'menu_reordering_rules_replenish', 'menu_procurement_compute'):
                self.assertNotIn(self.env.ref('stock.' + name).id, loaded)
            for name in ('menu_stock_transfers', 'menu_stock_adjustments'):
                self.assertIn(self.env.ref('stock.' + name).id, loaded)

    def test_product_replenish(self):
        # 验证产品表单仍绑定原补货向导，不实际创建采购或库存移动。
        action = self.env.ref('stock.action_product_replenish')
        self.assertEqual(action.res_model, 'product.replenish')
        form = self.env['product.template'].with_user(self.env.ref('base.user_admin')).get_view(
            self.env.ref('product.product_template_only_form_view').id, 'form')
        buttons = etree.fromstring(form['arch']).xpath("//button[@type='action' and @name=$id]", id=str(action.id))
        self.assertTrue(buttons)
