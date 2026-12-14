from odoo import api, models, _
from odoo.exceptions import ValidationError

from ..services.customer_nif import ANONYMOUS_NIFS, normalize_customer_nif, valid_customer_nif
from .nif_lookup import query_nif


class ResPartner(models.Model):
    _inherit = 'res.partner'

    def _check_agt_customer_tax_id(self):
        # 沿用鹏展客户类型、必填及唯一约束；匿名税号不联网，查询故障按 MDC 规则放行。
        checked = set()
        for partner in self:
            if partner.partner_type not in ('customer', 'customer_supplier'):
                continue
            if not valid_customer_nif(partner.vat, partner.country_id.code):
                raise ValidationError(_('Invalid tax ID. Company: 10 digits starting with 5. Individual: 9 digits, 2 letters and 3 digits.'))
            nif = normalize_customer_nif(partner.vat)
            if nif in ANONYMOUS_NIFS or nif in checked:
                continue
            checked.add(nif)
            result = query_nif(nif)
            if result['state'] == 'not_found':
                raise ValidationError(_('Tax ID does not exist. Please verify the customer tax ID.'))
            if result['state'] == 'found' and (result.get('registration_state') or '').strip().casefold() == 'suspenso':
                raise ValidationError(_('This tax ID has been suspended. Please verify the customer tax ID.'))

    @api.model_create_multi
    def create(self, values_list):
        # 新建客户先执行原有必填及唯一检查，再验证官方登记状态。
        partners = super().create(values_list)
        partners._check_agt_customer_tax_id()
        return partners

    def write(self, values):
        # 保存客户资料均查验；纯交易等级更新及唯一键计算不重复访问外部查询。
        result = super().write(values)
        if set(values) - {'customer_rank', 'supplier_rank', 'vat_unique_key'}:
            self._check_agt_customer_tax_id()
        return result
