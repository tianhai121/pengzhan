import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class IrSequence(models.Model):
    _inherit = "ir.sequence"

    agt_series_id = fields.Many2one(
        "agt.series", string="AGT Authorized Series", copy=False,
        check_company=True, ondelete="restrict", index=True,
    )

    _sql_constraints = [
        (
            "agt_series_unique",
            "unique(agt_series_id)",
            "An AGT authorized series can only control one Odoo sequence.",
        ),
    ]

    @api.constrains("agt_series_id", "company_id")
    def _check_agt_series_company(self):
        """保证授权系列和实际取号序列属于同一公司。"""
        for sequence in self:
            if sequence.agt_series_id and sequence.agt_series_id.company_id != sequence.company_id:
                raise ValidationError(_("The AGT series and Odoo sequence must belong to the same company."))

    @api.constrains("agt_series_id", "company_id", "name", "prefix")
    def _check_agt_series_identity(self):
        """锁定 AGT 序列的公司、名称和前缀，避免人工修改后生成不合规单号。"""
        for sequence in self.filtered("agt_series_id"):
            series = sequence.agt_series_id
            expected_name = "%s %s" % (series.document_type, series.series_code)
            expected_prefix = "%s %s/" % (series.document_type, series.series_code)
            if sequence.name != expected_name or sequence.prefix != expected_prefix:
                raise ValidationError(_(
                    "An AGT sequence must keep the authorized name and prefix: %(name)s.",
                    name=expected_name,
                ))

    def _agt_document_number(self, value):
        """从 AGT 单独号码或完整单据号末尾提取正整数。"""
        match = re.search(r"([0-9]+)\s*$", value or "")
        return int(match.group(1)) if match else 0

    def _agt_authorized_limit(self):
        """综合 AGT 最后号码与授权数量取得最保守的可用上限。"""
        self.ensure_one()
        series = self.agt_series_id
        if not series:
            return 0
        limits = []
        last_number = self._agt_document_number(series.last_document_no)
        if last_number:
            limits.append(last_number)
        first_number = self._agt_document_number(series.first_document_no)
        authorized_quantity = self._agt_document_number(series.authorized_quantity)
        if first_number and authorized_quantity:
            limits.append(first_number + authorized_quantity - 1)
        return min(limits) if limits else 0

    def _agt_lock_and_check_limit(self, sequence_date=None, date_range=None):
        """锁定授权序列及当前日期区间，并在消费号码前原子检查上限。"""
        self.ensure_one()
        if not self.agt_series_id:
            return True
        self.env.cr.execute("SELECT id FROM ir_sequence WHERE id=%s FOR UPDATE", [self.id])
        self.invalidate_recordset()
        limit = self._agt_authorized_limit()
        if not limit:
            raise UserError(_("The AGT series has no valid authorized upper limit."))
        current = self.number_next_actual
        if self.use_date_range:
            item = date_range
            if not item:
                selected_date = sequence_date or self.env.context.get(
                    "ir_sequence_date", fields.Date.today()
                )
                item = self.env["ir.sequence.date_range"].search([
                    ("sequence_id", "=", self.id),
                    ("date_from", "<=", selected_date),
                    ("date_to", ">=", selected_date),
                ], limit=1)
                if not item:
                    item = self._create_date_range_seq(selected_date)
            self.env.cr.execute(
                "SELECT id FROM ir_sequence_date_range WHERE id=%s FOR UPDATE", [item.id]
            )
            item.invalidate_recordset()
            current = item.number_next_actual
        if current > limit:
            raise UserError(_(
                "AGT series %(series)s is exhausted at document number %(limit)s.",
                series=self.agt_series_id.series_code,
                limit=limit,
            ))
        return True

    def _next(self, sequence_date=None):
        """在标准取号前检查 AGT 授权上限，主票和退货序列共用该入口。"""
        self.ensure_one()
        if self.agt_series_id and not self.env.context.get("agt_limit_checked"):
            self._agt_lock_and_check_limit(sequence_date=sequence_date)
            checked = self.with_context(agt_limit_checked=True)
            return super(IrSequence, checked)._next(sequence_date=sequence_date)
        return super()._next(sequence_date=sequence_date)


class IrSequenceDateRange(models.Model):
    _inherit = "ir.sequence.date_range"

    def _next(self):
        """保护直接日期区间取号入口，防止绕过母序列的 AGT 授权限额。"""
        self.ensure_one()
        if self.sequence_id.agt_series_id and not self.env.context.get("agt_limit_checked"):
            self.sequence_id._agt_lock_and_check_limit(date_range=self)
            checked = self.with_context(agt_limit_checked=True)
            return super(IrSequenceDateRange, checked)._next()
        return super()._next()
