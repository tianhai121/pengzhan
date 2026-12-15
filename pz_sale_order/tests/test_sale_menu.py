from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestSaleMenu(TransactionCase):

    def test_sales_navigation(self):
        # 管理员在普通及调试模式都只保留报价、客户和原有产品及配置入口。
        menus = self.env['ir.ui.menu'].with_user(self.env.ref('base.user_admin'))
        for debug in (False, True):
            loaded = menus.load_menus(debug)
            for name in ('menu_sale_order', 'report_sales_team', 'menu_sale_invoicing',
                         'menu_sale_order_invoice', 'menu_sale_report'):
                self.assertNotIn(self.env.ref('sale.' + name).id, loaded)
            for name in ('sale_order_menu', 'menu_sale_quotations', 'res_partner_menu',
                         'product_menu_catalog', 'menu_sale_config'):
                self.assertIn(self.env.ref('sale.' + name).id, loaded)

    def test_confirmation_buttons(self):
        # 草稿及已发送报价的两个确认按钮都应隐藏。
        form = self.env['sale.order'].get_view(self.env.ref('sale.view_order_form').id, 'form')
        buttons = etree.fromstring(form['arch']).xpath("//button[@name='action_confirm']")
        self.assertEqual(len(buttons), 2)
        self.assertTrue(all(button.get('invisible') in ('1', 'True') for button in buttons))
