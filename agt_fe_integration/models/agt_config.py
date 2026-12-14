import base64
import binascii
import json
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..services.agt_client import AgtClient, AgtHttpError, AgtTransportError
from ..services.agt_response import meaningful_agt_errors
from ..services.payload_builder import build_series_query_payload, jws_rs256


class AgtConfig(models.Model):
    _name = "agt.config"
    _description = "AGT Electronic Invoice Configuration"
    _rec_name = "name"

    _order = "company_id, environment"

    @api.model
    def _default_name(self):
        """按当前用户语言返回可翻译的 AGT 配置默认名称。"""
        return _("AGT Electronic Invoicing")

    name = fields.Char(required=True, default=_default_name)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        "res.company", string="Issuer Company", required=True,
        default=lambda self: self.env.company,
        index=True, ondelete="cascade",
        help="Odoo company that issues the invoices and supplies the taxpayer number in AGT requests.",
    )
    issuer_tax_id = fields.Char(
        string="Issuer Tax Number", related="company_id.vat", readonly=True,
        help="Tax number of the actual company using the system and issuing the invoice.",
    )
    environment = fields.Selection(
        [("hml", "Homologation (HML)"), ("prd", "Production (PRD)")],
        required=True, default="hml", index=True,
    )
    hml_api_base_url = fields.Char(
        required=True, default="https://sifphml.minfin.gov.ao"
    )
    prd_api_base_url = fields.Char(
        required=True, default="https://sifp.minfin.gov.ao"
    )
    username = fields.Char(required=True, groups="base.group_system")
    password = fields.Char(required=True, copy=False, groups="base.group_system")
    software_company_name = fields.Char(
        string="Software Company Name", groups="base.group_system",
        help="Legal name of the software producer registered with AGT.",
    )
    product_id = fields.Char(required=True, groups="base.group_system")
    product_version = fields.Char(required=True, groups="base.group_system")
    software_validation_number = fields.Char(required=True, groups="base.group_system")
    software_signature = fields.Text(
        string="Software Signature",
        copy=False,
        groups="base.group_system",
        help="Optional pre-generated JWS. When set, it is used before the software private key.",
    )
    software_private_key = fields.Binary(
        attachment=True, copy=False, groups="base.group_system"
    )
    software_private_key_filename = fields.Char(groups="base.group_system")
    document_private_key = fields.Binary(
        string="Issuer Private Key",
        required=True, attachment=True, copy=False, groups="base.group_system",
        help="RSA private key issued or registered for the invoice issuer. PEM content is required; both .pem and .txt file extensions are accepted.",
    )
    document_private_key_filename = fields.Char(
        string="Issuer Private Key Filename", groups="base.group_system"
    )
    default_eac_code = fields.Char(string="Default EAC Code", size=5)
    default_establishment_number = fields.Char(
        string="Default Establishment", required=True, default="SEDE"
    )
    timeout_seconds = fields.Integer(required=True, default=60)
    verify_ssl = fields.Boolean(required=True, default=True)

    _sql_constraints = [
        (
            "company_environment_unique",
            "unique(company_id, environment)",
            "Only one AGT configuration is allowed for each company and environment.",
        ),
    ]


    @api.constrains(
        "company_id", "default_eac_code", "timeout_seconds",
        "hml_api_base_url", "prd_api_base_url",
    )
    def _check_configuration(self):
        """校验开票公司税号，并检查活动代码、超时和 HTTPS 地址。"""
        for config in self:
            vat = (config.company_id.vat or "").strip()
            if not vat or not vat.isdigit() or len(vat) > 15:
                raise ValidationError(_("The company must have a numeric AGT tax number."))
            if config.default_eac_code and (
                len(config.default_eac_code) != 5 or not config.default_eac_code.isdigit()
            ):
                raise ValidationError(_("The default EAC code must contain five digits."))
            if config.timeout_seconds < 10 or config.timeout_seconds > 300:
                raise ValidationError(_("The AGT timeout must be between 10 and 300 seconds."))
            for url in (config.hml_api_base_url, config.prd_api_base_url):
                parsed = urlsplit(url or "")
                if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                        or parsed.password or parsed.query or parsed.fragment):
                    raise ValidationError(_("AGT API addresses must use HTTPS."))

    @api.constrains("company_id", "active")
    def _check_single_active_config(self):
        """确保每个开票公司只有一个活动环境，由 AGT 配置自身决定当前使用环境。"""
        for config in self.filtered("active"):
            if self.search_count([
                ("company_id", "=", config.company_id.id),
                ("active", "=", True),
                ("id", "!=", config.id),
            ]):
                raise ValidationError(_("Only one active AGT configuration is allowed for each issuer company."))

    @api.constrains(
        "software_signature", "software_private_key", "document_private_key",
        "product_id", "product_version", "software_validation_number",
    )
    def _check_private_keys(self):
        """确认软件签名或私钥至少存在，并验证当前实际需要使用的 RSA 私钥。"""
        for config in self:
            if not config.software_signature and config.software_private_key:
                config._load_private_key(config.software_private_key, _("software"))
            elif not config.software_signature:
                raise ValidationError(_("A software signature or software private key is required."))
            if config.document_private_key:
                config._load_private_key(config.document_private_key, _("document"))

    def _load_private_key(self, value, purpose):
        """解析 Odoo Binary 中的未加密 PEM RSA 私钥，错误信息不包含密钥内容。"""
        try:
            encoded = value.encode("ascii") if isinstance(value, str) else value
            key = serialization.load_pem_private_key(
                base64.b64decode(encoded, validate=True), password=None
            )
        except (TypeError, ValueError) as error:
            raise ValidationError(_("The AGT %(purpose)s private key is invalid.", purpose=purpose)) from error
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValidationError(_("The AGT %(purpose)s private key must be RSA.", purpose=purpose))
        return key

    def _software_private_key(self):
        """返回当前配置的软件签名私钥。"""
        self.ensure_one()
        return self._load_private_key(self.software_private_key, _("software"))

    def _software_info_detail(self):
        """生成软件身份明细，固定使用产品标识、软件版本和认证编号。"""
        self.ensure_one()
        detail = {
            "productId": self.product_id,
            "productVersion": self.product_version,
            "softwareValidationNumber": self.software_validation_number,
        }
        return detail

    def _configured_software_signature(self, expected_payload):
        """规范并校验人工配置的 JWS，确保其载荷与当前软件身份完全一致。"""
        self.ensure_one()
        signature = "".join((self.software_signature or "").split())
        if not signature:
            return False
        parts = signature.split(".")
        if len(parts) != 3 or not all(parts):
            raise ValidationError(_("The configured software signature must use JWS compact serialization."))
        try:
            decoded = []
            for part in parts[:2]:
                padding_size = (-len(part)) % 4
                raw = base64.b64decode(
                    (part + "=" * padding_size).encode("ascii"), altchars=b"-_", validate=True
                )
                decoded.append(json.loads(raw.decode("utf-8")))
            signature_padding = (-len(parts[2])) % 4
            base64.b64decode(
                (parts[2] + "=" * signature_padding).encode("ascii"),
                altchars=b"-_",
                validate=True,
            )
        except (UnicodeError, ValueError, TypeError, binascii.Error, json.JSONDecodeError) as error:
            raise ValidationError(_("The configured software signature is not a valid JWS.")) from error
        header, payload = decoded
        if not isinstance(header, dict) or header.get("alg") != "RS256":
            raise ValidationError(_("The configured software signature must use RS256."))
        if payload != expected_payload:
            differences = []
            payload = payload if isinstance(payload, dict) else {}
            for field_name in sorted(set(expected_payload) | set(payload)):
                if field_name not in payload:
                    differences.append(_(
                        "the signature is missing %(field)s (current value: %(value)s)",
                        field=field_name,
                        value=expected_payload[field_name],
                    ))
                elif field_name not in expected_payload:
                    differences.append(_(
                        "the signature contains an extra %(field)s (value: %(value)s)",
                        field=field_name,
                        value=payload[field_name],
                    ))
                elif payload[field_name] != expected_payload[field_name]:
                    differences.append(_(
                        "%(field)s is %(signed)s in the signature but %(current)s in the current configuration",
                        field=field_name,
                        signed=payload[field_name],
                        current=expected_payload[field_name],
                    ))
            raise ValidationError(_(
                "The configured software signature payload does not match the software information: %(details)s.",
                details="; ".join(differences),
            ))
        return signature

    def action_test_agt_connection(self):
        """管理员只读查询验证连接及签名；空序列可成功，AGT 拒绝保持原文。"""
        self.ensure_one()
        # 配置写权限只授予系统管理员，并保留当前公司的记录规则。
        self.check_access_rights("write")
        self.check_access_rule("write")
        payload = build_series_query_payload(self)
        try:
            response = self._client().post("/sigt/fe/v1/listarSeries", payload)
        except AgtHttpError as error:
            detail = (json.dumps(error.data, ensure_ascii=False, indent=2)
                      if error.data is not None else error.text or str(error))
            raise UserError(detail) from None
        except AgtTransportError as error:
            raise UserError(str(error)) from None
        result = response.get("seriesListResult")
        bodies = (response, result) if isinstance(result, dict) else (response,)
        verified = False
        for body in bodies:
            if (meaningful_agt_errors(body.get("errorList"))
                    or meaningful_agt_errors(body.get("errorEntry"))
                    or (body.get("resultCode") is not None and str(body["resultCode"]) != "1")):
                raise UserError(json.dumps(response, ensure_ascii=False, indent=2))
            items = body.get("seriesInfo", body.get("seriresInfo"))
            verified = verified or str(body.get("resultCode")) == "1" or (
                isinstance(items, list) and all(isinstance(item, dict) for item in items)
            )
        if not verified:
            raise UserError(json.dumps(response, ensure_ascii=False, indent=2))
        return {
            "type": "ir.actions.client", "tag": "display_notification",
            "params": {
                "title": _("AGT Connection Verified"), "type": "success",
                "message": _("AGT accepted the signed series query in %(environment)s.",
                             environment=self.environment.upper()),
            },
        }

    def action_generate_software_signature(self):
        """使用当前软件资料和软件私钥重新生成 JWS，并覆盖已有固定软件签名。"""
        self.ensure_one()
        self.check_access_rights("write")
        self.check_access_rule("write")
        signature = jws_rs256(self._software_info_detail(), self._software_private_key())
        self.software_signature = signature
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Software Signature"),
                "message": _("The software signature was generated and replaced."),
                "type": "success",
            },
        }

    def _document_private_key(self):
        """返回当前公司的发票及服务请求签名私钥。"""
        self.ensure_one()
        return self._load_private_key(self.document_private_key, _("document"))

    def _agt_base_url(self):
        """仅按持久化环境选择 HML 或 PRD 地址，不受进程环境变量覆盖。"""
        self.ensure_one()
        return self.prd_api_base_url if self.environment == "prd" else self.hml_api_base_url

    def _agt_basic_auth(self):
        """返回当前配置 Basic Auth 元组，仅供 HTTP 边界即时使用。"""
        self.ensure_one()
        if not self.username or not self.password:
            raise UserError(_("AGT username and password are required."))
        return self.username, self.password

    def _client(self):
        """创建绑定当前公司环境的 AGT 客户端。"""
        self.ensure_one()
        return AgtClient(self.sudo())




    def write(self, values):
        """有上传或系列历史后锁定公司和环境，切换环境使用独立配置记录。"""
        if {"company_id", "environment"} & set(values):
            for config in self:
                changed = ("company_id" in values and values["company_id"] != config.company_id.id) or (
                    "environment" in values and values["environment"] != config.environment)
                if changed and (self.env["agt.submission"].sudo().search_count([("config_id", "=", config.id)]) or
                                self.env["agt.series"].sudo().search_count([("config_id", "=", config.id)])):
                    raise ValidationError(_("The company and environment cannot change after AGT records exist."))
        return super().write(values)
