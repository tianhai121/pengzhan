import json

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from ..services.agt_client import (
    AgtHttpError,
    AgtRuntimeDisabledError,
    AgtTransportError,
)
from ..services.agt_response import meaningful_agt_errors
from ..services.payload_builder import build_series_query_payload, build_series_request_payload


DOCUMENT_TYPES = [("FT", "Invoice FT"), ("FR", "Invoice Receipt FR"), ("NC", "Credit Note NC")]


class AgtSeries(models.Model):
    _name = "agt.series"
    _description = "AGT Electronic Invoice Series"
    _order = "year desc, document_type, series_code"

    name = fields.Char(compute="_compute_name", store=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company,
        index=True, ondelete="cascade",
    )
    config_id = fields.Many2one(
        "agt.config", required=True, check_company=True, ondelete="restrict"
    )
    environment = fields.Selection(related="config_id.environment", store=True, index=True)
    year = fields.Integer(required=True, default=lambda self: fields.Date.today().year)
    document_type = fields.Selection(DOCUMENT_TYPES, required=True, default="FT")
    establishment_number = fields.Char(required=True, default="SEDE")
    contingency_indicator = fields.Selection(
        [("N", "Normal"), ("C", "Contingency")], required=True, default="N"
    )
    series_code = fields.Char(readonly=True, copy=False, index=True)
    series_status = fields.Selection(
        [("A", "Open"), ("U", "In use"), ("F", "Closed")], readonly=True
    )
    first_document_no = fields.Char(readonly=True)
    last_document_no = fields.Char(readonly=True)
    first_document_created = fields.Char(readonly=True)
    last_document_created = fields.Char(readonly=True)
    authorized_quantity = fields.Char(readonly=True)
    series_creation_date = fields.Date(readonly=True)
    state = fields.Selection(
        [("draft", "Draft"), ("approved", "Approved"), ("error", "Error")],
        required=True, default="draft", index=True, readonly=True,
    )
    request_payload = fields.Text(readonly=True, groups="account.group_account_manager")
    response_payload = fields.Text(readonly=True, groups="account.group_account_manager")
    error_message = fields.Text(readonly=True)
    refresh_request_payload = fields.Text(
        string="Refresh Request", readonly=True, groups="account.group_account_manager"
    )
    refresh_response_payload = fields.Text(
        string="Refresh Response", readonly=True, groups="account.group_account_manager"
    )
    refresh_error_message = fields.Text(string="Refresh Error", readonly=True)
    ir_sequence_id = fields.Many2one("ir.sequence", readonly=True, copy=False)
    journal_id = fields.Many2one(
        "account.journal", readonly=True,
        domain="[('company_id', '=', company_id), ('type', '=', 'sale')]",
    )
    # 共享同一物理序列时追加日记账历史关系，旧单归属保留用于存量兼容。
    journal_ids = fields.Many2many(
        "account.journal", "agt_series_journal_rel", "series_id", "journal_id",
        string="Linked Journals", readonly=True, copy=False,
    )
    binding_type = fields.Selection(
        [("invoice", "Sales Invoice"), ("refund", "Return Invoice")],
        readonly=True,
    )

    _sql_constraints = [
        (
            "company_environment_series_unique",
            "unique(company_id, environment, series_code)",
            "An AGT series can only be registered once per company and environment.",
        ),
    ]

    def _check_manage(self):
        """先校验当前用户和公司规则，再允许指定系列的服务请求。"""
        self.check_access_rights("write")
        self.check_access_rule("write")
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(_("Only accounting administrators can manage AGT series."))

    @api.model_create_multi
    def create(self, values_list):
        """仅允许新建草稿，阻止上下文默认值绕过授权和年度关联字段的写入限制。"""
        if not self.env.su:
            editable = {"company_id", "config_id", "year", "document_type", "establishment_number", "contingency_indicator"}
            if any(key.startswith("default_") and key[8:] in self._fields and key[8:] not in editable | {"state"}
                   for key in self.env.context):
                raise AccessError(_("AGT authorization fields are maintained by the service response."))
            for values in values_list:
                state = values.get("state", self.env.context.get("default_state", "draft"))
                if set(values) - editable - {"state"} or state != "draft":
                    raise AccessError(_("AGT authorization fields are maintained by the service response."))
        return super().create(values_list)

    def write(self, values):
        """阻止客户端伪造授权结果或改变已有批准系列身份。"""
        if not self.env.su:
            editable = {"company_id", "config_id", "year", "document_type", "establishment_number", "contingency_indicator"}
            if set(values) - editable or any(item.state == "approved" for item in self):
                raise AccessError(_("AGT authorization fields are maintained by the service response."))
        return super().write(values)

    @api.depends("document_type", "series_code", "year")
    def _compute_name(self):
        """组合单据类型、系列编码和年份生成清晰的显示名称。"""
        for series in self:
            series.name = "%s %s" % (
                series.document_type or "AGT", series.series_code or series.year or "",
            )

    @api.constrains("company_id", "config_id", "year", "establishment_number")
    def _check_series_values(self):
        """限制配置公司、系列年份和机构编码，防止跨公司申请。"""
        for series in self:
            if series.config_id.company_id != series.company_id:
                raise ValidationError(_("The AGT series configuration belongs to another company."))
            if series.year < 1:
                raise ValidationError(_("The AGT series year must be positive."))
            if not (series.establishment_number or "").strip():
                raise ValidationError(_("The AGT establishment number is required."))

    @api.model
    def _agt_error_text(self, errors):
        """把 AGT 多种错误形态整理成不含凭据的短文本。"""
        messages = []
        for error in meaningful_agt_errors(errors):
            if isinstance(error, dict):
                code = error.get("idError") or error.get("errorCode") or error.get("code") or ""
                description = (
                    error.get("descriptionError")
                    or error.get("errorDescription")
                    or error.get("message")
                    or ""
                )
                messages.append(("%s: %s" % (code, description)).strip(": "))
            elif error:
                messages.append(str(error))
        return "\n".join(messages)[:4000] or _("AGT rejected the request without details.")

    @api.model
    def _upsert_from_agt(self, config, item):
        """按系列编码登记查询结果，并为批准系列保证存在规范的 Odoo 序列。"""
        code = item.get("seriesCode")
        if not code or item.get("documentType") not in ("FT", "FR", "NC"):
            return self
        series = self.search([
            ("company_id", "=", config.company_id.id),
            ("environment", "=", config.environment),
            ("series_code", "=", code),
        ], limit=1)
        values = {
            "company_id": config.company_id.id,
            "config_id": config.id,
            "year": int(item.get("seriesYear") or fields.Date.today().year),
            "document_type": item.get("documentType") or "FT",
            "series_code": code,
            "state": "approved",
            "error_message": False,
        }
        optional_values = {
            "establishment_number": ("establishmentNumber",),
            "series_status": ("seriesStatus",),
            "first_document_no": (
                "firstDocumentApproved", "firstDocumentNo", "firstDocumentNumber",
            ),
            "last_document_no": (
                "lastDocumentApproved", "lastDocumentNo", "lastDocumentNumber",
            ),
            "first_document_created": ("firstDocumentCreated",),
            "last_document_created": ("lastDocumentCreated",),
            "series_creation_date": ("seriesCreationDate",),
        }
        for field_name, response_keys in optional_values.items():
            for response_key in response_keys:
                if response_key in item:
                    values[field_name] = item.get(response_key) or False
                    break
        if "authorizedQuantity" in item:
            values["authorized_quantity"] = str(item.get("authorizedQuantity") or "0")
        if not series:
            values.setdefault("establishment_number", config.default_establishment_number)
            values.setdefault("authorized_quantity", "0")
        if series:
            series.write(values)
            series._create_sequence_once()
            return series
        series = self.create(values)
        series._create_sequence_once()
        return series

    def _apply_successful_request_response(self, response):
        """从申请响应写入已批准系列；空错误占位不影响成功结果，真实错误则不写入。"""
        self.ensure_one()
        result = response.get("seriesFEResult") or {}
        if meaningful_agt_errors(response.get("errorList")) or not result.get("seriesCode"):
            return False
        self.write({
            "series_code": result["seriesCode"],
            "authorized_quantity": str(result.get("authorizedQuantity") or "0"),
            "first_document_no": result.get("firstDocumentNo"),
            "last_document_no": result.get("lastDocumentNo"),
            "series_status": "A",
            "state": "approved",
            "response_payload": json.dumps(response, ensure_ascii=False, indent=2),
            "error_message": False,
        })
        self._create_sequence_once()
        return True

    def _recover_saved_success_response(self):
        """优先恢复已保存的成功响应，避免因旧版误判空错误项而重复申请 AGT 系列。"""
        self.ensure_one()
        if not self.response_payload:
            return False
        try:
            response = json.loads(self.response_payload)
        except (TypeError, ValueError):
            return False
        return isinstance(response, dict) and self._apply_successful_request_response(response)

    def action_request_series(self):
        """向当前环境申请系列并保存完整业务报文及结果，失败时保留可诊断原因。"""
        self._check_manage()
        self = self.sudo()
        failed_messages = []
        for series in self:
            if series._recover_saved_success_response():
                continue
            self.env.cr.execute("SELECT id FROM agt_series WHERE id = %s FOR UPDATE", [series.id])
            series.invalidate_recordset()
            if series.request_payload and not series.response_payload:
                raise UserError(_("The previous series request has an unknown result; reconcile it with AGT before requesting again."))
            if not series.config_id.active:
                raise UserError(_("The AGT configuration is inactive."))
            if series.state == "approved" or series.series_code:
                raise UserError(_("An approved AGT series cannot be requested again."))
            current_year = fields.Date.today().year
            if series.year not in (current_year, current_year + 1):
                raise UserError(_("A new AGT series must use the current or next year."))
            series.config_id._client()._assert_runtime_enabled()
            payload = build_series_request_payload(series.config_id, series)
            series.write({"request_payload": json.dumps(payload, ensure_ascii=False, indent=2)})
            try:
                response = series.config_id._client().post("/sigt/fe/v1/solicitarSerie", payload)
            except (AgtHttpError, AgtRuntimeDisabledError, AgtTransportError) as error:
                message = _("AGT series request failed: %s", error)
                response = error.data if isinstance(error, AgtHttpError) else None
                series.write({
                    "state": "error",
                    "error_message": message[:4000],
                    "response_payload": json.dumps(
                        response, ensure_ascii=False, indent=2
                    ) if response is not None else False,
                })
                failed_messages.append(message)
                continue
            if not series._apply_successful_request_response(response):
                errors = meaningful_agt_errors(response.get("errorList"))
                message = series._agt_error_text(errors)
                series.write({
                    "state": "error", "error_message": message,
                    "response_payload": json.dumps(response, ensure_ascii=False, indent=2),
                })
                failed_messages.append(message)
                continue
        if failed_messages:
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": _("AGT series request failed"),
                    "message": "\n".join(failed_messages)[:4000],
                    "type": "danger",
                    "sticky": True,
                    "next": {"type": "ir.actions.client", "tag": "reload"},
                },
            }
        return True

    def action_refresh_from_agt(self):
        """系列批准后按唯一 seriesCode 向 AGT 查询并更新当前记录，避免导入共享测试数据。"""
        self.ensure_one()
        self._check_manage()
        self = self.sudo()
        if self.state != "approved":
            raise UserError(_("Generate and approve the AGT series before refreshing it."))
        payload = build_series_query_payload(
            self.config_id,
            seriesCode=self.series_code,
            seriesYear=self.year,
            documentType=self.document_type,
            establishmentNumber=self.establishment_number,
        )
        self.write({
            "refresh_request_payload": json.dumps(payload, ensure_ascii=False, indent=2),
            "refresh_response_payload": False,
            "refresh_error_message": False,
        })
        try:
            response = self.config_id._client().post("/sigt/fe/v1/listarSeries", payload)
        except AgtHttpError as error:
            response_text = (
                json.dumps(error.data, ensure_ascii=False, indent=2)
                if error.data is not None else error.text or False
            )
            self.write({
                "refresh_response_payload": response_text,
                "refresh_error_message": str(error)[:4000],
            })
        except (AgtRuntimeDisabledError, AgtTransportError) as error:
            self.refresh_error_message = str(error)[:4000]
        else:
            errors = meaningful_agt_errors(response.get("errorList"))
            items = response.get("seriesInfo") or response.get("seriresInfo") or []
            item = next(
                (entry for entry in items if entry.get("seriesCode") == self.series_code),
                False,
            )
            error_message = self._agt_error_text(errors) if errors else False
            if not error_message and not item:
                error_message = _("AGT did not return the requested series.")
            self.write({
                "refresh_response_payload": json.dumps(response, ensure_ascii=False, indent=2),
                "refresh_error_message": error_message or False,
            })
            if item:
                self._upsert_from_agt(self.config_id, item)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("AGT series"),
                "message": self.refresh_error_message or _("The AGT series was refreshed."),
                "type": "danger" if self.refresh_error_message else "success",
                "sticky": bool(self.refresh_error_message),
                "next": {"type": "ir.actions.client", "tag": "reload"},
            },
        }

    def _create_sequence_once(self):
        """AGT 批准后按授权起号创建规范序列；已有序列只校正身份且不回退计数。"""
        self.ensure_one()
        if self.state != "approved" or not self.series_code:
            raise UserError(_("Only an approved AGT series can create an Odoo sequence."))
        canonical_values = {
            "name": "%s %s" % (self.document_type, self.series_code),
            "code": "agt.%s.%s.%s" % (
                self.company_id.id, self.environment, self.series_code,
            ),
            "company_id": self.company_id.id,
            "implementation": "no_gap",
            "prefix": "%s %s/" % (self.document_type, self.series_code),
            "padding": 0,
            "number_increment": 1,
        }
        if self.ir_sequence_id:
            if self.ir_sequence_id.agt_series_id and self.ir_sequence_id.agt_series_id != self:
                raise UserError(_("The existing Odoo sequence is linked to another AGT series."))
            canonical_values["agt_series_id"] = self.id
            changed_values = {}
            for field_name, value in canonical_values.items():
                current_value = self.ir_sequence_id[field_name]
                if self.ir_sequence_id._fields[field_name].type == "many2one":
                    current_value = current_value.id
                if current_value != value:
                    changed_values[field_name] = value
            if changed_values:
                self.ir_sequence_id.write(changed_values)
            return self.ir_sequence_id
        try:
            first_number = int(self.first_document_no or 1)
        except ValueError as error:
            raise UserError(_("The AGT first document number is invalid.")) from error
        sequence = self.env["ir.sequence"].create({
            **canonical_values,
            "number_next": max(first_number, 1),
            "agt_series_id": self.id,
        })
        self.ir_sequence_id = sequence
        return sequence
