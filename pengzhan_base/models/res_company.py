from odoo import api, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    @api.model_create_multi
    def create(self, vals_list):
        # 公司自动创建的联系人属于系统主体，默认归为其他而非交易客户。
        companies = super(ResCompany, self.with_context(default_partner_type='other')).create(vals_list)
        return companies.with_env(self.env)
