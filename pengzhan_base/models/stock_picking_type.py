from odoo import api, models


class StockPickingType(models.Model):
    _inherit = 'stock.picking.type'

    @api.onchange('code')
    def _onchange_backorder_policy(self):
        # 仅在新建表单切换类型时调整默认值，接收沿用标准的“询问”。
        if not self._origin and 'default_create_backorder' not in self.env.context:
            self.create_backorder = 'ask' if self.code == 'incoming' else 'never'

    @api.model_create_multi
    def create(self, vals_list):
        # 仓库自动生成和批量导入不会触发表单联动，保留显式传入的策略。
        if 'default_create_backorder' not in self.env.context:
            for vals in vals_list:
                if vals.get('code', self.env.context.get('default_code')) != 'incoming':
                    vals.setdefault('create_backorder', 'never')
        return super().create(vals_list)
