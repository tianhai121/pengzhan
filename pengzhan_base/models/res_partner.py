from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ResPartner(models.Model):
    _inherit = 'res.partner'

    partner_type = fields.Selection([
        ('customer', 'Customer'),
        ('supplier', 'Supplier'),
        ('customer_supplier', 'Customer/Supplier'),
        ('other', 'Other'),
    ], string='Partner Type', default='customer', required=True, index=True)
    partner_code = fields.Char(string='Partner Code', readonly=True, copy=False, index=True)
    vat_unique_key = fields.Char(string='Normalized Tax ID', compute='_compute_vat_unique_key',
                                store=True, copy=False)

    _sql_constraints = [
        ('partner_code_unique', 'unique(partner_code)',
         'The partner code must be unique, including archived contacts.'),
        ('vat_unique', 'unique(vat_unique_key)',
         'The Tax ID must be unique, including archived contacts.'),
    ]

    @api.model
    def default_get(self, fields_list):
        # 客户表单默认安哥拉葡语；显式语言上下文及其他联系人类型沿用原生规则。
        values = super().default_get(fields_list)
        partner_type = values.get('partner_type') or super().default_get(['partner_type']).get('partner_type')
        if ('lang' in fields_list and 'default_lang' not in self.env.context
                and partner_type in ('customer', 'customer_supplier')):
            values['lang'] = 'pt_AO'
        return values

    @api.depends('vat')
    def _compute_vat_unique_key(self):
        # 空税号不占唯一值；非空税号按首尾去空格及大写后的值全库校验。
        for partner in self:
            partner.vat_unique_key = (partner.vat or '').strip().upper() or False

    def _check_customer_tax_id(self):
        # 历史空值升级时保留，但客户创建、编辑或用于交易时必须补齐。
        for partner in self:
            if partner.partner_type in ('customer', 'customer_supplier') and not (partner.vat or '').strip():
                raise ValidationError(_('A Tax ID is required for customers and customer/suppliers.'))

    @api.model
    def _customer_selection_domain(self):
        # 销售与 POS 共用可选客户范围，排除历史缺税号客户。
        return [('partner_type', 'in', ['customer', 'customer_supplier']),
                ('vat_unique_key', '!=', False)]

    @api.model_create_multi
    def create(self, vals_list):
        # 新客户未指定语言时用安哥拉葡语；共用编码序列并保留税号检查。
        sequence = self.env.ref('pengzhan_base.sequence_partner_code')
        default_type = self.default_get(['partner_type']).get('partner_type')
        prepared = []
        for values in vals_list:
            values = dict(values)
            values.pop('vat_unique_key', None)
            if values.get('partner_type', default_type) in ('customer', 'customer_supplier'):
                values.setdefault('lang', self.env.context.get('default_lang', 'pt_AO'))
            if not values.get('partner_code'):
                values['partner_code'] = sequence.next_by_id()
            prepared.append(values)
        partners = super().create(prepared)
        partners._check_customer_tax_id()
        return partners

    def write(self, values):
        # 普通编辑也检查历史缺税号客户；禁止接口手填计算键绕过税号唯一约束。
        values = dict(values)
        values.pop('vat_unique_key', None)
        result = super().write(values)
        self._check_customer_tax_id()
        return result

    @api.model
    def _backfill_partner_identity(self):
        # 仅补齐升级前未编码的联系人（含归档），按 ID 排序分配编码并归为其他联系人。
        sequence = self.env.ref('pengzhan_base.sequence_partner_code')
        partners = self.with_context(active_test=False).search([('partner_code', '=', False)], order='id')
        for partner in partners:
            partner.write({'partner_type': 'other', 'partner_code': sequence.next_by_id()})
