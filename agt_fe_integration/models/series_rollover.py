import json
import logging
from datetime import timedelta

from psycopg2 import OperationalError
from requests.exceptions import ConnectTimeout

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from ..services.agt_client import AgtHttpError, AgtTransportError
from ..services.agt_response import meaningful_agt_errors
from ..services.payload_builder import build_series_query_payload, build_series_request_payload


_logger = logging.getLogger(__name__)
RETRY_MINUTES = (5, 15, 30, 60, 180)


def luanda_today():
    """AGT 年界和申请窗口统一按罗安达时间，不依赖任务用户或服务器时区。"""
    return (fields.Datetime.now() + timedelta(hours=1)).date()


class AgtConfig(models.Model):
    _inherit = "agt.config"

    auto_rollover = fields.Boolean(string="Automatic AGT Series Rollover", copy=False)
    rollover_owner_id = fields.Many2one("res.users", string="Rollover Officer", copy=False)
    rollover_checked = fields.Date(readonly=True, copy=False)
    rollover_cooldown = fields.Datetime(readonly=True, copy=False)

    @api.constrains("rollover_owner_id", "company_id", "auto_rollover")
    def _check_rollover_owner(self):
        """通知只交给有对应公司会计管理权限的内部用户。"""
        for config in self.filtered("auto_rollover"):
            if not config._rollover_owner():
                raise ValidationError(_("Choose an active accounting manager for the issuer company."))

    def _rollover_owner(self, fallback=False):
        """负责人未指定时沿用公司可用的会计管理员。"""
        self.ensure_one()
        domain = [("active", "=", True), ("share", "=", False),
                  ("company_ids", "in", self.company_id.ids),
                  ("groups_id", "in", self.env.ref("account.group_account_manager").ids)]
        if self.rollover_owner_id and not fallback:
            domain.append(("id", "=", self.rollover_owner_id.id))
        return self.env["res.users"].search(domain, order="id", limit=1)

    def _rollover_sources(self):
        """从当前绑定反查并按系列去重；多年离线时沿已核准关联追到最近的过期系列。"""
        journals = self.env["account.journal"].search([
            ("company_id", "=", self.company_id.id), ("type", "=", "sale"),
        ])
        sources = (journals.agt_sequence_id | journals.agt_refund_sequence_id).agt_series_id
        result = self.env["agt.series"]
        for source in sources.filtered(lambda s: s.config_id == self and s.state == "approved"):
            while source.next_series_id and source.year < source.next_series_id.year < luanda_today().year:
                if not source._same_family(source.next_series_id):
                    break
                source = source.next_series_id
            result |= source
        return result


