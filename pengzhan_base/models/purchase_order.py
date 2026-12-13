from odoo import fields, models


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    container_number = fields.Char(string='Container Number')

    def _prepare_picking(self):
        # 创建收货单时保存采购单货柜号，后续分批收货沿用原生建单流程。
        values = super()._prepare_picking()
        values['container_number'] = self.container_number
        return values

    def write(self, values):
        # 修改或清空货柜号时同步待收货单，已完成、已取消以及出库单不回写。
        result = super().write(values)
        if 'container_number' in values:
            for order in self:
                receipts = order.picking_ids.filtered(
                    lambda picking: picking.picking_type_code == 'incoming'
                    and picking.state not in ('done', 'cancel')
                )
                receipts.write({'container_number': order.container_number})
        return result
