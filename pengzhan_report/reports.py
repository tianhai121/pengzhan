from base64 import b64encode
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from urllib.parse import quote, urlencode

import qrcode
from num2words import num2words
from PIL import Image

from odoo import models
from odoo.tools import image_data_uri

INVOICES = {"account.report_invoice", "account.report_invoice_with_payments"}
QUOTATION = "sale.report_saleorder"
LUANDA = timezone(timedelta(hours=1))
_PDF = object()


def _date(value, with_time=False):
    """UTC 时间转安哥拉当地时间，历史日期不拼接虚构时分秒。"""
    if not value:
        return ""
    if isinstance(value, datetime):
        value = value.replace(tzinfo=timezone.utc).astimezone(LUANDA)
    return value.strftime("%d/%m/%Y %H:%M:%S" if with_time else "%d/%m/%Y")


def _qr(move):
    """完整查验链接超过版本 4 的容量，按字节长度选版本，居中嵌入 AGT 官方标识。"""
    vat = (move.company_id.vat or "").strip()
    if not vat or not move.name or move.name == "/":
        return False
    params = urlencode({"emissor": vat, "document": move.name}, quote_via=quote, safe="/")
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
    url = "https://quiosqueagt.minfin.gov.ao/facturacao-eletronica/consultar-fe?" + params
    code.add_data(url, optimize=0)
    image = code.make_image().convert("RGB").resize((350, 350), Image.Resampling.NEAREST)
    # 官方附件 https://portaldoparceiro.minfin.gov.ao/doc-agt/doc-agt/2/_attachments/logo.png
    # 白底覆盖范围 60×60，约占整图 2.94%，保留外部静区。
    with Image.open(Path(__file__).parent / "static/img/agt.png") as source:
        logo = source.convert("RGBA").resize((60, 60), Image.Resampling.LANCZOS)
    image.paste("white", (145, 145, 205, 205))
    image.paste(logo, (145, 145), logo)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return image_data_uri(b64encode(buffer.getvalue()))


def _money(value, places=2):
    """按安哥拉葡语格式打印金额，点号分组、逗号标小数，保留币种精度。"""
    return f"{value:,.{places}f}".translate(str.maketrans(",.", ".,"))


def _number(value):
    """保留录入精度，避免大数量被默认六位有效数字截断。"""
    return f"{value:.12f}".rstrip("0").rstrip(".").replace(".", ",")


def _words(currency, value):
    """宽扎按葡语写出主币和小数，其他货币沿用 Odoo 币种名称。"""
    if currency.name != "AOA":
        return currency.amount_to_text(value)
    whole, cents = divmod(round(abs(currency.round(value)) * 100), 100)
    words = num2words(whole, lang="pt") + (" kwanza" if whole == 1 else " kwanzas")
    if cents:
        words += " e " + num2words(cents, lang="pt") + (" cêntimo" if cents == 1 else " cêntimos")
    return (("menos " if value < 0 else "") + words).capitalize() + "."


def _items(doc, sale):
    """报价明细展示含税价，发票明细和两类单据的折前汇总均沿用未税口径。"""
    currency = doc.currency_id
    if sale:
        lines = doc._get_order_lines_to_report()
    elif (not doc.env["account.move.line"].check_access_rights("read", raise_exception=False)
          and doc.env.user.has_group("point_of_sale.group_pos_user") and doc.pos_order_ids):
        # 收银员可读关联发票但无分录行 ACL，只将该票销售明细转换成打印值。
        lines = doc.sudo().invoice_line_ids
    else:
        lines = doc.invoice_line_ids
    rows = []
    grouped = defaultdict(lambda: [0.0, 0.0])
    gross = 0.0
    for line in lines:
        if line.display_type in ("line_note", "line_section"):
            rows.append({"note": line.name})
            continue
        product = line.product_id
        qty = line.product_uom_qty if sale else line.quantity
        uom = line.product_uom if sale else line.product_uom_id
        taxes = line.tax_id if sale else line.tax_ids
        unit = line.price_unit
        untaxed_unit = unit
        if sale or any(t.price_include for t in taxes):
            # 单件原价独立算税，避免全额折扣时反推单价；折后小计直接取订单行金额。
            prices = taxes.with_context(round=False).compute_all(
                unit, currency, 1, product, doc.partner_id
            )
            untaxed_unit = prices["total_excluded"]
            unit = prices["total_included"] if sale else untaxed_unit
        gross += currency.round(untaxed_unit * qty) if line.discount else line.price_subtotal
        labels = []
        values = taxes.compute_all(
            line.price_unit * (1 - line.discount / 100), currency, qty, product,
            doc.partner_id, is_refund=not sale and doc.move_type == "out_refund",
        )
        for tax in values["taxes"]:
            record = taxes.browse(tax["id"])
            rate = _number(record.amount) + "%" if record.amount_type == "percent" else record.name
            label = rate if len(values["taxes"]) == 1 else record.name
            labels.append(label)
            reason = record.exemption_reason.display_name or ""
            group = grouped[(label, reason)]
            group[0] += tax["base"]
            group[1] += tax["amount"]
        rows.append({
            "code": (product.default_code or str(product.id)).strip() if product else "",
            "name": product.name or line.name,
            "quantity": _number(qty) + " " + (uom.name or ""),
            "unit": _money(unit, currency.decimal_places),
            "discount": _number(line.discount) + "%",
            "rates": ", ".join(labels),
            "subtotal": _money(line.price_total if sale else line.price_subtotal, currency.decimal_places),
        })
    return rows, grouped, gross


