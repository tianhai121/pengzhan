"""AGT 官方 JSF 查询适配器，不依赖 Odoo，不保存查询历史。"""
import logging
import re
import ssl
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
import truststore
from lxml import etree, html

URL = "https://portaldocontribuinte.minfin.gov.ao/consultar-nif-do-contribuinte"
_logger = logging.getLogger(__name__)


def query_failure(code, stage, status=None):
    """记录不含税号、会话或响应正文的失败原因，供界面区分网络与协议错误。"""
    _logger.warning("AGT NIF lookup failed: stage=%s code=%s http_status=%s", stage, code, status)
    return {"state": "error", "error_code": code, "error_stage": stage}


class SystemTrustAdapter(requests.adapters.HTTPAdapter):
    """使用系统信任根并补齐 AGT 网站遗漏的公开中间证书，始终校验主机名。"""

    @staticmethod
    def _ssl_context():
        """补入 DigiCert 官方中间证书供链构建，不关闭验证或启用部分链信任。"""
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        certificate = Path(__file__).resolve().parents[1] / "certs" / "digicert_global_g2_tls_rsa_sha256_2020_ca1.pem"
        context.load_verify_locations(cafile=str(certificate))
        return context

    def init_poolmanager(self, connections, maxsize, block=False, **kwargs):
        """为税号查询连接池补齐证书链，不修改全局 SSL 行为。"""
        kwargs["ssl_context"] = self._ssl_context()
        return super().init_poolmanager(connections, maxsize, block=block, **kwargs)

    def proxy_manager_for(self, proxy, **kwargs):
        """显式代理连接沿用补链后的验证策略，避免绕过直连池的 TLS 配置。"""
        kwargs["ssl_context"] = self._ssl_context()
        return super().proxy_manager_for(proxy, **kwargs)


def query_nif(nif):
    """实时查询官方表单，分阶段返回失败原因且不把通信异常误判为未登记。"""
    stage = "get_form"
    try:
        with requests.Session() as session:
            session.mount("https://", SystemTrustAdapter(max_retries=0))
            response = session.get(URL, timeout=(5, 15), allow_redirects=False)
            response.raise_for_status()
            if response.is_redirect:
                return query_failure("redirect", stage, response.status_code)
            document = html.fromstring(response.content)
            inputs = document.xpath('//input[contains(@name, ":txtNIFNumber")]')
            if len(inputs) != 1:
                return query_failure("form_changed", stage)
            input_node = inputs[0]
            form = input_node.xpath('ancestor::form')[0]
            buttons = form.xpath('.//button[contains(., "Pesquisar")]')
            if len(buttons) != 1:
                return query_failure("form_changed", stage)
            button = buttons[0]
            source = re.search(r"\bs:[\"']([^\"']+)", button.get("onclick", ""))
            source = source.group(1) if source else button.get("name") or button.get("id")
            action = urljoin(URL, form.get("action", ""))
            if urlparse(action).netloc != urlparse(URL).netloc or urlparse(action).scheme != "https" or not source:
                return query_failure("form_changed", stage)
            data = {node.get("name"): node.get("value", "") for node in form.xpath('.//input[@type="hidden"]') if node.get("name")}
            if not data.get("javax.faces.ViewState"):
                return query_failure("form_changed", stage)
            data.update({input_node.get("name"): nif, "javax.faces.partial.ajax": "true", "javax.faces.source": source, "javax.faces.partial.execute": form.get("id"), "javax.faces.partial.render": "showpanelNIF", source: source})
            stage = "submit_query"
            response = session.post(action, data=data, headers={"Faces-Request": "partial/ajax", "Referer": URL}, timeout=(5, 15), allow_redirects=False)
            response.raise_for_status()
            if response.is_redirect:
                return query_failure("redirect", stage, response.status_code)
            stage = "parse_result"
            result = parse_result(response.content, nif)
            return query_failure("response_changed", stage) if result["state"] == "error" else result
    except requests.exceptions.SSLError:
        return query_failure("tls_error", stage)
    except requests.Timeout:
        return query_failure("timeout", stage)
    except requests.HTTPError as error:
        return query_failure("http_error", stage, error.response.status_code if error.response is not None else None)
    except requests.RequestException:
        return query_failure("connection_error", stage)
    except (ValueError, IndexError, etree.LxmlError):
        return query_failure("response_changed", stage)


def parse_result(content, nif):
    """仅解析官方部分响应中的文本字段，税号完全匹配才认定已登记。"""
    tree = etree.fromstring(content, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    panels = tree.xpath('.//update[@id="showpanelNIF"]')
    if len(panels) != 1:
        return {"state": "error"}
    markup = panels[0].text or ""
    panel = html.fromstring(markup or "<div/>")
    identifiers = panel.xpath('//*[@id="taxPayerNidId"]')
    if identifiers:
        if len(identifiers) != 1 or identifiers[0].text_content().strip().upper() != nif:
            return {"state": "error"}
        values = {}
        for group in panel.xpath('//*[contains(concat(" ", normalize-space(@class), " "), " form-group ")]'):
            labels = [" ".join(node.text_content().split()) for node in group.xpath('.//label')]
            for label, key in (("Nome:", "official_name"), ("Tipo:", "taxpayer_type"), ("Estado:", "registration_state")):
                if label in labels and labels.index(label) + 1 < len(labels):
                    values[key] = labels[labels.index(label) + 1]
        if not all(values.get(key) for key in ("official_name", "taxpayer_type", "registration_state")):
            return {"state": "error"}
        return dict(values, state="found")
    scripts = " ".join(tree.xpath('.//eval/text()') + tree.xpath('.//update/text()'))
    contents = panel.xpath('//*[@id="showpanelNIF_content"]')
    empty_result = not (contents[0] if contents else panel).text_content().strip()
    if re.search(r"detail\s*:\s*['\"]NIF não encontrado['\"]", scripts) and empty_result:
        return {"state": "not_found"}
    return {"state": "error"}
