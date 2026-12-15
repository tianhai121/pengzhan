import base64
import hashlib
import json
import logging
import time
import uuid
from datetime import timedelta
from math import ceil
from psycopg2 import OperationalError

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..services.agt_client import (
    AgtHttpError,
    AgtRuntimeDisabledError,
    AgtTransportError,
)
from ..rate_limit import is_rate_limit, rate_limit_delay
from ..services.agt_response import meaningful_agt_errors
from ..services.refund_balance import check_refund_balance
from ..services.payload_builder import (
    build_invoice_query_payload,
    build_register_payload,
    build_status_payload,
)


_logger = logging.getLogger(__name__)
RETRY_DELAYS = (60, 300, 900)
STATUS_QUERY_DELAY = 120
PENDING_QUERY_DELAY = 60
MAX_ROUND_SUBMISSIONS = 4
MAX_ROUND_QUERIES = 24
RECOVERY_WINDOW_HOURS = 2
MISSING_CONFIRMATION_DELAY = 60
# 匹配单据且无有效错误时，V/N 均确认成功；P 保留有效但带处罚标记的处理。
FINAL_VALID_STATES = {"V", "N", "P"}
FINAL_REJECTED_STATES = {"I", "R"}
TRANSIENT_STATUS_ERROR_CODES = {"429", "E96", "E97", "E98"}
DUPLICATE_DOCUMENT_ERROR_CODES = {"E09"}
class AgtSubmission(models.Model):
    _name = "agt.submission"
    _description = "AGT Electronic Invoice Submission"
    _order = "create_date desc, id desc"

    company_id = fields.Many2one(
        "res.company", required=True, index=True, ondelete="cascade"
    )
    move_id = fields.Many2one(
        "account.move", required=True, index=True, ondelete="restrict", check_company=True
    )

    config_id = fields.Many2one(
        "agt.config", index=True, ondelete="restrict", check_company=True
    )
    environment = fields.Selection(
        [("hml", "Homologation (HML)"), ("prd", "Production (PRD)")],
        required=True, index=True,
    )
    submission_uuid = fields.Char(required=True, readonly=True, index=True, copy=False)
    payload_json = fields.Text(readonly=True, copy=False)
    payload_line_map = fields.Json(readonly=True, copy=False)
    payload_digest = fields.Char(readonly=True, copy=False, index=True)
    response_json = fields.Text(readonly=True, copy=False)
    request_id = fields.Char(readonly=True, copy=False, index=True)
    state = fields.Selection(
        [
            ("queued", "Queued"), ("submitting", "Submitting"),
            ("retry_wait", "Retry waiting"), ("pending", "Pending validation"),
            ("accepted", "Accepted"), ("rejected", "Rejected"),
            ("blocked", "Blocked"),
            ("manual_review", "Manual review required"),
        ],
        required=True, default="queued", index=True,
    )
    validation_status = fields.Char(readonly=True, copy=False)
    attempt_count = fields.Integer(string="Upload Count", default=0, readonly=True)
    query_count = fields.Integer(string="Query Count", default=0, readonly=True, copy=False)
    round_submission_count = fields.Integer(string="Round Upload Count", default=0, readonly=True, copy=False)
    round_query_count = fields.Integer(string="Round Query Count", default=0, readonly=True, copy=False)
    recovery_started_at = fields.Datetime(string="Recovery Started At", readonly=True, copy=False)
    missing_count = fields.Integer(default=0, readonly=True, copy=False)
    last_missing_at = fields.Datetime(readonly=True, copy=False)
    duplicate_seen = fields.Boolean(readonly=True, copy=False)
    attempt_log_ids = fields.One2many("agt.submission.attempt", "submission_id", string="Attempt History", readonly=True)
    failure_count = fields.Integer(string="Consecutive Failures", default=0, readonly=True, copy=False)
    reconcile_required = fields.Boolean(default=False, readonly=True, copy=False)
    next_attempt_at = fields.Datetime(index=True, readonly=True)
    last_attempt_at = fields.Datetime(readonly=True)
    last_status_at = fields.Datetime(readonly=True)
    accepted_at = fields.Datetime(
        string="AGT Accepted At", readonly=True, copy=False,
        help="Time when this system first confirmed AGT acceptance. Historical accepted invoices use their last query time at upgrade; missing times remain empty.",
    )
    error_code = fields.Char(readonly=True)
    error_message = fields.Text(readonly=True)

    _sql_constraints = [
        (
            "move_environment_unique",
            "unique(company_id, move_id, environment)",
            "An invoice can only have one AGT submission per environment.",
        ),
        (
            "submission_uuid_unique",
            "unique(company_id, environment, submission_uuid)",
            "The AGT submission UUID must be unique.",
        ),
    ]


    def write(self, values):
        """限制内部写入；接受时记录首次时间并取消未执行队列，历史缺失时间不补写。"""
        if not self.env.su:
            raise AccessError(_("AGT submission records can only be changed by the background workflow."))
        if values.get("state") == "accepted":
            for task in self:
                task_values = dict(values)
                if task.state != "accepted" and not task.accepted_at:
                    task_values["accepted_at"] = fields.Datetime.now()
                super(AgtSubmission, task).write(task_values)
                task._cancel_waiting_jobs()
            return True
        return super().write(values)

    @api.model
    def _cron_process_due(self):
        """每分钟回收一个到期任务，并补偿遗漏的验证队列。"""
        self.env.cr.execute(
            "SELECT id FROM agt_submission WHERE (state IN ('queued', 'retry_wait') "
            "OR (state = 'pending' AND move_id IS NOT NULL)) "
            "AND (next_attempt_at IS NULL OR next_attempt_at <= NOW() AT TIME ZONE 'UTC') "
            "ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1"
        )
        row = self.env.cr.fetchone()
        if row:
            self.sudo().browse(row[0]).job_process_submission()
        return True


    @api.model
    def _config_for_move(self, move):
        """按发票公司当前环境获取活动配置，不使用全局第一条记录。"""
        return move.company_id._agt_upload_config(required=False)

    @api.model
    def enqueue_moves(self, moves, enqueue=True):
        """幂等获取上传任务；过账默认入队，人工入口可先获取任务再安排执行。"""
        if not self.env.su:
            self._check_manager()
        moves.check_access_rights("read")
        moves.check_access_rule("read")
        tasks = self
        for move in moves:
            self.env.cr.execute("SELECT id FROM account_move WHERE id = %s FOR UPDATE", [move.id])
            if move.state != "posted" or move.move_type not in ("out_invoice", "out_refund"):
                continue
            config = self._config_for_move(move)
            if not config:
                raise UserError(_("Configure an active AGT environment for this issuer company first."))
            environment = config.environment
            task = self.search([
                ("company_id", "=", move.company_id.id),
                ("move_id", "=", move.id),
                ("environment", "=", environment),
            ], limit=1)
            if task:
                tasks |= task
                continue
            values = {
                "company_id": move.company_id.id,
                "move_id": move.id,
                "config_id": config.id or False,
                "environment": environment,
                "submission_uuid": str(uuid.uuid4()),
            }
            tasks |= self.browse(self.sudo().create(values).id)
        if enqueue:
            for task in tasks:
                task._enqueue_background_job()
        return tasks

    def _enqueue_background_job(self, eta=None):
        """上传、验证及重试共用队列；验证保留到期时间，首次已冻结上传优先发送。"""
        self.ensure_one()
        if self.state not in ("queued", "retry_wait", "pending"):
            return False
        if self.state == "pending" and eta is None:
            eta = self.next_attempt_at
        ready_first_upload = (self.state == "queued" and self.payload_json
                              and not (self.attempt_count or self.query_count or self.request_id
                                       or self.reconcile_required or self.duplicate_seen))
        return self.sudo().with_delay(
            priority=5 if ready_first_upload else 10,
            channel="root.agt",
            description=_("AGT upload: %s", self.move_id.display_name),
            eta=eta,
            identity_key="agt.submission:%s" % self.id,
        ).job_process_submission()

    def _check_manager(self):
        """限制人工提交、重查及补传动作给会计管理员。"""
        self.check_access_rights("read")
        self.check_access_rule("read")
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(_("Only accounting administrators can manage AGT submissions."))

    def _lock_processing(self):
        """串行化同一任务的按钮与后台执行，避免并发重复发送并刷新缓存。"""
        self.ensure_one()
        self.check_access_rights("write")
        self.check_access_rule("write")
        self.flush_recordset()
        self.env.cr.execute("SELECT id FROM agt_submission WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset()

    def _has_agt_request_history(self):
        """依据实际请求次数、时间及响应证据判断历史；待查询标记本身不证明已经请求。"""
        return bool(self.attempt_count or self.query_count or self.request_id
                    or self.last_attempt_at or self.last_status_at or self.duplicate_seen)

    def _ensure_recovery_window(self):
        """首次通过环境门禁、即将发出请求时启动恢复计时；准备与排队不启动计时。"""
        if not self.recovery_started_at or not self._has_agt_request_history():
            self.write({
                "recovery_started_at": fields.Datetime.now(),
            })

    def _manual_review(self, code, message):
        """停止自动任务并保留原因供会计管理员处理。"""
        self.write({"state": "manual_review", "next_attempt_at": False,
                    "error_code": code, "error_message": message})
        return False

    def _within_recovery_budget(self):
        """保留请求后的次数及时限约束；旧版误记的纯排队起点不导致首次请求前超时。"""
        if self.recovery_started_at and not self._has_agt_request_history():
            self.write({"recovery_started_at": False})
        if (self.round_query_count >= MAX_ROUND_QUERIES or
                (self.recovery_started_at and fields.Datetime.now() >=
                 self.recovery_started_at + timedelta(hours=RECOVERY_WINDOW_HOURS))):
            return self._manual_review("recovery_exhausted", _("Automatic recovery exceeded its query or time limit."))
        return True

    def _call_agt(self, endpoint, payload):
        """记录真实查询完成时间与限流等待；门禁失败不计时，不保存认证与签名报文。"""
        self.ensure_one()
        is_query = not endpoint.endswith("registarFactura")
        started = time.monotonic()
        requested = False
        retry_after = 0
        values = {"submission_id": self.id, "operation": endpoint.rsplit("/", 1)[-1]}
        try:
            def before_request():
                """客户端完成门禁和序列化后才计时，配置或报文错误不消耗恢复窗口。"""
                nonlocal requested
                self._ensure_recovery_window()
                if is_query:
                    self.write({"query_count": self.query_count + 1,
                                "round_query_count": self.round_query_count + 1})
                requested = True

            response = self.config_id._client().post(endpoint, payload, before_request=before_request)
            errors = meaningful_agt_errors(response.get("errorList") or response.get("requestErrorList"))
            code, message = self._error_text(errors) if errors else (False, False)
            values.update({"error_code": code, "error_message": message,
                           "response_json": json.dumps(response, ensure_ascii=False)})
            return response
        except Exception as error:
            values.update({"error_code": type(error).__name__, "error_message": str(error)[:4000]})
            if isinstance(error, AgtHttpError):
                values["response_json"] = self._http_error_response(error)
                retry_after = error.retry_after_seconds
            raise
        finally:
            if is_query and requested and self.move_id:
                now = fields.Datetime.now()
                delay = max(STATUS_QUERY_DELAY, rate_limit_delay(values.get("error_message"), retry_after))
                self.write({"last_status_at": now, "next_attempt_at": max(
                    self.next_attempt_at or now, now + timedelta(seconds=delay))})
            values["elapsed_seconds"] = time.monotonic() - started
            self.env["agt.submission.attempt"].sudo().create(values)

    def _query_wait_until(self):
        """发票人工与后台共用查询间隔，并尊重已有更长退避。"""
        self.ensure_one()
        if not self.move_id:
            return False
        now = fields.Datetime.now()
        until = max(self.next_attempt_at or now,
                    self.last_status_at + timedelta(seconds=STATUS_QUERY_DELAY) if self.last_status_at else now)
        return until if until > now else False

    def _defer_query(self):
        """未到查询时间仅保留调度，不发请求、不增加失败或查询次数。"""
        until = self._query_wait_until()
        if until:
            self.write({"next_attempt_at": until})
        return bool(until)

    def _handle_missing_document(self, allow_resubmit):
        """两次纯 E93 才允许重传；已有请求号、重复证据或人工查询均禁止重传。"""
        now = fields.Datetime.now()
        if not self.last_missing_at or now >= self.last_missing_at + timedelta(seconds=MISSING_CONFIRMATION_DELAY):
            self.write({"missing_count": self.missing_count + 1, "last_missing_at": now})
        if not allow_resubmit or self.request_id or self.duplicate_seen or not self.payload_json:
            self._schedule_retry("E93", _("AGT has not confirmed the invoice; document reconciliation is required."))
            return False
        if self.missing_count >= 2:
            if self.round_submission_count >= MAX_ROUND_SUBMISSIONS:
                return self._manual_review("resubmit_exhausted", _("AGT still cannot find the invoice after three resubmissions."))
            self.write({"request_id": False, "failure_count": 0,
                        "missing_count": 0, "last_missing_at": False})
            return self._submit_to_agt()
        self.write({"state": "retry_wait", "error_code": "E93",
                    "error_message": _("AGT could not find the invoice; waiting for a second confirmation."),
                    "failure_count": 0,
                    "next_attempt_at": self.last_missing_at + timedelta(seconds=MISSING_CONFIRMATION_DELAY)})
        return False

    def _refund_upload_source(self):
        """锁定原销售凭证，按同公司同环境的成功报文建立退款行映射及累计占用。"""
        move = self.move_id
        reference = move.reversed_entry_id.name or move.agt_original_document_no
        originals = self.env['account.move'].sudo().search([
            ('company_id', '=', self.company_id.id), ('name', '=', reference),
            ('move_type', '=', 'out_invoice')], limit=2)
        if len(originals) != 1:
            raise UserError(_("A unique original invoice accepted by AGT is required before uploading a credit note."))
        # 同一原票的并发退款必须串行；无值更新使 REPEATABLE READ 的旧快照触发重试。
        self.env.cr.execute('UPDATE account_move SET write_date = write_date WHERE id = %s', [originals.id])
        source = self.sudo().search([
            ('move_id', '=', originals.id), ('company_id', '=', self.company_id.id),
            ('environment', '=', self.environment), ('state', '=', 'accepted')], limit=1)
        if not source.payload_json or originals.currency_id != move.currency_id:
            raise UserError(_("A unique original invoice accepted by AGT is required before uploading a credit note."))
        document = json.loads(source.payload_json)['documents'][0]
        rows = originals.invoice_line_ids.filtered(lambda line: line.display_type == 'product').sorted(lambda line: (line.sequence, line.id))
        mapping = source.payload_line_map
        if not mapping:
            if len(rows) != len(document['lines']) or any(line.price_unit < 0 for line in rows):
                raise UserError(_("The original AGT invoice line could not be mapped."))
            mapping = {str(line.id): index for index, line in enumerate(rows, 1)}
        reference_map = {index: mapping.get(str(line.id)) for index, line in enumerate(rows, 1)}
        tasks = self.sudo().search([
            ('id', '!=', self.id), ('company_id', '=', self.company_id.id),
            ('environment', '=', self.environment), ('payload_json', '!=', False),
            ('move_id.move_type', '=', 'out_refund'),
            '|', ('move_id.reversed_entry_id', '=', originals.id),
            ('move_id.agt_original_document_no', '=', originals.name)])
        # 已冻结、已接受及结果未明都占用；仅明确最终拒绝才释放。
        previous = [json.loads(task.payload_json)['documents'][0] for task in tasks
                    if not (task.state == 'rejected' and task.validation_status in FINAL_REJECTED_STATES)]
        return document, reference_map, previous

    def _prepare_frozen_payload(self, current_customer=False):
        """按原票及退款规则冻结报文，重传复用冻结原文。"""
        self.ensure_one()
        if self.payload_json:
            digest = hashlib.sha256(self.payload_json.encode("utf-8")).hexdigest()
            if digest != self.payload_digest:
                raise UserError(_("The frozen AGT payload integrity check failed."))
            payload = json.loads(self.payload_json)
            if [doc.get("documentNo") for doc in payload.get("documents", [])] != [self.move_id.name]:
                raise UserError(_("The invoice number no longer matches the frozen AGT payload."))
            return payload
        config = self.config_id or self._config_for_move(self.move_id)
        if not config:
            raise UserError(_("Configure an active AGT environment for this issuer company first."))
        if config.company_id != self.company_id or config.environment != self.environment:
            raise UserError(_("The AGT configuration does not match the task company and environment."))
        line_map = {}
        move = self.move_id
        refund_source = self._refund_upload_source() if move and move.move_type == 'out_refund' else None
        if refund_source:
            move = move.with_context(agt_refund_reference_map=refund_source[1])
        if move:
            payload = build_register_payload(
                move, config, self.submission_uuid, line_map, current_customer=current_customer,
                refund_original=refund_source[0] if refund_source else None,
            )
        if refund_source:
            check_refund_balance(refund_source[0], payload['documents'][0], refund_source[2])
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self.write({
            "config_id": config.id,
            "payload_json": encoded,
            "payload_line_map": line_map,
            "payload_digest": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        })
        return payload

    def _assert_config_active(self):
        """调用前校验活动配置的公司及环境，禁止冻结报文跨公司或环境重传。"""
        self.ensure_one()
        if not self.config_id or not self.config_id.active:
            raise UserError(_("The AGT configuration is inactive."))
        if self.config_id.company_id != self.company_id or self.config_id.environment != self.environment:
            raise UserError(_("The AGT configuration does not match the task company and environment."))
        return True

    def _document_query_result(self, response):
        """兼容查票服务的单对象和文档数组，仅采信唯一匹配的票号及验证状态。"""
        result = response.get("statusFEResult") or response
        document = result.get("document")
        documents = result.get("documents")
        if isinstance(documents, list):
            matches = [item for item in documents if isinstance(item, dict)
                       and item.get("documentNo") == self.move_id.name]
            document = matches[0] if len(matches) == 1 else None
        number = result.get("documentNo") or (document.get("documentNo") if isinstance(document, dict) else False)
        if isinstance(document, dict) and document.get("documentNo") != number:
            document = None
        status = result.get("validationStatus") or result.get("documentStatus") or ""
        return document, number, status

    def _error_text(self, errors):
        """把 AGT 错误列表转换为短文本，并保留首个错误代码。"""
        messages = []
        code = False
        for error in meaningful_agt_errors(errors):
            if isinstance(error, dict):
                code = code or error.get("idError") or error.get("errorCode") or error.get("code")
                message = (
                    error.get("descriptionError")
                    or error.get("errorDescription")
                    or error.get("message")
                    or str(error)
                )
            else:
                message = str(error)
            if message:
                messages.append(message)
        return code, "\n".join(messages)[:4000] or _("AGT rejected the request without details.")

    def _has_agt_error_code(self, errors, expected_codes):
        """扫描 AGT 全部有效错误项，判断是否包含任一指定错误代码。"""
        for error in meaningful_agt_errors(errors):
            if not isinstance(error, dict):
                continue
            code = error.get("idError") or error.get("errorCode") or error.get("code")
            if code in expected_codes:
                return True
        return False

    def _http_error_response(self, error):
        """把 AGT HTTP 错误的 JSON 或非 JSON 正文转为可持久保存的诊断文本。"""
        if error.data is not None:
            return json.dumps(error.data, ensure_ascii=False, indent=2)
        return error.text or False

    def _has_duplicate_submission_error(self, errors):
        """沿用 E09 核对，仅将明确表示 UUID 已使用的 E99 视为重复证据。"""
        if self._has_agt_error_code(errors, DUPLICATE_DOCUMENT_ERROR_CODES):
            return True
        for error in meaningful_agt_errors(errors):
            if self._has_agt_error_code([error], {"E99"}):
                _, message = self._error_text([error])
                message = message.casefold()
                if "submissionuuid" in message and ("utilizada" in message or "already used" in message):
                    return True
        return False


    def _schedule_retry(self, code, message, retry_after=0):
        """保留三次退避及人工复核边界；429等待不得短于AGT响应要求。"""
        self.ensure_one()
        limited = is_rate_limit(code, message)
        if limited:
            code = "429"
        attempt = self.failure_count + 1
        self.failure_count = attempt
        if attempt > len(RETRY_DELAYS):
            self.write({
                "state": "manual_review", "next_attempt_at": False,
                "error_code": code, "error_message": message,
            })
            return
        delay_index = max(0, min(attempt - 1, len(RETRY_DELAYS) - 1))
        self.write({
            "state": "retry_wait",
            "next_attempt_at": fields.Datetime.now() + timedelta(seconds=max(RETRY_DELAYS[delay_index],
                rate_limit_delay(message, retry_after) if limited else 0)),
            "error_code": code,
            "error_message": message,
        })

    def _set_runtime_blocked(self, error):
        """记录环境变量门禁阻断结果，确保任务可在正确放行后由人工重新处理。"""
        self.ensure_one()
        self.write({
            "state": "blocked",
            "next_attempt_at": False,
            "error_code": "runtime_environment_disabled",
            "error_message": str(error)[:4000],
        })
        return False

    def _confirm_duplicate_document(
        self, duplicate_response, code, message, response_key="registerResponse"
    ):
        """重复错误转为查票核对，遵守共享等待，禁止自动重传已可能登记的单据。"""
        self.ensure_one()
        self.write({"reconcile_required": True, "duplicate_seen": True,
                    "missing_count": 0, "last_missing_at": False})
        if self._defer_query():
            self.write({"state": "pending", "response_json": json.dumps(duplicate_response, ensure_ascii=False),
                        "error_code": code, "error_message": message})
            return False
        response_snapshot = {response_key: duplicate_response}
        try:
            response = self._call_agt(
                "/sigt/fe/v1/consultarFactura",
                build_invoice_query_payload(self.config_id, self.move_id.name),
            )
        except AgtRuntimeDisabledError as error:
            response_snapshot["documentQueryError"] = str(error)[:4000]
            self.write({
                "response_json": json.dumps(response_snapshot, ensure_ascii=False, indent=2),
            })
            return self._set_runtime_blocked(error)
        except AgtHttpError as error:
            response_snapshot["documentQueryError"] = {
                "statusCode": error.status_code,
                "response": error.data if error.data is not None else error.text,
            }
            self.write({
                "next_attempt_at": False,
                "response_json": json.dumps(response_snapshot, ensure_ascii=False, indent=2),
                "error_code": "duplicate_query_unavailable",
                "error_message": _(
                    "AGT reported a duplicate invoice, but its document query failed: %s",
                    error,
                )[:4000],
            })
            self._schedule_retry(self.error_code, self.error_message, retry_after=getattr(error, "retry_after_seconds", 0))
            return False
        except AgtTransportError as error:
            response_snapshot["documentQueryError"] = str(error)[:4000]
            self.write({
                "next_attempt_at": False,
                "response_json": json.dumps(response_snapshot, ensure_ascii=False, indent=2),
                "error_code": "duplicate_query_unavailable",
                "error_message": _(
                    "AGT reported a duplicate invoice, but its document query failed: %s",
                    error,
                )[:4000],
            })
            self._schedule_retry(self.error_code, self.error_message)
            return False

        response_snapshot["documentQueryResponse"] = response
        errors = meaningful_agt_errors(response.get("errorList"))
        document, document_no, status = self._document_query_result(response)
        values = {
            "response_json": json.dumps(response_snapshot, ensure_ascii=False, indent=2),
            "last_status_at": fields.Datetime.now(),
            "next_attempt_at": False,
        }
        if not errors and document_no == self.move_id.name and isinstance(document, dict) and status in FINAL_REJECTED_STATES:
            values.update({"state": "rejected", "validation_status": status,
                           "error_code": status, "error_message": _("AGT rejected the invoice.")})
            self.write(values)
            return False
        if not errors and document_no == self.move_id.name and isinstance(document, dict) and status in FINAL_VALID_STATES:
            values.update({
                "state": "accepted",
                "failure_count": 0,
                "reconcile_required": False,
                "validation_status": status or "FOUND",
                "error_code": False,
                "error_message": False,
            })
            self.write(values)
            return True

        if errors:
            query_code, query_message = self._error_text(errors)
            query_detail = "%s: %s" % (query_code or "query_rejected", query_message)
        else:
            query_detail = _("AGT did not return the requested invoice.")
        values.update({
            "validation_status": status or (self.validation_status if self.move_id and errors else False),
            "error_code": "duplicate_document_unconfirmed",
            "error_message": _(
                "AGT reported duplicate error %(code)s (%(message)s), but the "
                "invoice could not be confirmed: %(detail)s",
                code=code or "E09",
                message=message,
                detail=query_detail,
            )[:4000],
        })
        if self.move_id:
            values["next_attempt_at"] = self.next_attempt_at
        self.write(values)
        self._schedule_retry(self.error_code, self.error_message)
        return False

    def _submit_to_agt(self, query_duplicate=True):
        """发送报文并安排查询；重复单据或 UUID 已使用进入核对，不能直接判为拒绝。"""
        self.ensure_one()
        self._assert_config_active()
        if not self._within_recovery_budget():
            return False
        if self.round_submission_count >= MAX_ROUND_SUBMISSIONS:
            return self._manual_review("resubmit_exhausted", _("The submission limit for this recovery round was reached."))
        payload = self._prepare_frozen_payload()
        self.write({
            "round_submission_count": self.round_submission_count + 1,
            "missing_count": 0, "last_missing_at": False,
            "state": "submitting", "attempt_count": self.attempt_count + 1,
            "last_attempt_at": fields.Datetime.now(), "error_code": False,
            "error_message": False,
        })
        try:
            response = self._call_agt("/sigt/fe/v1/registarFactura", payload)
        except AgtRuntimeDisabledError as error:
            return self._set_runtime_blocked(error)
        except AgtTransportError as error:
            self.reconcile_required = True
            self._schedule_retry(
                "outcome_unknown", _("The AGT submission outcome is unknown: %s", error),
            )
            return False
        except AgtHttpError as error:
            if isinstance(error.data, dict):
                errors = (meaningful_agt_errors(error.data.get("errorList"))
                          + meaningful_agt_errors(error.data.get("requestErrorList"))) or [error.data]
            elif isinstance(error.data, list):
                errors = error.data
            else:
                errors = []
            code, message = self._error_text(errors)
            if self._has_duplicate_submission_error(errors):
                if not query_duplicate:
                    self.write({"duplicate_seen": True, "reconcile_required": True,
                                "response_json": self._http_error_response(error)})
                    self._schedule_retry(code or "E09", message, retry_after=getattr(error, "retry_after_seconds", 0))
                    return False
                register_response = error.data if error.data is not None else {
                    "httpStatus": error.status_code,
                    "body": error.text,
                }
                return self._confirm_duplicate_document(
                    register_response, code or "E09", message
                )
            if (error.status_code in (408, 429) or error.status_code >= 500
                    or (error.status_code in (400, 422)
                        and self._has_agt_error_code(errors, TRANSIENT_STATUS_ERROR_CODES))):
                self.reconcile_required = True
                self.response_json = self._http_error_response(error)
                self._schedule_retry("429" if error.status_code == 429 else code or "http_%s" % error.status_code,
                                     message if errors else str(error), retry_after=getattr(error, "retry_after_seconds", 0))
            elif (error.status_code in (400, 422) and isinstance(code, str)
                  and code.startswith("E") and code[1:].isdigit()):
                # 仅结构化业务错误进入拒绝；认证或网关故障不能要求重开发票。
                self.write({"state": "rejected", "next_attempt_at": False,
                            "response_json": self._http_error_response(error),
                            "error_code": code, "error_message": message})
            else:
                self.write({"reconcile_required": True,
                            "response_json": self._http_error_response(error)})
                self._manual_review("http_%s" % error.status_code, message if errors else str(error))
            return False
        self.response_json = json.dumps(response, ensure_ascii=False, indent=2)
        errors = (meaningful_agt_errors(response.get("errorList"))
                  + meaningful_agt_errors(response.get("requestErrorList")))
        request_id = response.get("requestID")
        if errors or not request_id:
            code, message = self._error_text(errors)
            if self._has_duplicate_submission_error(errors):
                if not query_duplicate:
                    self.write({"duplicate_seen": True, "reconcile_required": True})
                    self._schedule_retry(code or "E09", message)
                    return False
                return self._confirm_duplicate_document(response, code or "E09", message)
            if self._has_agt_error_code(errors, TRANSIENT_STATUS_ERROR_CODES):
                self.reconcile_required = True
                self._schedule_retry(code, message)
                return False
            if not errors:
                self.reconcile_required = True
                self._schedule_retry("outcome_unknown", _("AGT returned no request ID; reconcile before retrying."))
                return False
            self.write({"state": "rejected", "error_code": code or "request_rejected", "error_message": message})
            return False
        self.write({"state": "pending", "request_id": request_id,
                    "next_attempt_at": fields.Datetime.now() + timedelta(seconds=PENDING_QUERY_DELAY),
                    "failure_count": 0, "reconcile_required": False})
        return True

    def _status_entry(self, response):
        """只采用单据号完全匹配的唯一状态结果，缺号、错号或重复匹配均不判定成功。"""
        entries = [
            entry for entry in (response.get("documentStatusList") or [])
            if isinstance(entry, dict)
        ]
        matches = [entry for entry in entries if entry.get("documentNo") == self.move_id.name]
        return matches[0] if len(matches) == 1 else {}

    def _query_status(self):
        """按共享间隔核对请求；临时错误保留有效状态，E92 继续等待原请求。"""
        self.ensure_one()
        if self.state == "accepted":
            return True
        if self._defer_query():
            return False
        if self.move_id and self.duplicate_seen and self.reconcile_required:
            return self._query_document()
        self._assert_config_active()
        if not self.request_id:
            raise UserError(_("This task has no AGT request ID."))
        try:
            response = self._call_agt(
                "/sigt/fe/v1/obterEstado",
                build_status_payload(self.config_id, self.request_id),
            )
        except AgtRuntimeDisabledError as error:
            return self._set_runtime_blocked(error)
        except AgtHttpError as error:
            self.response_json = self._http_error_response(error)
            self._schedule_retry("status_unavailable", str(error)[:4000], retry_after=getattr(error, "retry_after_seconds", 0))
            return False
        except AgtTransportError as error:
            self._schedule_retry("status_unavailable", str(error)[:4000])
            return False
        entry = self._status_entry(response)
        status = entry.get("validationStatus") or entry.get("documentStatus") or ""
        errors = (meaningful_agt_errors(entry.get("errorList"))
                  + meaningful_agt_errors(response.get("requestErrorList"))
                  + meaningful_agt_errors(response.get("errorList")))
        values = {
            "response_json": json.dumps(response, ensure_ascii=False, indent=2),
            "last_status_at": fields.Datetime.now(), "validation_status": status or False,
        }
        if self.move_id and not status and errors and self._has_agt_error_code(errors, TRANSIENT_STATUS_ERROR_CODES):
            values["validation_status"] = self.validation_status
        # E92 是请求尚未完成，不能进入拒绝后的重新上传；混合错误仍走原错误处理。
        if (errors and status not in FINAL_REJECTED_STATES
                and all(self._has_agt_error_code([error], {"E92"}) for error in errors)):
            code, message = self._error_text(errors)
            values.update({
                "state": "pending", "failure_count": 0,
                "error_code": code, "error_message": message,
                "next_attempt_at": fields.Datetime.now() + timedelta(seconds=PENDING_QUERY_DELAY),
            })
            self.write(values)
            return False
        if status in FINAL_VALID_STATES and not errors:
            values.update({
                "state": "accepted",
                "failure_count": 0,
                "reconcile_required": False,
                "next_attempt_at": False,
                "error_code": False,
                "error_message": False,
            })
        elif errors:
            code, message = self._error_text(errors)
            if self._has_agt_error_code(errors, DUPLICATE_DOCUMENT_ERROR_CODES):
                return self._confirm_duplicate_document(
                    response,
                    "E09",
                    message,
                    response_key="statusResponse",
                )
            if self._has_agt_error_code(errors, TRANSIENT_STATUS_ERROR_CODES):
                self.write(values)
                self._schedule_retry(code, message)
                return False
            else:
                values.update({
                    "state": "rejected",
                    "next_attempt_at": False,
                    "error_code": code or status or "rejected",
                    "error_message": message,
                })
        elif status in FINAL_REJECTED_STATES:
            values.update({
                "state": "rejected",
                "next_attempt_at": False,
                "error_code": status,
                "error_message": _("AGT rejected the invoice without error details."),
            })
        else:
            values.update({
                "state": "pending",
                "failure_count": 0,
                "error_code": False,
                "error_message": False,
                "next_attempt_at": fields.Datetime.now() + timedelta(
                    seconds=PENDING_QUERY_DELAY
                ),
            })
        self.write(values)
        return self.state == "accepted"

    def _process_task(self):
        """新任务冻结后发送；恢复时优先查询原请求，避免处理中的请求因查票 E93 被重传。"""
        self.ensure_one()
        if self.state in ("accepted", "manual_review", "rejected"):
            return False
        if not self._within_recovery_budget():
            return False
        if not self.config_id or not self.config_id.active:
            self.write({
                "state": "blocked",
                "next_attempt_at": False,
                "error_code": "configuration_inactive",
                "error_message": _("The AGT configuration is inactive."),
            })
            return False
        try:
            self.config_id._client()._assert_runtime_enabled(invoice_upload=True)
        except AgtRuntimeDisabledError as error:
            return self._set_runtime_blocked(error)
        if not self.payload_json:
            if self.move_id:
                self.move_id._agt_validate_posting_sequences()
            self._prepare_frozen_payload()
            self.write({"state": "queued",
                        "reconcile_required": bool(self.reconcile_required or self.attempt_count
                                                   or self.request_id or self.duplicate_seen),
                        "next_attempt_at": fields.Datetime.now()})
            return False
        if self.request_id:
            return self._query_status()
        if self.reconcile_required:
            return self._query_document(allow_resubmit=True)
        return self._submit_to_agt()

    @api.model
    def _cron_query_pending(self, deactivate=False):
        """旧调度兼容入口不再查询；仅模块升级停用记录，避免运行中的 cron 修改自身锁冲突。"""
        if not self.env.su:
            raise AccessError(_("Only the background worker can process AGT jobs."))
        if deactivate:
            cron = self.env.ref('agt_fe_integration.cron_query_pending', raise_if_not_found=False)
            if cron and cron.active:
                cron.write({'active': False})
        return True

    def action_enqueue_pending(self):
        """管理员为所选可访问的等待验证任务补队列；行锁与身份键防止重复，不改业务状态。"""
        self._check_manager()
        # 与现有人工操作相同：先以原用户校验角色和可读公司范围，再内部排队，保持业务模型只读 ACL。
        for task in self.sudo().sorted("id"):
            task._lock_processing()
            if task.state == "pending":
                task._enqueue_background_job(eta=task.next_attempt_at)
        return True

    def _query_pending_once(self):
        """队列只查询到期等待验证任务；未完成时按 ETA 续排，不提交或补传发票。"""
        self.ensure_one()
        if not self.env.su:
            raise AccessError(_("Only the background worker can process AGT jobs."))
        self.env.cr.execute("SELECT id FROM agt_submission WHERE id = %s FOR UPDATE SKIP LOCKED", [self.id])
        if not self.env.cr.fetchone():
            return False
        self.invalidate_recordset()
        if self.state != "pending" or (self.next_attempt_at and self.next_attempt_at > fields.Datetime.now()):
            return False
        if not self._within_recovery_budget():
            return False
        try:
            result = self._query_status()
        except OperationalError:
            raise
        except Exception as error:
            self._schedule_retry("internal_error", str(error)[:4000])
            result = False
        if self.state in ("pending", "retry_wait"):
            self._enqueue_background_job(eta=self.next_attempt_at)
        return result

    def job_process_submission(self):
        """持锁执行发票上传和查询，遵守重试次数、时限及队列 ETA。"""
        if not self.env.su:
            raise AccessError(_("Only the background worker can process AGT jobs."))
        self._lock_processing()
        if self.state not in ("queued", "retry_wait", "pending"):
            return False
        now = fields.Datetime.now()
        if self.next_attempt_at and self.next_attempt_at > now:
            self._enqueue_background_job(eta=self.next_attempt_at)
            return False
        if self.state == "pending":
            return self._query_pending_once()
        try:
            result = self._process_task()
        except OperationalError:
            raise
        except Exception as error:
            _logger.exception("AGT submission task %s failed", self.id)
            if self.state == "submitting":
                self.reconcile_required = True
            self._schedule_retry("internal_error", str(error)[:4000])
            result = False
        if self.state in ("queued", "retry_wait", "pending"):
            eta = self.next_attempt_at or (
                fields.Datetime.now() + timedelta(seconds=STATUS_QUERY_DELAY)
            )
            self._enqueue_background_job(eta=eta)
        return result

    def _cancel_waiting_jobs(self):
        """取消本任务未执行的旧队列，供接受收尾或人工接管使用；保留执行中及历史作业。"""
        self.ensure_one()
        jobs = self.env["queue.job"].sudo().search([
            ("identity_key", "=", "agt.submission:%s" % self.id),
            ("model_name", "=", self._name),
            ("method_name", "=", "job_process_submission"),
            ("state", "in", ("pending", "enqueued", "wait_dependencies")),
        ])
        jobs.button_cancelled()

    def action_process_now(self, synchronous=False):
        """发票支持同步或队列处理；后续重试和验证按到期时间排队。"""
        self._check_manager()
        self = self.sudo()
        for task in self:
            task._lock_processing()
            if synchronous:
                task._cancel_waiting_jobs()
            if task.state == "accepted":
                continue
            if not task.config_id or not task.config_id.active:
                task.write({"state": "blocked", "next_attempt_at": False})
                continue
            if task.state == "manual_review":
                task.action_resume_recovery(enqueue=not synchronous)
                if not synchronous:
                    continue
            if task.state == "rejected":
                task._archive_and_reset_attempt()
            task.write({"state": "queued", "next_attempt_at": False})
            if synchronous:
                had_payload = bool(task.payload_json)
                task._process_task()
                # 后台故意将冻结与发送拆开；详情页必须在本次点击继续发送新冻结报文。
                if not had_payload and task.payload_json and task.state == 'queued':
                    task._process_task()
                if task.state in ("queued", "retry_wait", "pending"):
                    task._enqueue_background_job(eta=task.next_attempt_at or (
                        fields.Datetime.now() + timedelta(seconds=STATUS_QUERY_DELAY)))
            else:
                task._enqueue_background_job()
        return True

    def action_submit_current(self):
        """发票立即登记当前数据，成功后排队验证。"""
        self.ensure_one()
        self._check_manager()
        task = self.sudo()
        task._lock_processing()
        if task.state == "accepted":
            raise UserError(_("This invoice has already been accepted by AGT and cannot be submitted again."))
        if task.move_id.state != "posted" or task.move_id.move_type not in ("out_invoice", "out_refund"):
            raise UserError(_("Only posted customer invoices and credit notes can be uploaded."))
        config = task._config_for_move(task.move_id)
        if not config or config.company_id != task.company_id or config.environment != task.environment:
            raise UserError(_("The AGT configuration does not match the task company and environment."))
        task.write({"config_id": config.id})
        task._assert_config_active()
        config._client()._assert_runtime_enabled(invoice_upload=True)
        task._cancel_waiting_jobs()
        task._archive_and_reset_attempt()
        task.write({"state": "queued"})
        task._submit_to_agt(query_duplicate=False)
        if task.state in ("queued", "retry_wait", "pending"):
            task._enqueue_background_job(eta=task.next_attempt_at or (
                fields.Datetime.now() + timedelta(seconds=STATUS_QUERY_DELAY)))
        return True

    def _archive_and_reset_attempt(self):
        """保留旧提交审计并重建，发票退款参照已接受原票。"""
        self.ensure_one()
        snapshot = {
            "taskId": self.id,
            "moveId": self.move_id.id,
            "documentNo": self.move_id.name,
            "submissionUUID": self.submission_uuid,
            "requestID": self.request_id,
            "state": self.state,
            "validationStatus": self.validation_status,
            "attemptCount": self.attempt_count,
            "lastAttemptAt": fields.Datetime.to_string(self.last_attempt_at),
            "lastStatusAt": fields.Datetime.to_string(self.last_status_at),
            "errorCode": self.error_code,
            "errorMessage": self.error_message,
            "payloadJSON": self.payload_json,
            "payloadLineMap": self.payload_line_map,
            "responseJSON": self.response_json,
            "archivedAt": fields.Datetime.to_string(fields.Datetime.now()),
        }
        content = json.dumps(snapshot, ensure_ascii=False, indent=2).encode("utf-8")
        if self.payload_json:
            self.env["ir.attachment"].sudo().create({
                "name": "AGT submission attempt %s - %s.json" % (
                    self.id, self.request_id or self.submission_uuid,
                ),
                "type": "binary",
                "datas": base64.b64encode(content),
                "mimetype": "application/json",
                "res_model": self._name,
                "res_id": self.id,
            })
        self.write({
            "submission_uuid": str(uuid.uuid4()),
            "recovery_started_at": False,
            "round_submission_count": 0, "round_query_count": 0,
            "missing_count": 0, "last_missing_at": False, "duplicate_seen": False,
            "failure_count": 0,
            "reconcile_required": False,
            "payload_json": False,
            "payload_line_map": False,
            "payload_digest": False,
            "response_json": False,
            "request_id": False,
            "validation_status": False,
            "next_attempt_at": False,
            "last_status_at": False,
            "error_code": False,
            "error_message": False,
        })
        # 同一事务内重建并冻结，失败时归档和重置一并回滚；后台不再重读客户资料。
        if self.move_id:
            self.move_id._agt_validate_posting_sequences()
        self._prepare_frozen_payload(current_customer=True)
        return True

    def action_resume_recovery(self, enqueue=True):
        """恢复停止任务并保留原文和历史；新一轮实际请求时才计时，默认排队核对。"""
        self._check_manager()
        self = self.sudo()
        for task in self:
            task._lock_processing()
            if task.state not in ("manual_review", "blocked"):
                continue
            task._assert_config_active()
            if task.attempt_count and not task.payload_json:
                raise UserError(_("The original submitted payload is missing; automatic resubmission is not allowed."))
            task.env["agt.submission.attempt"].sudo().create({
                "submission_id": task.id, "operation": "resume",
                "error_code": task.error_code, "error_message": task.error_message,
                "response_json": task.response_json,
            })
            task.write({"state": "queued", "failure_count": 0,
                        "round_submission_count": 1 if task.attempt_count else 0,
                        "round_query_count": 0, "recovery_started_at": False,
                        "missing_count": 0, "last_missing_at": False,
                        "reconcile_required": bool(task.attempt_count or task.request_id),
                        "next_attempt_at": False, "error_code": False, "error_message": False})
            if enqueue:
                task._enqueue_background_job()
        return True

    def action_resubmit(self):
        """重新上传入口复用有界恢复，必须先查询确认未登记，不直接重复发送。"""
        return self.action_resume_recovery()


    def _latest_display_result(self):
        """查询无有效状态时保留上次验证值，消息仍展示本次错误；原始回执留在日志。"""
        self.ensure_one()
        if (self.state == "retry_wait" and self.error_code == "E93"
                and self.missing_count == 1 and not self.duplicate_seen):
            return False, self.error_message
        attempts = self.attempt_log_ids.filtered(
            lambda attempt: attempt.operation in ("registarFactura", "consultarFactura", "obterEstado")
        ).sorted("id", reverse=True)
        latest = attempts[:1]
        raw = latest.response_json if latest else self.response_json
        fallback = latest.error_message if latest else self.error_message
        previous_status = self.validation_status if (
            not latest or (self.move_id and latest.operation in ("consultarFactura", "obterEstado"))) else False
        try:
            response = json.loads(raw) if raw else {}
        except (ValueError, TypeError):
            return previous_status, raw or fallback or False
        if not isinstance(response, dict):
            return previous_status, raw or fallback or False
        entries = [entry for entry in (response.get("documentStatusList") or [])
                   if isinstance(entry, dict) and entry.get("documentNo") == self.move_id.name]
        entry = entries[0] if len(entries) == 1 else {}
        status = (entry.get("validationStatus") or entry.get("documentStatus")
                  or response.get("validationStatus") or response.get("documentStatus"))
        # 状态表示最后有效验证结果，接口错误单独显示在现有消息栏。
        status = status or previous_status
        errors = meaningful_agt_errors(response.get("errorList") or response.get("requestErrorList"))
        errors += meaningful_agt_errors(entry.get("errorList"))
        if errors:
            _, message = self._error_text(errors)
        else:
            message = (response.get("errorMessage") or response.get("message")
                       or response.get("descriptionError") or fallback)
        return status or False, message or False

    def _refresh_accepted_result(self):
        """按共享间隔查验已接受任务，查询错误不清空有效验证状态和首次接受时间。"""
        self.ensure_one()
        if self._defer_query():
            return False
        self._assert_config_active()
        try:
            if self.request_id and not self.reconcile_required:
                response = self._call_agt(
                    "/sigt/fe/v1/obterEstado",
                    build_status_payload(self.config_id, self.request_id),
                )
            else:
                response = self._call_agt(
                    "/sigt/fe/v1/consultarFactura",
                    build_invoice_query_payload(self.config_id, self.move_id.name),
                )
        except (AgtHttpError, AgtTransportError, AgtRuntimeDisabledError) as error:
            self.write({"last_status_at": fields.Datetime.now(),
                        "response_json": self._http_error_response(error) if isinstance(error, AgtHttpError) else False,
                        "error_code": "query_unavailable", "error_message": str(error)[:4000]})
            return False
        self.write({"last_status_at": fields.Datetime.now(),
                    "response_json": json.dumps(response, ensure_ascii=False, indent=2)})
        status, message = self._latest_display_result()
        self.write({"validation_status": status, "error_message": message,
                    "error_code": "query_error" if message else False})
        return True

    def action_query_document(self):
        """持锁预检全部人工查询，等待时仅提示；查询错误产生的更长退避不能被恢复覆盖。"""
        self._check_manager()
        self = self.sudo()
        for task in self:
            task._lock_processing()
            until = task._query_wait_until()
            if until:
                seconds = max(1, ceil((until - fields.Datetime.now()).total_seconds()))
                raise UserError(_("Please wait %(seconds)s seconds before querying AGT again.", seconds=seconds))
        for task in self:
            if task.state == "accepted":
                task._cancel_waiting_jobs()
                task._refresh_accepted_result()
                continue
            recovery = {name: task[name] for name in (
                "state", "next_attempt_at", "failure_count", "missing_count", "last_missing_at",
                "reconcile_required", "round_query_count",
            )}
            if task.request_id and not task.reconcile_required:
                task._query_status()
            else:
                task._query_document()
            if task.state not in ("accepted", "rejected"):
                if task.move_id:
                    now = fields.Datetime.now()
                    recovery["next_attempt_at"] = max(recovery["next_attempt_at"] or now,
                                                      task.next_attempt_at or now,
                                                      task._query_wait_until() or now)
                task.write(recovery)
        return True

    def _query_document(self, allow_resubmit=False):
        """按共享间隔查票；仅后台恢复允许依据两次纯 E93 自动重传。"""
        self.ensure_one()
        if self.state == "accepted":
            return True
        if self._defer_query():
            return False
        self._assert_config_active()
        self.reconcile_required = True
        try:
            response = self._call_agt(
                "/sigt/fe/v1/consultarFactura",
                build_invoice_query_payload(self.config_id, self.move_id.name),
            )
        except AgtRuntimeDisabledError as error:
            return self._set_runtime_blocked(error)
        except AgtHttpError as error:
            self.response_json = self._http_error_response(error)
            errors = meaningful_agt_errors(error.data.get("errorList")) if isinstance(error.data, dict) else []
            codes = [item.get("idError") or item.get("errorCode") or item.get("code")
                     if isinstance(item, dict) else None for item in errors]
            if error.status_code == 400 and codes and all(code == "E93" for code in codes):
                document, number, status = self._document_query_result(error.data)
                if not document and not number:
                    return self._handle_missing_document(allow_resubmit)
            self.write({"missing_count": 0, "last_missing_at": False})
            self._schedule_retry("query_unavailable", str(error)[:4000], retry_after=getattr(error, "retry_after_seconds", 0))
            return False
        except AgtTransportError as error:
            self.write({"missing_count": 0, "last_missing_at": False})
            self._schedule_retry("query_unavailable", str(error)[:4000])
            return False
        self.write({
            "response_json": json.dumps(response, ensure_ascii=False, indent=2),
            "last_status_at": fields.Datetime.now(),
        })
        errors = meaningful_agt_errors(response.get("errorList"))
        document, document_no, status = self._document_query_result(response)
        if errors:
            codes = [item.get("idError") or item.get("errorCode") or item.get("code")
                     if isinstance(item, dict) else None for item in errors]
            if codes and all(code == "E93" for code in codes) and not document and not document_no:
                return self._handle_missing_document(allow_resubmit)
            self.write({"missing_count": 0, "last_missing_at": False})
            code, message = self._error_text(errors)
            self._schedule_retry(code or "query_rejected", message)
        elif document_no == self.move_id.name and isinstance(document, dict) and status in FINAL_REJECTED_STATES:
            self.write({"state": "rejected", "validation_status": status,
                        "next_attempt_at": False, "error_code": status,
                        "error_message": _("AGT rejected the invoice."), "reconcile_required": False})
        elif document_no == self.move_id.name and isinstance(document, dict) and status in FINAL_VALID_STATES:
            self.write({
                "state": "accepted",
                "validation_status": status or "FOUND",
                "error_code": False,
                "error_message": False,
                "next_attempt_at": False,
                "failure_count": 0,
                "reconcile_required": False,
            })
        else:
            self.write({"missing_count": 0, "last_missing_at": False})
            self._schedule_retry("query_empty", _("AGT did not return the requested invoice."))
        return self.state == "accepted"


class AgtSubmissionAttempt(models.Model):
    _name = "agt.submission.attempt"
    _description = "AGT Submission Attempt"
    _order = "id desc"

    submission_id = fields.Many2one("agt.submission", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="submission_id.company_id", store=True, index=True)
    operation = fields.Char(string="Operation", required=True, readonly=True)
    elapsed_seconds = fields.Float(string="Elapsed Seconds", readonly=True)
    error_code = fields.Char(string="Error Code", readonly=True)
    error_message = fields.Text(string="Error Details", readonly=True)
    response_json = fields.Text(string="API Response", readonly=True)
