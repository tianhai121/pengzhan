import json
from urllib.parse import urlsplit

import requests

from odoo import _
from odoo.exceptions import UserError

from ..rate_limit import rate_limit_delay
from .runtime_gate import evaluate_environment_gate


class AgtRuntimeDisabledError(UserError):
    """表示当前进程未通过对应 AGT 环境变量放行，且尚未发出网络请求。"""


class AgtTransportError(Exception):
    """表示未收到可判定的 AGT 响应，调用方必须避免盲目重发。"""


class AgtHttpError(Exception):
    """封装 AGT 明确返回的 HTTP 错误及可选结构化响应。"""

    def __init__(self, status_code, data=None, text="", retry_after=None):
        """保存响应和429等待秒数，供任务遵守对端冷却时间；不记录认证信息。"""
        super().__init__("AGT HTTP %s" % status_code)
        self.status_code = status_code
        self.data = data
        self.text = (text or "")[:2000]
        self.retry_after_seconds = rate_limit_delay(
            json.dumps(data, ensure_ascii=False) if data is not None else text, retry_after
        ) if status_code == 429 else 0


class AgtClient:
    """使用配置中的环境、Basic Auth 和 TLS 策略访问 AGT REST 服务。"""

    def __init__(self, config):
        """绑定单一公司及环境配置，防止请求期间跨公司取错凭据。"""
        self.config = config

    def _assert_runtime_enabled(self, *, invoice_upload=False):
        """检查目标环境；HML 默认允许，正式请求仍须正式实例及上传开关。"""
        runtime_environment = {
            "hml": "test",
            "prd": "production",
        }.get(self.config.environment)
        enabled, reason = evaluate_environment_gate(runtime_environment, invoice_upload=invoice_upload)
        if enabled:
            return True
        # 队列没有 HTTP 会话，沿用配置记录上下文的语言生成拦截说明。
        context = self.config.env.context
        if reason == "instance_not_production":
            message = _("AGT production access requires ODOO_ENV=production.")
        elif reason == "production_disabled":
            message = _(
                "AGT production access is disabled by PENGZHAN_AGT_UPLOAD_ENABLED."
            )
        else:
            message = _("The configured AGT runtime environment is invalid.")
        raise AgtRuntimeDisabledError(message)

    def post(self, endpoint, payload, *, before_request=None):
        """验证环境、地址和报文后，发送前触发计时回调；禁止 HML 借错误地址或跳转访问正式接口。"""
        invoice_upload = endpoint.rstrip("/").rsplit("/", 1)[-1].lower() == "registarfactura"
        self._assert_runtime_enabled(invoice_upload=invoice_upload)
        base_url = self.config._agt_base_url().rstrip("/")
        if self.config.environment == "hml":
            parsed = urlsplit(base_url)
            if (parsed.scheme != "https" or parsed.netloc.lower() not in (
                "sifphml.minfin.gov.ao", "sifphml.minfin.gov.ao:443",
            ) or parsed.query or parsed.fragment):
                raise AgtRuntimeDisabledError(_("The AGT HML address must use the official HML host."))
        url = f"{base_url}{endpoint}"
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        auth = self.config._agt_basic_auth()
        timeout = (self.config.timeout_seconds, self.config.timeout_seconds)
        verify_ssl = self.config.verify_ssl
        if before_request:
            before_request()
        try:
            response = requests.post(
                url,
                data=body,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                auth=auth,
                timeout=timeout,
                verify=verify_ssl,
                allow_redirects=False,
            )
        except requests.RequestException as error:
            raise AgtTransportError(str(error)) from error
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.status_code >= 300:
            raise AgtHttpError(response.status_code, data=data, text=response.text, retry_after=response.headers.get("Retry-After"))
        if not isinstance(data, dict):
            raise AgtTransportError("AGT returned a non-JSON response")
        return data