class AgtSeries(models.Model):
    _name = "agt.series"
    _inherit = ["agt.series", "mail.thread", "mail.activity.mixin"]

    next_series_id = fields.Many2one("agt.series", string="Next Series", readonly=True, copy=False, ondelete="restrict")
    previous_series_ids = fields.One2many("agt.series", "next_series_id", string="Previous Series", readonly=True)
    rollover_year = fields.Integer(string="Target Year", readonly=True, copy=False)
    rollover_state = fields.Selection([
        ("pending", "Scheduled"), ("retry", "Retry Scheduled"), ("unknown", "Reconciling"),
        ("received", "Approval Received"), ("ready", "Ready"), ("blocked", "Needs Attention"),
    ], string="Rollover Status", readonly=True, copy=False, index=True)
    rollover_due = fields.Datetime(string="Next Rollover Check", readonly=True, copy=False)
    rollover_error = fields.Text(string="Rollover Error", readonly=True, copy=False)
    rollover_attempts = fields.Integer(string="Rollover Attempts", readonly=True, copy=False)
    rollover_code = fields.Char(string="Confirmed AGT Series Code", copy=False)
    rollover_uuid = fields.Char(string="Rollover Request UUID", readonly=True, copy=False)
    rollover_request = fields.Text(readonly=True, copy=False, groups="account.group_account_manager")
    rollover_response = fields.Text(readonly=True, copy=False, groups="account.group_account_manager")
    rollover_notice = fields.Char(readonly=True, copy=False)
    rollover_queued = fields.Datetime(readonly=True, copy=False)
    rollover_activity_id = fields.Many2one("mail.activity", readonly=True, copy=False, ondelete="set null")

    # 计划直接挂在来源记录上，天然只有一个当前目标；目标不能被两个独立来源合并。
    _sql_constraints = [
        ("one_predecessor", "unique(next_series_id)", "An AGT series can have only one predecessor."),
    ]

    def write(self, values):
        """仅允许本公司会计管理员在暂停期间填写核实的系列号，不允许直接指定后继。"""
        if not self.env.su and "rollover_code" in values:
            self._check_manage()
            if set(values) != {"rollover_code"} or any(s.rollover_state != "blocked" for s in self):
                raise UserError(_("Refresh the rollover status before continuing."))
            return self.sudo().write({"rollover_code": (values["rollover_code"] or "").strip()})
        return super().write(values)

    def _same_family(self, other):
        """同一配置限定公司及环境，再核对票种、营业场所和应急标识。"""
        keys = ("company_id", "config_id", "environment", "document_type", "establishment_number", "contingency_indicator")
        return all(self[key] == other[key] for key in keys)

    def _sequence_for_year(self, year):
        """从日记账绑定点向前或向后按年度匹配；没有有效授权时绝不退回普通号。"""
        self.ensure_one()
        current = self
        while current.year != year:
            other = current.next_series_id if year > current.year else current.previous_series_ids
            if not other or not self._same_family(other) or abs(other.year - year) >= abs(current.year - year):
                raise UserError(_("No linked AGT series is available for the document year."))
            current = other
        if not current.ir_sequence_id or not current.ir_sequence_id.active or current.ir_sequence_id.agt_series_id != current:
            raise UserError(_("The linked AGT sequence is unavailable."))
        return current.ir_sequence_id

    def _rollover_notify(self, stage):
        """同一检查节点只提醒一次，更新已有待办，避免每次轮询都发消息。"""
        if self.rollover_notice == stage and self.rollover_activity_id:
            return
        owner = self.config_id._rollover_owner() or self.config_id._rollover_owner(fallback=True)
        if not owner:
            _logger.warning("AGT rollover %s: no eligible accounting manager", self.id)
            return
        summary = _("Check AGT rollover: %(series)s / %(year)s", series=self.name, year=self.rollover_year or self.year)
        values = dict(user_id=owner.id, summary=summary, date_deadline=luanda_today())
        if self.rollover_activity_id:
            self.rollover_activity_id.write(values)
        else:
            self.rollover_activity_id = self.activity_schedule("mail.mail_activity_data_todo", **values)
        self.rollover_notice = stage

    def _rollover_block(self, reason):
        """永久错误等待负责人核实；保留请求标识，避免人工恢复时重发未知请求。"""
        self.write(dict(rollover_state="blocked", rollover_error=reason, rollover_due=False))
        self._rollover_notify("blocked")

    def _rollover_wait(self, reason, unknown=False, delay=0):
        """按退避间隔重试，未知结果只查询，限流等待时间优先。"""
        count = self.rollover_attempts + 1
        wait = max(delay, RETRY_MINUTES[min(count - 1, 4)] * 60)
        self.write(dict(rollover_state="unknown" if unknown else "retry", rollover_attempts=count,
                        rollover_error=reason, rollover_due=fields.Datetime.now() + timedelta(seconds=wait)))
        if count >= 3:
            self._rollover_notify("delayed")

    def _rollover_journals(self):
        """只继承当前仍绑定原系列或其前序的销售日记账，忽略后来转到其他系列的门店。"""
        origin = self
        sequences = self.ir_sequence_id
        while origin.previous_series_ids and origin.previous_series_ids.year < origin.year:
            origin = origin.previous_series_ids
            sequences |= origin.ir_sequence_id
        slot = "agt_refund_sequence_id" if self.document_type == "NC" else "agt_sequence_id"
        return slot, self.env["account.journal"].search([
            ("company_id", "=", self.company_id.id), ("type", "=", "sale"), (slot, "in", sequences.ids)])

    def _rollover_switch(self, today):
        """按槽位锁定仍指向旧系列的日记账，人工已改绑的记录不覆盖。"""
        target = self.next_series_id
        if not target or target.year != today.year or not self._same_family(target):
            return
        sequence = target._sequence_for_year(today.year)
        if not sequence._agt_authorized_limit() or sequence.number_next_actual > sequence._agt_authorized_limit():
            raise UserError(_("The linked AGT sequence is unavailable."))
        slot, journals = self._rollover_journals()
        if journals:
            self.env.cr.execute("SELECT id FROM account_journal WHERE id IN %s ORDER BY id FOR UPDATE", [tuple(journals.ids)])
            journals.invalidate_recordset()
            (journals & self._rollover_journals()[1]).write({slot: sequence.id})
        if self.rollover_state != "ready":
            self.write(dict(rollover_state="ready", rollover_error=False))
            self.rollover_activity_id.unlink()
        if today.month == 12:
            target._rollover_plan(today)

    def _rollover_plan(self, today):
        """12 月预检，16 日起申请；停机跨年后直接补当前年度，沿用原系列身份。"""
        if self.next_series_id:
            self._rollover_switch(today)
            return
        if self.year > today.year:
            return
        if self.year == today.year and today.month != 12:
            sequence = self.ir_sequence_id
            if (self.series_status not in ("A", "U") or not sequence.active
                    or sequence.number_next_actual > sequence._agt_authorized_limit()):
                self._rollover_notify("current")
            elif self.rollover_notice == "current":
                self.rollover_activity_id.unlink()
            return
        year = max(self.year + 1, today.year)
        if self.rollover_year != year:
            if self.rollover_state in ("unknown", "received", "blocked") and self.rollover_uuid:
                self._rollover_block(_("Resolve the previous AGT request before changing the year."))
                return
            self.write(dict(rollover_year=year, rollover_state="pending", rollover_due=False,
                            rollover_attempts=0, rollover_error=False))
        if not self.rollover_due and self.rollover_state == "pending":
            config = self.config_id
            config._client()._assert_runtime_enabled()
            config._agt_basic_auth()
            build_series_query_payload(config)
            if not self.establishment_number or not self.ir_sequence_id:
                raise UserError(_("Check the AGT establishment and sequence."))
            if year == today.year or today.day >= 16:
                self.rollover_due = fields.Datetime.now()
        if year == today.year or today.day in (20, 25, 30, 31):
            self._rollover_notify(str(today))

    def _rollover_list(self):
        """严格按机构、票种、年份、应急标志筛选，不批量导入 AGT 共享环境数据。"""
        config = self.config_id
        payload = build_series_query_payload(config, seriesYear=self.rollover_year,
                                             documentType=self.document_type,
                                             establishmentNumber=self.establishment_number)
        response = config._client().post("/sigt/fe/v1/listarSeries", payload)
        errors = meaningful_agt_errors(response.get("errorList"))
        if errors:
            raise UserError(self._agt_error_text(errors))
        items = response.get("seriesInfo", response.get("seriresInfo"))
        if not isinstance(items, list):
            raise AgtTransportError("Invalid AGT series list")
        matches = {}
        for item in items:
            if not isinstance(item, dict) or not item.get("seriesCode") or not item.get("seriesContingencyIndicator"):
                raise AgtTransportError("Invalid AGT series")
            if (str(item.get("seriesYear", self.rollover_year)) != str(self.rollover_year)
                    or item.get("documentType", self.document_type) != self.document_type
                    or str(item.get("establishmentNumber", self.establishment_number)) != self.establishment_number
                    or item.get("seriesContingencyIndicator") != self.contingency_indicator
                    or item.get("invoicingMethod", "FESF") != "FESF"):
                continue
            matches[item["seriesCode"]] = item
        return matches

    def _rollover_reconcile(self):
        """排除已归属其他来源的系列，未知申请只核对，不串用另一门店或系统的号码。"""
        matches = self._rollover_list()
        linked = self.search([("config_id", "=", self.config_id.id), ("next_series_id.year", "=", self.rollover_year)])
        for code in linked.next_series_id.mapped("series_code"):
            matches.pop(code, None)
        unknown = self.rollover_state == "unknown"
        if self.rollover_code:
            if self.rollover_code not in matches:
                raise UserError(_("Check the AGT authorization and number range."))
            self._rollover_accept_item(matches[self.rollover_code])
            return
        if not matches:
            if unknown:
                self._rollover_wait(_("Waiting for AGT to confirm the previous request."), unknown=True)
            return
        # 同一机构可以独立申请多条同类型系列，单凭机构、票种和年份不能推断归属。
        confirmed = [item for item in matches.values() if self.rollover_uuid
                     and item.get("submissionUUID") == self.rollover_uuid]
        if len(confirmed) != 1:
            self._rollover_block(_("Confirm the matching AGT series code before continuing."))
            return
        self._rollover_accept_item(confirmed[0])

    def _rollover_accept_item(self, item):
        """仅接管经确认且未使用的有效系列，已有使用记录的远端区间不得从起号重建。"""
        if item.get("seriesStatus") != "A" or item.get("lastDocumentCreated") not in (None, "", 0, "0"):
            raise UserError(_("The selected AGT series is closed or already in use."))
        result = dict(seriesCode=item["seriesCode"], firstDocumentNo=item.get("firstDocumentApproved"),
                      lastDocumentNo=item.get("lastDocumentApproved"), authorizedQuantity=item.get("authorizedQuantity"))
        self._rollover_save({"seriesFEResult": result})

    def _rollover_save(self, response):
        """批准回执单独落库，后续建号失败只能恢复回执。"""
        self.write(dict(rollover_state="received", rollover_response=json.dumps(response, ensure_ascii=False),
                        rollover_due=fields.Datetime.now(), rollover_error=False))

    def _rollover_finish(self):
        """校验批准区间并幂等建号，按当前实际绑定继承共享关系，旧授权记录不改号。"""
        response = json.loads(self.rollover_response)
        result = response["seriesFEResult"]
        code = result["seriesCode"]
        first = int(result.get("firstDocumentNo") or 0)
        last = int(result.get("lastDocumentNo") or 0)
        if (first < 1 or last < first or not isinstance(code, str) or not code.strip()
                or str(result.get("seriesYear", self.rollover_year)) != str(self.rollover_year)
                or result.get("documentType", self.document_type) != self.document_type
                or str(result.get("establishmentNumber", self.establishment_number)) != self.establishment_number
                or result.get("seriesContingencyIndicator", self.contingency_indicator) != self.contingency_indicator):
            raise UserError(_("Check the AGT authorization and number range."))
        target = self.search([("config_id", "=", self.config_id.id), ("series_code", "=", code)], limit=1)
        journals = self._rollover_journals()[1]
        if target:
            if (not self._same_family(target) or target.year != self.rollover_year or target.previous_series_ids
                    or target.state != "approved" or target.series_status != "A" or target.journal_ids
                    or int(target.first_document_no or 0) != first or int(target.last_document_no or 0) != last):
                raise UserError(_("Check the AGT authorization and number range."))
            target._create_sequence_once()
        else:
            target = self.create(dict(company_id=self.company_id.id, config_id=self.config_id.id,
                                      document_type=self.document_type, year=self.rollover_year,
                                      establishment_number=self.establishment_number,
                                      contingency_indicator=self.contingency_indicator,
                                      request_payload=self.rollover_request))
            if not target._apply_successful_request_response(response):
                raise UserError(_("Check the AGT authorization and number range."))
        sequence = target.ir_sequence_id
        if not sequence.active or not first <= sequence.number_next_actual <= sequence._agt_authorized_limit():
            raise UserError(_("The linked AGT sequence is unavailable."))
        target.write(dict(journal_ids=[(6, 0, journals.ids)], journal_id=journals[:1].id,
                          binding_type="refund" if self.document_type == "NC" else "invoice"))
        self.write(dict(next_series_id=target.id, rollover_state="ready", rollover_due=False, rollover_error=False))
        self.rollover_activity_id.unlink()
        self.config_id.rollover_checked = False

    def _rollover_prepare(self):
        """先查询再冻结完整签名请求。进入未知状态后，即使工作进程重启也不会再次发起申请。"""
        if self.rollover_state == "received":
            self._rollover_finish()
            return
        self._rollover_reconcile()
        if self.rollover_state not in ("pending", "retry"):
            return
        self.config_id._client()._assert_runtime_enabled()
        # 签名使用目标年，禁止修改已批准的来源年度或在签名后替换年份。
        request = self.new(dict(year=self.rollover_year, document_type=self.document_type,
                                establishment_number=self.establishment_number,
                                contingency_indicator=self.contingency_indicator))
        payload = build_series_request_payload(self.config_id, request)
        self.write(dict(rollover_request=json.dumps(payload, ensure_ascii=False), rollover_response=False,
                        rollover_uuid=payload["submissionUUID"], rollover_state="unknown",
                        rollover_due=fields.Datetime.now() + timedelta(minutes=10)))
        return payload["submissionUUID"]

    def _rollover_send(self):
        """只发送本轮新冻结的一次请求；业务拒绝、限流和传输结果不明分开处理。"""
        response = self.config_id._client().post("/sigt/fe/v1/solicitarSerie", json.loads(self.rollover_request))
        errors = meaningful_agt_errors(response.get("errorList"))
        if errors:
            self.rollover_response = json.dumps(response, ensure_ascii=False)
            reason = self._agt_error_text(errors)
            if "E33" in reason or "FE-RNG-055" in reason:
                self._rollover_wait(reason)
            else:
                self._rollover_block(reason)
        elif (response.get("seriesFEResult") or {}).get("seriesCode"):
            self._rollover_save(response)
        else:
            self._rollover_wait(_("Waiting for AGT to confirm the previous request."), unknown=True)

    def _rollover_run(self, sending=False):
        """隔离单条计划失败；未收到确定响应的创建操作只允许查询恢复。"""
        try:
            with self.env.cr.savepoint():
                if sending:
                    self._rollover_send()
                else:
                    return self._rollover_prepare()
        except OperationalError:
            raise
        except AgtHttpError as exc:
            unknown = self.rollover_state == "unknown"
            if exc.status_code == 429:
                delay = exc.retry_after_seconds or 120
                self.config_id.rollover_cooldown = fields.Datetime.now() + timedelta(seconds=delay)
                self._rollover_wait(str(exc), unknown=unknown and not sending, delay=delay)
            elif exc.status_code >= 500 or exc.status_code == 408:
                self._rollover_wait(str(exc), unknown=unknown)
            else:
                errors = meaningful_agt_errors(exc.data.get("errorList")) if isinstance(exc.data, dict) else []
                if sending and errors:
                    self.rollover_response = json.dumps(exc.data, ensure_ascii=False)
                self._rollover_block(self._agt_error_text(errors) if errors else str(exc))
        except AgtTransportError as exc:
            unsent = sending and isinstance(exc.__cause__, ConnectTimeout)
            self._rollover_wait(_("AGT connection error."), unknown=self.rollover_state == "unknown" and not unsent)
        except UserError as exc:
            self._rollover_block(str(exc))
        except Exception:
            _logger.exception("AGT rollover processing failed for series %s", self.id)
            self._rollover_block(_("Check the AGT authorization and number range."))


    def _rollover_lock(self):
        """同一配置串行查询与发送，避免共享系列、计划任务和队列并发消耗编号。"""
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM agt_config WHERE id=%s FOR UPDATE SKIP LOCKED", [self.config_id.id])
        if not self.env.cr.fetchone():
            return False
        self.env.cr.execute("SELECT id FROM agt_series WHERE id=%s FOR UPDATE SKIP LOCKED", [self.id])
        if not self.env.cr.fetchone():
            return False
        self.invalidate_recordset()
        self.config_id.invalidate_recordset()
        return True

    def _rollover_eligible(self, today):
        """执行前复查开关、环境、年度窗口与当前绑定，作废任务不能触发远端请求。"""
        config = self.config_id
        return (config.active and config.auto_rollover and self in config._rollover_sources()
                and not self.next_series_id and self.rollover_year > self.year
                and (self.rollover_year == today.year or
                     (self.rollover_year == today.year + 1 and (today.month, today.day) >= (12, 16)))
                and (not config.rollover_cooldown or config.rollover_cooldown <= fields.Datetime.now()))

    def job_rollover(self):
        """使用独立事务依次持久化请求、回执和序列；不提交调用方的发票或队列事务。"""
        self.ensure_one()
        if self.env.uid != SUPERUSER_ID:
            raise AccessError(_("Only the background worker can process AGT jobs."))
        token = None
        for phase in ("prepare", "send", "finish"):
            with self.env.registry.cursor() as cr:
                series = api.Environment(cr, self.env.uid, {})["agt.series"].browse(self.id)
                if not series._rollover_lock() or not series._rollover_eligible(luanda_today()):
                    return
                series = series.with_company(series.company_id)
                if phase == "prepare":
                    if not series.rollover_due or series.rollover_due > fields.Datetime.now():
                        return
                    series.rollover_queued = False
                    token = series._rollover_run()
                elif phase == "send":
                    if token and series.rollover_uuid == token and series.rollover_state == "unknown":
                        series._rollover_run(sending=True)
                elif series.rollover_state == "received":
                    series._rollover_run()
                if not token and series.rollover_state != "received":
                    return
                if phase == "send" and series.rollover_state != "received":
                    return

    @api.model
    def _cron_rollover(self):
        """每日预检和换绑，每分钟派发到期计划；队列停顿十分钟后由 cron 单条接管。"""
        if self.env.uid != SUPERUSER_ID:
            raise AccessError(_("Only the background worker can process AGT jobs."))
        today, now = luanda_today(), fields.Datetime.now()
        configs = self.env["agt.config"].search([("auto_rollover", "=", True)])
        for config in configs:
            if config.rollover_checked != today:
                for series in config._rollover_sources():
                    try:
                        with self.env.cr.savepoint():
                            series.with_company(config.company_id)._rollover_plan(today)
                    except OperationalError:
                        raise
                    except UserError as exc:
                        if not series.rollover_year:
                            series.rollover_year = max(today.year, series.year + 1)
                        series._rollover_block(str(exc))
                config.rollover_checked = today
        if not configs:
            return
        due = self.search([("config_id", "in", configs.ids), ("rollover_due", "<=", now),
                           ("rollover_state", "in", ("pending", "retry", "received", "unknown"))],
                          order="rollover_due,id")
        fallback = False
        for series in due:
            if not series._rollover_eligible(today):
                continue
            if not series.rollover_queued:
                series.rollover_queued = now
                series.with_company(series.company_id).with_delay(
                    channel="root.agt", identity_key="agt.rollover:%s" % series.id,
                    description=_("AGT rollover: %s", series.name),
                ).job_rollover()
            elif not fallback and series.rollover_queued <= now - timedelta(minutes=10):
                fallback = True
                series.job_rollover()

    def action_rollover_retry(self):
        """会计管理员修复配置后恢复；有未决请求时只查回执，不能重发。"""
        self.ensure_one()
        self._check_manage()
        if not self._rollover_lock() or self.rollover_state != "blocked":
            raise UserError(_("Refresh the rollover status before continuing."))
        series = self.sudo()
        if not series.config_id.active or not series.config_id.auto_rollover:
            raise UserError(_("Enable automatic rollover for this company first."))
        if series.next_series_id:
            series._rollover_switch(luanda_today())
            return True
        response = json.loads(series.rollover_response or "{}")
        status = "pending"
        if (response.get("seriesFEResult") or {}).get("seriesCode"):
            status = "received"
        elif series.rollover_uuid and not meaningful_agt_errors(response.get("errorList")):
            status = "unknown"
        series.write(dict(rollover_state=status, rollover_due=fields.Datetime.now(), rollover_queued=False))
        return True
