from odoo import api, fields, models


class AgtExemptionReason(models.Model):
    _name = "agt.exemption.reason"
    _description = "AGT Exemption Reason"

    name = fields.Char(string="Reason", required=True, translate=True)
    code = fields.Char(string="Code", required=True)
    _sql_constraints = [("code_unique", "unique(code)", "The exemption code must be unique.")]

    @api.depends("code", "name")
    def _compute_display_name(self):
        """同时显示免税代码和原因，便于税率配置时准确选择。"""
        for reason in self:
            reason.display_name = "[%s] %s" % (reason.code, reason.name)


class AccountTax(models.Model):
    _inherit = "account.tax"

    exemption_reason = fields.Many2one("agt.exemption.reason", string="Exemption Reason")
