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

    def _has_to_be_signed(self):
        # 关闭门户中会触发自动确认的报价签署。
        return False

    def _has_to_be_paid(self):
        # 报价不发起在线收款，避免付款成功后无法确认。
        return False

    @api.constrains('partner_id')
    def _check_partner_tax_id(self):
        # 导入或接口指定客户时同样阻止使用历史空税号客户。
        self.partner_id._check_customer_tax_id()
