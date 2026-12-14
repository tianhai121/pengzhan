from odoo import _, api, fields, models
from odoo.exceptions import UserError


class AccountJournal(models.Model):
    _inherit = "account.journal"

    agt_sequence_id = fields.Many2one('ir.sequence', string='AGT Invoice Sequence', check_company=True, copy=False)
    agt_refund_sequence_id = fields.Many2one('ir.sequence', string='AGT Credit Note Sequence', check_company=True, copy=False)


    def _agt_validate_selected_sequence(self, sequence, binding_type, required=False):
        """共享序列仍校验批准状态、公司、活动环境及票种，不限制单一日记账归属。"""
        self.ensure_one()
        series = sequence.agt_series_id if sequence else self.env["agt.series"]
        if not series:
            if required:
                label = _("sales invoice") if binding_type == "invoice" else _("return invoice")
                raise UserError(_(
                    "Select an approved AGT %(label)s sequence on journal %(journal)s.",
                    label=label,
                    journal=self.display_name,
                ))
            return series
        config = self.company_id._agt_upload_config(required=False)
        if not config:
            raise UserError(_(
                "Configure an active AGT environment before binding an AGT sequence."
            ))
        if series.state != "approved" or series.series_status not in ("A", "U"):
            raise UserError(_("Only an approved AGT series can be selected on a journal."))
        if series.company_id != self.company_id:
            raise UserError(_("The AGT series and journal must belong to the same company."))
        if series.environment != config.environment:
            raise UserError(_(
                "The AGT series does not belong to the company's active environment."
            ))
        if binding_type == "invoice" and series.document_type not in ("FT", "FR"):
            raise UserError(_("The sales invoice sequence must use AGT document type FT or FR."))
        if binding_type == "refund" and series.document_type != "NC":
            raise UserError(_("The return invoice sequence must use AGT document type NC."))
        return series

    def _agt_prevent_return_to_temporary_sequence(self, values):
        """在写入前阻止已采用 AGT 的销售或退货位置退回普通临时序列。"""
        for journal in self.filtered(lambda item: item.type == "sale"):
            for field_name in ("agt_sequence_id", "agt_refund_sequence_id"):
                if field_name not in values or not journal[field_name].agt_series_id:
                    continue
                new_sequence = self.env["ir.sequence"].browse(values[field_name]).exists()
                if not new_sequence.agt_series_id:
                    raise UserError(_(
                        "Journal %(journal)s already uses an AGT sequence and cannot return to a temporary sequence.",
                        journal=journal.display_name,
                    ))

    def _agt_write_current_series_bindings(self):
        """追加共享系列的日记账关系，保留首个归属及换系列后的历史，不重置号码。"""
        for journal in self.filtered(lambda item: item.type == "sale"):
            slots = (
                (journal.agt_sequence_id, "invoice"),
                (journal.agt_refund_sequence_id, "refund"),
            )
            for sequence, binding_type in slots:
                series = journal._agt_validate_selected_sequence(
                    sequence, binding_type, required=False,
                )
                if not series:
                    continue
                self.env.cr.execute(
                    "SELECT id FROM agt_series WHERE id = %s FOR UPDATE", [series.id]
                )
                series.invalidate_recordset(["journal_id", "journal_ids", "binding_type"])
                journal._agt_validate_selected_sequence(sequence, binding_type, required=False)
                links = [(4, journal.id)]
                if series.journal_id:
                    links.append((4, series.journal_id.id))
                series.sudo().write({
                    "journal_id": series.journal_id.id or journal.id,
                    "journal_ids": links, "binding_type": binding_type,
                })
        return True

    @api.model_create_multi
    def create(self, values_list):
        """创建日记账后登记其已选择的 AGT 序列，不改变原有自动创建临时序列流程。"""
        journals = super().create(values_list)
        journals._agt_write_current_series_bindings()
        return journals

    def write(self, values):
        """允许随时切换到另一批准系列，并在保存后更新当前系列的日记账归属。"""
        self._agt_prevent_return_to_temporary_sequence(values)
        result = super().write(values)
        if {"agt_sequence_id", "agt_refund_sequence_id", "company_id", "type"} & set(values):
            self._agt_write_current_series_bindings()
        return result
