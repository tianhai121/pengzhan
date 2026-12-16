from odoo import _, api, models
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _pz_block_confirmation(self):
        # 全部用户只允许报价，包括门户签收、POS 转单和导入。
        raise UserError(_('Only quotations are allowed. Sales orders cannot be confirmed.'))

    def action_confirm(self):
        # 在原生确认触发交货、采购等副作用之前阻止。
        self._pz_block_confirmation()
        return super().action_confirm()

    @api.model_create_multi
    def create(self, vals_list):
        # 对直接创建和上下文默认值同样校验。
        default = self.default_get(['state']).get('state')
        if any(vals.get('state', default) == 'sale' for vals in vals_list):
            self._pz_block_confirmation()
        return super().create(vals_list)

    def write(self, vals):
        # 已确认的历史订单可继续读取和处理，禁止其他状态转为销售订单。
        if vals.get('state') == 'sale' and any(order.state != 'sale' for order in self):
            self._pz_block_confirmation()
        return super().write(vals)

    def action_open_discount_wizard(self):
        # 报价单仅允许逐行录入折扣，禁止通过动作打开整单向导。
        raise UserError(_('Only line discounts are allowed.'))

    def _has_to_be_signed(self):
        # 关闭门户中会触发自动确认的报价签署。
        return False

    def _has_to_be_paid(self):
        # 报价不发起在线收款，避免付款成功后无法确认。
        return False


class SaleOrderDiscount(models.TransientModel):
    _inherit = 'sale.order.discount'

    def action_apply_discount(self):
        # 同时阻止已有向导或接口直接应用固定金额、整单或批量折扣。
        raise UserError(_('Only line discounts are allowed.'))
