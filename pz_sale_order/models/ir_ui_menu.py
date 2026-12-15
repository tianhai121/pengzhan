from odoo import models


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    def _load_menus_blacklist(self):
        # 所有用户隐藏销售专属入口及子菜单，保留订单父菜单下的报价单和客户。
        hidden = super()._load_menus_blacklist()
        roots = [
            self.env.ref(xmlid).id for xmlid in (
                'sale.menu_sale_order', 'sale.report_sales_team',
                'sale.menu_sale_invoicing', 'sale.menu_sale_report',
            )
        ]
        return hidden + self.search([('id', 'child_of', roots)]).ids
