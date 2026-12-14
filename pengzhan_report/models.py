from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class PartnerBank(models.Model):
    _inherit = "res.partner.bank"

    conta = fields.Char(string="Local Account Number")
    show_on_invoice = fields.Boolean(
        string="Show on Invoice", default=False, copy=False,
        help="Print this company account on invoices and quotations.",
    )


class AccountJournal(models.Model):
    _inherit = "account.journal"

    @api.constrains("invoice_sequence_id", "credit_sequence_id", "company_id", "type")
    def _pz_check_standard_sequences(self):
        """复用安哥拉会计模块已有字段，禁止跨公司或将授权序列当作普通序列使用。"""
        for journal in self.filtered(lambda j: j.type == "sale"):
            journal._pz_validate_sequences(journal.invoice_sequence_id | journal.credit_sequence_id)

    def _pz_validate_sequences(self, sequences):
        """保存时检查所选序列，实际取号时只复核本票种，避免另一序列归档影响开票。"""
        self.ensure_one()
        for sequence in sequences:
            if not sequence.active or sequence.company_id != self.company_id or sequence.agt_series_id:
                raise ValidationError(_("Select an active non-AGT sequence belonging to the journal company."))


class AccountMove(models.Model):
    _inherit = "account.move"

    pz_first_posted_at = fields.Datetime(string="First Posting Time", readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        """防止导入、复制和上下文默认值伪造首次过账时间。"""
        return super().create([
            dict(vals, pz_first_posted_at=False) for vals in vals_list
        ])

    def write(self, vals):
        """保护首次过账时间，在 Odoo 最终确认过账时取号，草稿和延期过账不消耗号码。"""
        if "pz_first_posted_at" in vals:
            raise AccessError(_("Posting time is managed automatically."))
        if vals.get("state") == "posted" and vals.get("posted_before"):
            for move in self.filtered(lambda m: m.state == "draft" and not m.posted_before
                                      and m.move_type in ("out_invoice", "out_refund") and not m.agt_series_id):
                move._pz_assign_standard_number()
        return super().write(vals)

    def _pz_assign_standard_number(self):
        """按票种优先保留 AGT 取号；普通序列按会计日期选择年份和区间，未配置则交给原生逻辑。"""
        self.ensure_one()
        journal = self.journal_id
        refund = self.move_type == "out_refund"
        if journal.type != "sale" or self._agt_sequence_for_document("refund" if refund else "invoice"):
            return
        sequence = journal.credit_sequence_id if refund else journal.invoice_sequence_id
        if not sequence:
            return
        # 绑定后序列也可能被归档或改变公司，取号前复核。
        journal._pz_validate_sequences(sequence)
        number = sequence.with_context(ir_sequence_date=self.date).next_by_id(sequence_date=self.date)
        if not number or number == "/":
            raise ValidationError(_("The standard sequence did not generate a valid number."))
        self.write({"name": number})

    def _pz_separate_native_numbering(self):
        """仅单边配置普通序列时隔离另一票种的原生续号，避免占用自定义序列的下一个号码。"""
        self.ensure_one()
        journal = self.journal_id
        if journal.type != "sale" or journal.refund_sequence or self.agt_series_id:
            return False
        if self.move_type == "out_refund":
            return bool(journal.invoice_sequence_id and not journal.credit_sequence_id and not journal.agt_refund_sequence_id)
        return bool(self.move_type == "out_invoice" and journal.credit_sequence_id
                    and not journal.invoice_sequence_id and not journal.agt_sequence_id)

    def _get_last_sequence_domain(self, relaxed=False):
        """原生续号只参考同票种历史，保留 Odoo 的会计日期、期间和日记账过滤。"""
        where, params = super()._get_last_sequence_domain(relaxed=relaxed)
        if self._pz_separate_native_numbering():
            where += " AND move_type = %(pz_move_type)s"
            params["pz_move_type"] = self.move_type
        return where, params

    def _get_starting_sequence(self):
        """没有可沿用的退款号时使用 Odoo 独立退款前缀，避免从已有的销售首号重新开始。"""
        number = super()._get_starting_sequence()
        if self.move_type == "out_refund" and self._pz_separate_native_numbering():
            return "R" + number
        return number

    def _post(self, soft=True):
        """仅记录本次首次成功过账的客户单据，历史单重过账仍不补造时间。"""
        first = self.filtered(lambda m: m.move_type in ("out_invoice", "out_refund")
                              and not m.posted_before and not m.pz_first_posted_at)
        posted = super()._post(soft=soft)
        new = first & posted
        if new:
            super(AccountMove, new).write({"pz_first_posted_at": fields.Datetime.now()})
        return posted
