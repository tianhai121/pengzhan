from odoo import models


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    def _load_menus_blacklist(self):
        # 所有用户隐藏备餐打印机入口，保留打印配置、收银单据和其他模块的菜单限制。
        return super()._load_menus_blacklist() + [
            self.env.ref('point_of_sale.menu_pos_preparation_printer').id,
        ]
