import json
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from ..services.payload_builder import _pos_original_line_number


class AccountMove(models.Model):
    _inherit = "account.move"

    agt_series_id = fields.Many2one('agt.series', string='AGT Authorized Series', readonly=True, copy=False, check_company=True, ondelete='restrict')

    agt_original_document_no = fields.Char(string="Original Document Number", copy=False)
    reason_cancel = fields.Char(string="Return Reason", copy=False)

    rejected_document_no = fields.Char(
        string="Rejected AGT Document No", copy=False,
        help="Required only for a new correction document after an AGT rejection.",
    )
    agt_submission_ids = fields.One2many("agt.submission", "move_id")
    agt_environment = fields.Selection(
        [("hml", "Homologation (HML)"), ("prd", "Production (PRD)")],
        string="Environment", compute="_compute_agt_submission_state", store=True,
    )
    agt_validation_status = fields.Char(
        string="AGT Validation Status", compute="_compute_agt_submission_state",
        store=True, index=True,
    )
    agt_accepted_at = fields.Datetime(
        string="AGT Accepted At", compute="_compute_agt_submission_state", store=True,
        help="Time when this system first confirmed AGT acceptance. Historical accepted invoices use their last query time at upgrade; missing times remain empty.",
    )
    agt_response_message = fields.Text(
        string="AGT Message", compute="_compute_agt_submission_state",
        store=True,
        help="Latest AGT upload or query result, including communication errors.",
    )
    agt_submission_state = fields.Selection(
        selection=[
            ("not_uploaded", "Not uploaded"),
            ("queued", "Queued"), ("submitting", "Submitting"),
            ("retry_wait", "Retry waiting"), ("pending", "Pending validation"),
            ("accepted", "Accepted"), ("rejected", "Rejected"),
            ("blocked", "Blocked"),
            ("manual_review", "Manual review required"),
        ],
        compute="_compute_agt_submission_state", string="AGT Upload State",
        readonly=True, store=True, index=True,
    )

    def _agt_check_frozen_edit(self):
        """有冻结报文的发票保持开票内容不变，收款及核销等会计操作继续使用原生流程。"""
        if self.env["agt.submission"].sudo().search_count([
            ("move_id", "in", self.ids), ("payload_digest", "!=", False),
        ]):
            raise UserError(_("An invoice with a frozen AGT payload cannot be edited or reset."))

    def write(self, values):
        """只保护影响签名报文的发票字段，不阻止支付状态或上传结果计算。"""
        protected = {"agt_series_id", "name", "state", "company_id", "partner_id", "journal_id", "move_type",
                     "invoice_date", "date", "currency_id", "invoice_line_ids", "line_ids",
                     "reversed_entry_id", "agt_original_document_no", "reason_cancel", "rejected_document_no"}
        if protected & set(values):
            self._agt_check_frozen_edit()
        return super().write(values)

    def copy_data(self, default=None):
        """原生撤销客户发票时按原票报文顺序传递行号，在退款创建及自动过账前保留精确引用。"""
        default = default or {}
        line_numbers = {}
        if (
            len(self) == 1
            and self.move_type == "out_invoice"
            and default.get("move_type") == "out_refund"
            and default.get("reversed_entry_id") == self.id
        ):
            lines = self.invoice_line_ids.filtered(
                lambda line: line.display_type == "product"
            ).sorted(lambda line: (line.sequence, line.id))
            line_numbers = {line.id: number for number, line in enumerate(lines, 1)}
        return super(AccountMove, self.with_context(
            agt_reversal_line_numbers=line_numbers,
        )).copy_data(default=default)

    @api.depends(
        "company_id", "company_id.agt_config_ids.active",
        "company_id.agt_config_ids.environment",
        "agt_submission_ids.state", "agt_submission_ids.environment",
        "agt_submission_ids.config_id", "agt_submission_ids.create_date",
        "agt_submission_ids.validation_status", "agt_submission_ids.error_message",
        "agt_submission_ids.error_code", "agt_submission_ids.missing_count",
        "agt_submission_ids.duplicate_seen",
        "agt_submission_ids.response_json", "agt_submission_ids.accepted_at",
        "agt_submission_ids.attempt_log_ids.operation",
        "agt_submission_ids.attempt_log_ids.response_json",
        "agt_submission_ids.attempt_log_ids.error_message",
    )
    def _compute_agt_submission_state(self):
        """汇总活动环境任务、首次通过时间及接口消息；配置切换时保持显示来源一致。"""
        configs = {
            company.id: company._agt_upload_config(required=False)
            for company in self.mapped("company_id")
        }
        for move in self:
            config = configs.get(move.company_id.id)
            tasks = move.agt_submission_ids.filtered(
                lambda task: config and task.config_id == config
                and task.environment == config.environment
            ).sorted(lambda task: (task.create_date or fields.Datetime.now(), task.id), reverse=True)
            task = tasks[:1]
            move.agt_submission_state = task.state if task else "not_uploaded"
            move.agt_environment = config.environment if config else False
            status, message = task._latest_display_result() if task else (False, False)
            move.agt_accepted_at = task.accepted_at if task else False
            move.agt_validation_status = status
            move.agt_response_message = message

    agt_sale_source_ids = fields.Many2many('account.move', compute='_compute_agt_sale_sources')
    agt_sale_source_id = fields.Many2one(
        'account.move', string='Original Sales Invoice', compute='_compute_agt_sale_sources',
        inverse='_inverse_agt_sale_source', check_company=True)

    def _agt_sale_candidates(self, line):
        # 只允许同销售明细、客户、公司、币种、商品及单位的已过账发票。
        return line.sale_line_ids.invoice_lines.filtered(
            lambda r: r.move_id.move_type == 'out_invoice' and r.move_id.state == 'posted'
            and r.company_id == self.company_id and r.currency_id == self.currency_id
            and r.move_id.commercial_partner_id == self.commercial_partner_id
            and r.product_id == line.product_id and r.product_uom_id == line.product_uom_id)

    @api.depends('invoice_line_ids.sale_line_ids', 'invoice_line_ids.product_id',
                 'invoice_line_ids.product_uom_id', 'invoice_line_ids.price_unit',
                 'agt_original_document_no', 'reversed_entry_id', 'move_type', 'commercial_partner_id', 'currency_id')
    def _compute_agt_sale_sources(self):
        # 多行退款只显示所有商品共同关联的原发票，避免选到另一张订单。
        for move in self:
            sources = None
            if move.move_type == 'out_refund' and not move.reversed_entry_id:
                for row in move.invoice_line_ids.filtered(lambda l: l.display_type == 'product' and l.price_unit >= 0):
                    invoices = move._agt_sale_candidates(row).move_id
                    sources = invoices if sources is None else sources & invoices
            move.agt_sale_source_ids = sources or self.env['account.move']
            move.agt_sale_source_id = move.agt_sale_source_ids.filtered(
                lambda m: m.name == move.agt_original_document_no)[:1]

    def _inverse_agt_sale_source(self):
        # 沿用原票号存储和冻结保护，不允许通过接口指定候选范围外的票。
        for move in self:
            source = move.agt_sale_source_id
            if source and source not in move.agt_sale_source_ids:
                raise UserError(_("The original AGT invoice line could not be mapped."))
            move.agt_original_document_no = source.name or False

    def _agt_link_sale_refund(self):
        # 历史销售退货按销售明细追溯。多个候选时由财务选择原票和行号，不猜测商品。
        self.ensure_one()
        if self.move_type != 'out_refund' or self.reversed_entry_id or self.pos_order_ids:
            return
        rows = self.invoice_line_ids.filtered(lambda l: l.display_type == 'product' and l.price_unit >= 0)
        matches = []
        for line in rows:
            candidates = self._agt_sale_candidates(line)
            if self.agt_original_document_no:
                candidates = candidates.filtered(lambda r: r.move_id.name == self.agt_original_document_no)
            if len(candidates) != 1:
                return
            matches.append((line, candidates))
        if not matches or len({r.move_id.id for _, r in matches}) != 1:
            return
        original = matches[0][1].move_id
        ordered = original.invoice_line_ids.filtered(
            lambda r: r.display_type == 'product').sorted(lambda r: (r.sequence, r.id))
        if not self.agt_original_document_no:
            self.agt_original_document_no = original.name
        for line, source in matches:
            if not line.agt_reference_item_line_no:
                line.agt_reference_item_line_no = ordered.ids.index(source.id) + 1

    def _post(self, soft=True):
        """过账时补齐销售及 POS 退款原行号，仅按现有授权系列和开关取号、入队。"""
        for move in self.filtered(lambda m: m.state == 'draft' and m.move_type in ('out_invoice', 'out_refund')):
            if soft and move.date and move.date > fields.Date.context_today(move):
                continue
            move._agt_link_sale_refund()
            if move.move_type == 'out_refund' and move.reversed_entry_id and move.pos_order_ids:
                for line in move.invoice_line_ids.filtered(
                        lambda row: row.display_type == 'product' and not row.agt_reference_item_line_no):
                    number = _pos_original_line_number(move, line)
                    if number:
                        line.agt_reference_item_line_no = number
            enabled = any(move.pos_order_ids.mapped('config_id.agt_upload_enabled'))
            binding = 'refund' if move.move_type == 'out_refund' else 'invoice'
            sequence = move._agt_sequence_for_document(binding)
            if not sequence and not enabled:
                continue
            series = move.journal_id._agt_validate_selected_sequence(sequence, binding, required=True)
            if series.year != (move.invoice_date or move.date).year:
                raise UserError(_('The AGT series year must match the invoice date.'))
            # 原生草稿可能已有预览号码；仅首次过账改用授权号，重过账不得再次取号。
            if not move.posted_before and not move.agt_series_id:
                move.write({'agt_series_id': series.id, 'name': sequence.next_by_id()})
            elif move.agt_series_id != series:
                raise UserError(_('The existing invoice number is not bound to this AGT series.'))
        posted = super()._post(soft=soft)
        eligible = posted.filtered(lambda move: move.move_type in ('out_invoice', 'out_refund')
                                   and any(move.pos_order_ids.mapped('config_id.agt_upload_enabled')))
        if eligible:
            self.env['agt.submission'].sudo().enqueue_moves(eligible)
        return posted

    def _constrains_date_sequence(self):
        """AGT 年份由授权系列检查，其余单据继续执行 Odoo 原生日期编号约束。"""
        return super(AccountMove, self.filtered(lambda move: not move.agt_series_id))._constrains_date_sequence()


    def _agt_validate_posting_sequences(self):
        """上传准备时核对批准系列和实际票号，不改变已有过账行为。"""
        for move in self.filtered(
            lambda item: item.move_type in ("out_invoice", "out_refund")
        ):
            config = move.company_id._agt_upload_config(required=False)
            if not config:
                continue
            binding_type = "refund" if move.move_type == "out_refund" else "invoice"
            sequence = move._agt_sequence_for_document(binding_type)
            move.journal_id._agt_validate_selected_sequence(
                sequence, binding_type, required=True,
            )
            suffix = (move.name or "").removeprefix(sequence.prefix or "")
            if (not sequence.prefix or not move.name.startswith(sequence.prefix)
                    or not suffix.isdigit() or int(suffix) < 1):
                raise UserError(_("The invoice number does not match the selected AGT authorized series."))
        return True

    def _agt_sequence_for_document(self, binding_type):
        """已编号单据固定使用原系列；新单按上传报文的单据日期选择同一条年度链。"""
        self.ensure_one()
        if self.agt_series_id:
            return self.agt_series_id.ir_sequence_id
        journal = self.journal_id
        sequence = journal.agt_refund_sequence_id if binding_type == "refund" else journal.agt_sequence_id
        date = self.invoice_date or self.date
        if not sequence or not date or not sequence.agt_series_id:
            return sequence
        return sequence.agt_series_id._sequence_for_year(date.year)


    def _agt_correction_customer_tax_id(self, tax_id, config):
        """仅凭同公司同配置原单的 E11 拒绝及固定个人税号，更正上传时使用匿名税号。"""
        self.ensure_one()
        if (not self.rejected_document_no or not config
                or config.company_id != self.company_id
                or not re.fullmatch(r"[0-9]{9}[A-Z]{2}[0-9]{3}", tax_id)):
            return tax_id
        rejected = self.env["agt.submission"].sudo().search([
            ("company_id", "=", self.company_id.id),
            ("config_id", "=", config.id),
            ("environment", "=", config.environment),
            ("move_id.name", "=", self.rejected_document_no),
            ("state", "=", "rejected"),
            ("error_code", "=", "E11"),
        ], limit=2)
        # 原单不唯一或证据不完整时保留原税号，禁止把无法确认的拒绝自动转匿名。
        if len(rejected) != 1:
            return tax_id
        try:
            payload = json.loads(rejected.payload_json or "{}")
        except (TypeError, ValueError):
            return tax_id
        documents = payload.get("documents") if isinstance(payload, dict) else None
        if not isinstance(documents, list) or len(documents) != 1:
            return tax_id
        document = documents[0]
        if (not isinstance(document, dict)
                or document.get("documentNo") != self.rejected_document_no
                or document.get("customerTaxID") != tax_id):
            return tax_id
        return "999999999"

    def action_upload_to_agt_realtime(self):
        """详情页立即处理当前发票并显示结果；批量入口继续独立排队。"""
        self.ensure_one()
        return self.action_upload_to_agt(synchronous=True)

    def _agt_result_notification(self, tasks, title=None):
        """正常结果自动关闭、错误提示保留；完成回调原地刷新当前记录，避免跳票。"""
        task = tasks.sorted('id', reverse=True)[:1]
        task.ensure_one()
        status = dict(task._fields['state']._description_selection(task.env)).get(task.state, task.state)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {
                'title': title or _('AGT Result'),
                'message': _('Status: %(status)s\nRequest ID: %(request)s\n%(message)s',
                             status=status, request=task.request_id or '-',
                             message=(task.error_message or '')[:1000]),
                'type': 'warning' if task.error_message else ('success' if task.state == 'accepted' else 'info'),
                'sticky': bool(task.error_message),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def action_upload_to_agt(self, synchronous=False):
        """详情页从当前数据直接提交单张；批量仍排队并保留既有恢复规则。"""
        invalid = self.filtered(
            lambda move: move.state != "posted"
            or move.move_type not in ("out_invoice", "out_refund")
        )
        if invalid:
            raise UserError(_("Only posted customer invoices and credit notes can be uploaded."))
        tasks = self.env["agt.submission"].enqueue_moves(self, enqueue=False)
        tasks._check_manager()
        if len(self) > 1:
            existing = tasks.filtered(lambda task: task.state in ("accepted", "pending", "submitting"))
            candidates = tasks - existing
            disabled = candidates.filtered(lambda task: not task.config_id or not task.config_id.active)
            ready = candidates - disabled
            if ready:
                ready.action_process_now()
            return {
                "type": "ir.actions.client", "tag": "display_notification",
                "params": {
                    "title": _("Batch AGT Upload"),
                    "message": _(
                        "Queued: %(queued)s. Skipped: %(existing)s accepted or processing, "
                        "%(disabled)s with inactive configuration.",
                        queued=len(ready), existing=len(existing), disabled=len(disabled),
                    ),
                    "type": "warning" if disabled else "success",
                    "sticky": bool(disabled),
                    "next": {"type": "ir.actions.client", "tag": "reload"},
                },
            }
        if synchronous:
            tasks.action_submit_current()
        else:
            tasks.action_process_now()
        return self._agt_result_notification(tasks, title=_("AGT Upload Result")) if synchronous else False

    def action_check_agt_status(self):
        """立即核对 AGT 并在详情页显示结果刷新，停止任务不会因查询隐式重传。"""
        tasks = self.mapped("agt_submission_ids").filtered(lambda task: task.config_id.active)
        if not tasks:
            raise UserError(_("No AGT submission exists for the selected invoice."))
        result = tasks.action_query_document()
        return self._agt_result_notification(tasks, title=_("AGT Query Result")) if len(self) == 1 else result

    def action_resume_agt_recovery(self):
        """从发票页面恢复活动环境任务，复用查票后有界重传流程。"""
        tasks = self.mapped("agt_submission_ids").filtered(lambda task: task.config_id.active)
        if not tasks:
            raise UserError(_("No AGT submission exists for the selected invoice."))
        return tasks.action_resume_recovery()

    def action_resubmit_to_agt(self):
        """发票重新上传按钮先启动后台核对，确认未登记后才重传冻结原文。"""
        return self.action_resume_agt_recovery()



class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    agt_reference_item_line_no = fields.Integer(string="Original Invoice Line Number", copy=False)
    line_number = fields.Integer(string="Line Number", compute="_compute_line_number",
                                 store=True, copy=False, group_operator=False)

    @api.depends('move_id.line_ids.sequence', 'move_id.line_ids.display_type',
                 'move_id.line_ids.product_id', 'move_id.move_type')
    def _compute_line_number(self):
        # 发票与 AGT 按相同顺序编号，普通凭证仅编号带商品的业务行，排除税、成本和应收行。
        numbers = {}
        for move in self.move_id:
            rows = move.line_ids.filtered(
                lambda row: row.display_type == 'product' and (move.move_type != 'entry' or row.product_id)
            ).sorted(lambda row: (row.sequence, row._origin.id or 0))
            numbers.update((row.id, index) for index, row in enumerate(rows, 1))
        for line in self:
            line.line_number = numbers.get(line.id, 0)

    def write(self, values):
        """保护冻结发票行及目标发票，允许原生核销关联更新。"""
        protected = {"move_id", "product_id", "name", "quantity", "price_unit", "discount", "tax_ids",
                     "product_uom_id", "sequence", "display_type", "agt_reference_item_line_no"}
        if protected & set(values):
            self.move_id._agt_check_frozen_edit()
            if values.get('move_id'):
                self.env['account.move'].browse(values['move_id'])._agt_check_frozen_edit()
        return super().write(values)

    @api.model_create_multi
    def create(self, values_list):
        """阻止通过行模型直接向已冻结发票增添明细。"""
        moves = self.env["account.move"].browse([v["move_id"] for v in values_list if v.get("move_id")])
        moves._agt_check_frozen_edit()
        return super().create(values_list)

    def unlink(self):
        """阻止直接删除冻结报文对应的原始发票行。"""
        self.move_id._agt_check_frozen_edit()
        return super().unlink()

    def copy_data(self, default=None):
        """复制原票明细生成退款时写入对应原票行号，普通复制仍遵守字段禁止复制的规则。"""
        data_list = super().copy_data(default=default)
        line_numbers = self.env.context.get("agt_reversal_line_numbers", {})
        for line, values in zip(self, data_list):
            if line.id in line_numbers:
                values["agt_reference_item_line_no"] = line_numbers[line.id]
        return data_list