def _address(partner):
    """沿用国家地址格式，忽略空地址行及其分隔符。"""
    lines = partner._display_address(without_company=True).splitlines()
    return ", ".join(part for line in lines if (part := line.strip(" ,-")))


def _document(doc):
    """仅向模板提供当前公司公开的打印资料，不传递配置、签名或密钥。"""
    doc = doc.with_context(lang="pt_AO")
    sale = doc._name == "sale.order"
    company = doc.company_id
    currency = doc.currency_id
    rows, groups, gross = _items(doc, sale)
    customer = doc.partner_invoice_id if sale else doc.partner_id
    result = {
        "addresses": [_address(company.partner_id), _address(customer)],
        "doc": doc, "kind": "OR", "rows": rows, "groups": groups,
        "customer": customer,
        "banks": company.bank_ids.filtered(lambda b: b.active and b.show_on_invoice),
        "date": _date(doc.date_order) if sale else _date(doc.invoice_date),
        "valid": _date(doc.validity_date) if sale else "",
        "words": _words(currency, doc.amount_total),
        "gross": gross, "discount": currency.round(doc.amount_untaxed - gross),
        "unit": "Kz" if currency.name == "AOA" else currency.name,
        "money": _money, "places": currency.decimal_places,
    }
    if sale:
        return result
    kind = "NC" if doc.move_type == "out_refund" else "FR" if (doc.name or "").startswith("FR ") else "FT"
    config = company._agt_upload_config(required=False)
    payments = []
    if kind == "FR" and doc.env["pos.payment"].check_access_rights("read", raise_exception=False):
        payments = [
            (payment.payment_method_id.name, _date(payment.payment_date), _money(payment.amount, currency.decimal_places))
            for payment in doc.pos_order_ids.payment_ids if payment.amount
        ]
    result.update({
        "payments": payments,
        "kind": kind,
        "time": _date(doc.pz_first_posted_at, True),
        "reference": doc.agt_original_document_no or doc.reversed_entry_id.name or "",
        "reason": doc.reason_cancel or doc.ref or "",
        "software": f"{config.product_id} {config.product_version}" if config else "",
        "validation": config.software_validation_number if config else "",
        "qr": _qr(doc) if doc.agt_series_id else False,
    })
    return result


class ActionsReport(models.Model):
    _inherit = "ir.actions.report"

    def get_paperformat(self):
        """按单据类型选择纸型，税务信息随正文分页，不占用固定页脚。"""
        if self.env.context.get("_pz_pdf") is _PDF:
            if self.report_name == QUOTATION:
                return self.env.ref("pengzhan_report.quotation_a4")
            return self.env.ref("pengzhan_report.a4")
        return super().get_paperformat()

    def _build_wkhtmltopdf_args(self, paperformat_id, *args, **kwargs):
        # 仅整批自定义报价单使用短等待，保留发票、混合单据和其他报表的原参数。
        args_list = super()._build_wkhtmltopdf_args(paperformat_id, *args, **kwargs)
        if (self.env.context.get("_pz_pdf") is _PDF
                and paperformat_id == self.env.ref("pengzhan_report.quotation_a4")
                and "--javascript-delay" in args_list):
            args_list[args_list.index("--javascript-delay") + 1] = "100"
        return args_list

    def _pz_documents(self, name, docs, data):
        """排除形式发票、供应商单据、未过账票和已确认订单。"""
        if name == QUOTATION:
            return docs.filtered(lambda d: d.state in ("draft", "sent"))
        if (data or {}).get("proforma") or self.env.context.get("proforma_invoice"):
            return docs.browse()
        return docs.filtered(lambda d: d.state == "posted" and d.move_type in ("out_invoice", "out_refund"))

    def _get_rendering_context(self, report, docids, data):
        """校验单据读取权限并准备葡语打印内容，不区分 PDF 生成次数。"""
        values = super()._get_rendering_context(report, docids, data)
        if report.report_name in INVOICES | {QUOTATION}:
            selected = self._pz_documents(report.report_name, values["docs"], values)
            selected.check_access_rights("read")
            selected.check_access_rule("read")
            values["pz_docs"] = {doc.id: _document(doc) for doc in selected}
        return values

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        """仅整批均为新版单据时使用专用纸型，混合原生单据时沿用标准设置。"""
        name = self._get_report(report_ref).report_name
        if not res_ids or name not in INVOICES | {QUOTATION}:
            return super()._render_qweb_pdf(report_ref, res_ids, data)
        ids = [res_ids] if isinstance(res_ids, int) else res_ids
        docs = self.env["sale.order" if name == QUOTATION else "account.move"].browse(ids)
        selected = self._pz_documents(name, docs, data)
        if not selected:
            return super()._render_qweb_pdf(report_ref, res_ids, data)
        selected.check_access_rights("read")
        selected.check_access_rule("read")
        renderer = self.with_context(_pz_pdf=_PDF if len(selected) == len(docs) else None)
        return super(ActionsReport, renderer)._render_qweb_pdf(
            report_ref, list(dict.fromkeys(ids)), dict(data or {}, report_type="pdf"),
        )
