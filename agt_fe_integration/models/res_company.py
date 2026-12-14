from odoo import _, fields, models
from odoo.exceptions import UserError


class ResCompany(models.Model):
    _inherit = "res.company"

    agt_config_ids = fields.One2many("agt.config", "company_id", readonly=True)

    def _agt_upload_config(self, required=False):
        """从独立 AGT 配置中取得公司唯一的活动环境，不在标准公司资料中保存开关。"""
        self.ensure_one()
        configs = self.env["agt.config"].sudo().search([
            ("company_id", "=", self.id),
            ("active", "=", True),
        ], order="id", limit=2)
        if len(configs) > 1:
            raise UserError(_("Only one active AGT configuration is allowed for each issuer company."))
        if required and not configs:
            raise UserError(_("Configure an active AGT environment for this issuer company first."))
        return configs[:1]
