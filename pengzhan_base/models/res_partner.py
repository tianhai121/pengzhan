from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    partner_type = fields.Selection([
        ('customer', 'Customer'),
        ('supplier', 'Supplier'),
        ('other', 'Other Contact'),
    ], string='Partner Type', default='customer', required=True, index=True)
    partner_code = fields.Char(string='Partner Code', readonly=True, copy=False, index=True)

    _sql_constraints = [
        ('partner_code_unique', 'unique(partner_code)',
         'The partner code must be unique, including archived contacts.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        # 所有新联系人共用全局序列；显式导入编码仍受数据库唯一约束保护。
        sequence = self.env.ref('pengzhan_base.sequence_partner_code')
        prepared = []
        for values in vals_list:
            values = dict(values)
            if not values.get('partner_code'):
                values['partner_code'] = sequence.next_by_id()
            prepared.append(values)
        return super().create(prepared)

    @api.model
    def _backfill_partner_identity(self):
        # 仅补齐升级前未编码的联系人（含归档），按 ID 排序分配编码并归为其他联系人。
        sequence = self.env.ref('pengzhan_base.sequence_partner_code')
        partners = self.with_context(active_test=False).search([('partner_code', '=', False)], order='id')
        for partner in partners:
            partner.write({'partner_type': 'other', 'partner_code': sequence.next_by_id()})
