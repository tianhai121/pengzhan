from odoo import _, api, models
from odoo.exceptions import ValidationError


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    @api.constrains('move_id', 'display_type', 'product_id')
    def _check_vendor_bill_product(self):
        """直接新增或修改账单行时也要求产品，排除小节、备注和自动会计行。"""
        for line in self:
            if (line.display_type == 'product' and not line.product_id
                    and line.move_id.move_type == 'in_invoice'):
                raise ValidationError(_('Select a product on every regular vendor bill line.'))


class AccountMove(models.Model):
    _inherit = 'account.move'

    @api.constrains('move_type')
    def _check_vendor_bill_type_change(self):
        """单据转换成供应商账单时复查未改动的原有明细。"""
        self.filtered(lambda move: move.move_type == 'in_invoice').invoice_line_ids._check_vendor_bill_product()

    def _post(self, soft=True):
        """过账前拦截升级前保存的缺产品草稿，不追溯修改历史凭证。"""
        self._check_vendor_bill_type_change()
        return super()._post(soft=soft)
