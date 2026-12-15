from odoo import models


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    def _load_menus_blacklist(self):
        # 仅隐藏库存作业下的补货分组、补货报表及手动调度入口，保留产品补货和自动调度。
        return super()._load_menus_blacklist() + [
            self.env.ref('stock.menu_stock_procurement').id,
            self.env.ref('stock.menu_reordering_rules_replenish').id,
            self.env.ref('stock.menu_procurement_compute').id,
        ]
