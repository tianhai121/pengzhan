from odoo import fields, models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    # 使用独立存储值保留历史货柜号；原生欠单复制时继续带入。
    container_number = fields.Char(string='Container Number')

    def _pz_purchase_receipts(self):
        # 排除客户退货、跨仓接收、手工接收及供应商退货。
        return self.filtered(lambda p: p.picking_type_code == 'incoming'
                             and p.location_id.usage == 'supplier' and p.purchase_id)

    def _check_backorder(self):
        # 不符合条件的单据不弹欠单对话框。
        return super(StockPicking, self._pz_purchase_receipts())._check_backorder()

    def _action_done(self):
        # 即使跳过向导或批量验证，也只为采购接收保留未完成数量。
        if self.env.context.get('cancel_backorder'):
            return super()._action_done()
        receipts = self._pz_purchase_receipts()
        others = self - receipts
        if others:
            super(StockPicking, others.with_context(cancel_backorder=True))._action_done()
        return super(StockPicking, receipts)._action_done() if receipts else True
