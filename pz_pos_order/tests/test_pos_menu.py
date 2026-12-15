from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPosMenu(TransactionCase):

    def test_order_lines_after_orders(self):
        # 订单行紧跟订单，菜单只提供只读列表。
        menus = self.env['ir.ui.menu'].with_user(self.env.ref('base.user_admin')).load_menus(False)
        children = menus[self.env.ref('point_of_sale.menu_point_of_sale').id]['children']
        index = children.index(self.env.ref('point_of_sale.menu_point_ofsale').id)
        self.assertEqual(children[index + 1], self.env.ref('pz_pos_order.menu_pos_order_lines').id)
        action = self.env.ref('pz_pos_order.action_pos_order_lines')
        self.assertEqual(action.view_mode, 'tree')
        self.assertEqual(action.res_model, 'pos.order.line')

    def test_printer_menu(self):
        # 管理员在普通和调试模式都保留订单、会话、付款、客户，只隐藏准备打印机。
        menus = self.env['ir.ui.menu'].with_user(self.env.ref('base.user_admin'))
        for debug in (False, True):
            loaded = menus.load_menus(debug)
            self.assertNotIn(self.env.ref('point_of_sale.menu_pos_preparation_printer').id, loaded)
            for name in ('menu_point_ofsale', 'menu_pos_session_all', 'menu_pos_payment',
                         'menu_point_of_sale_customer'):
                self.assertIn(self.env.ref('point_of_sale.' + name).id, loaded)
