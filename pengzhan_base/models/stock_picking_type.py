from odoo import api, models


class StockPickingType(models.Model):
    _inherit = 'stock.picking.type'

    @api.onchange('code')
    def _onchange_backorder_policy(self):
        # 只有收货类型可以询问，实际是否为采购由收货单判定。
        self.create_backorder = 'ask' if self.code == 'incoming' else 'never'

    @api.model_create_multi
    def create(self, vals_list):
        # 即使导入或上下文指定其他默认值，非收货类型也不能生成欠单。
        for vals in vals_list:
            if vals.get('code', self.env.context.get('default_code')) != 'incoming':
                vals['create_backorder'] = 'never'
        return super().create(vals_list)

    def write(self, vals):
        # 批量编辑时分别保留接收策略并约束其他类型。
        if 'code' not in vals and 'create_backorder' not in vals:
            return super().write(vals)
        others = self.filtered(lambda t: vals.get('code', t.code) != 'incoming')
        if others:
            super(StockPickingType, others).write(dict(vals, create_backorder='never'))
        return super(StockPickingType, self - others).write(vals) if self - others else True
