import base64
import json
import uuid
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, ROUND_HALF_UP

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from odoo import fields, _
from odoo.exceptions import UserError
from odoo.addons.agt_fe_integration.services.customer_nif import normalize_customer_nif, valid_customer_nif
from odoo.addons.agt_fe_integration.services.refund_balance import tax_key


SCHEMA_VERSION = "2.0"
STATUS_SCHEMA_VERSION = "1.2"
TWOPLACES = Decimal("0.01")
UNIT_PRICE_PRECISION = Decimal("0.00000001")


def _decimal(value):
    """通过字符串转换金额，避免二进制浮点误差进入 AGT 报文。"""
    return Decimal(str(value or 0))


def _money(value, rounding=ROUND_HALF_UP):
    """按指定规则把正金额量化到分并输出 JSON 数值。"""
    return float(abs(_decimal(value)).quantize(TWOPLACES, rounding=rounding))


def _unit_price_for_amount(amount, quantity):
    """按行金额反算八位单价，并校验 JSON 数值乘回数量后仍还原相同分位金额。"""
    amount = abs(_decimal(amount))
    quantity = abs(_decimal(quantity))
    if not quantity:
        raise UserError(_("AGT invoice line quantity must be non-zero."))
    # 循环小数向上保留尾位，避免截断行金额时因尾位不足少一分；
    # 八位是本系统输出精度，不能据此认定 AGT 对所有数量都接受该精度。
    unit_price = float((amount / quantity).quantize(
        UNIT_PRICE_PRECISION, rounding=ROUND_CEILING,
    ))
    reconstructed = _decimal(unit_price) * quantity
    if any(
        reconstructed.quantize(TWOPLACES, rounding=rounding) != amount
        for rounding in (ROUND_DOWN, ROUND_HALF_UP)
    ):
        raise UserError(_(
            "AGT unit price precision cannot reproduce line amount %(amount)s "
            "for quantity %(quantity)s.", amount=amount, quantity=quantity,
        ))
    return unit_price


def _percentage_tax_contribution(taxable_amount, percentage):
    """按未舍入的报文税基和税率以十进制计算税额，最后向上取整到分。"""
    amount = _decimal(taxable_amount)
    rate = _decimal(percentage)
    return _money(amount * rate / Decimal("100"), ROUND_CEILING)


def _base64url(value):
    """生成不带填充的 Base64URL 文本，满足 JWS compact serialization。"""
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def jws_rs256(payload, private_key):
    """以稳定紧凑 JSON 和 RSA-SHA256 生成 AGT 所需 JWS。"""
    header = _base64url(json.dumps(
        {"typ": "JOSE", "alg": "RS256"}, separators=(",", ":")
    ).encode("utf-8"))
    body = _base64url(json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8"))
    signing_input = "%s.%s" % (header, body)
    signature = private_key.sign(
        signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
    )
    return "%s.%s" % (signing_input, _base64url(signature))


def _utc_now():
    """返回带 UTC 标识的 ISO 8601 时间，供所有 AGT 服务统一使用。"""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _submission_uuid(value=None):
    """复用已冻结 UUID 或生成符合 RFC 4122 的新 UUID。"""
    return value or str(uuid.uuid4())


def _software_info(config):
    """构造软件明细，优先使用固定签名，否则通过软件私钥实时生成。"""
    detail = config._software_info_detail()
    signature = config._configured_software_signature(detail)
    if not signature:
        signature = jws_rs256(detail, config._software_private_key())
    return {
        "softwareInfoDetail": detail,
        "jwsSoftwareSignature": signature,
    }


def _base_payload(config, submission_uuid=None):
    """构造 schema 2.0 服务共享头部，税号始终取配置所属公司。"""
    return {
        "schemaVersion": SCHEMA_VERSION,
        "submissionUUID": _submission_uuid(submission_uuid),
        "taxRegistrationNumber": (config.company_id.vat or "").strip(),
        "submissionTimeStamp": _utc_now(),
        "softwareInfo": _software_info(config),
    }


def _document_type(move):
    """正式号码保留开票时的序列类型；号码无类型时读取日记账绑定的销售系列。"""
    if move.move_type == "out_refund":
        return "NC"
    prefix = (move.name or "").strip().split(" ", 1)[0].upper()
    if prefix in ("FT", "FR"):
        return prefix
    journal = move.journal_id
    return journal._agt_validate_selected_sequence(journal.agt_sequence_id, "invoice", required=True).document_type


def _customer_values(move, config=None, current_customer=False):
    """从发票客户读取身份信息；保留 AGT 提交自身的冻结报文和更正税号规则。"""
    country = move.partner_id.country_id.code or "AO"
    raw = move.partner_id.vat
    if not valid_customer_nif(raw, country):
        raise UserError(_("Invalid tax ID.\nCompany: 10 digits starting with 5, e.g. 5001234567.\nIndividual: 9 digits + 2 letters + 3 digits, e.g. 000123456LA045."))
    tax_id = normalize_customer_nif(raw, country, upload=True)
    if country == "AO" and getattr(move, "rejected_document_no", False):
        tax_id = move._agt_correction_customer_tax_id(tax_id, config)
    name = move.partner_id.name or tax_id
    return country, tax_id, name


def _operation_type(line):
    """优先采用产品配置的业务类型，并按服务或商品提供稳定默认值。"""
    configured = getattr(line.product_id, "agt_operation_type", False)
    return configured or ("SG" if line.product_id.detailed_type == "service" else "TB")


def _tax_values(line, taxable_amount):
    """按实际发送的单价乘数量所得税基生成税数组，并校验税种及免税原因。"""
    result = []
    for tax in line.tax_ids:
        if tax.amount_type != "percent" or tax.amount < 0:
            raise UserError(_("AGT upload supports non-negative percentage taxes only."))
        tax_type = getattr(tax, "saft_tax_type", False) or "IVA"
        tax_type = "IS" if tax_type == "SELO" else tax_type
        tax_code = getattr(tax, "saft_tax_code", False) or "NOR"
        values = {
            "taxType": tax_type,
            "taxCountryRegion": "AO",
            "taxCode": tax_code,
            "taxPercentage": _money(tax.amount),
            "taxContribution": _percentage_tax_contribution(
                taxable_amount, tax.amount,
            ),
        }
        if tax_code == "ISE" or tax_type == "NS":
            reason = getattr(tax, "exemption_reason", False)
            if not reason or not reason.code:
                raise UserError(_("An AGT exemption reason is required on tax %(tax)s.", tax=tax.display_name))
            values["taxExemptionCode"] = reason.code
        result.append(values)
    if not result:
        raise UserError(_("Every AGT invoice line must have a configured tax."))
    return result


def _credit_note_reference(move, line, line_number):
    """生成退货原票号、原因及正整数原票行号，缺少任一必要引用时明确拒绝。"""
    if move.reversed_entry_id and move.reversed_entry_id.company_id != move.company_id:
        raise UserError(_("The original invoice and credit note must belong to the same company."))
    reference = (
        move.reversed_entry_id.name
        if move.reversed_entry_id and move.reversed_entry_id.name
        else move.agt_original_document_no
    )
    reference = (reference or "").strip()
    if not reference:
        raise UserError(_("A credit note must provide an original document number."))
    if len(reference) > 60:
        raise UserError(_("The original document number cannot exceed 60 characters."))
    reference_item_line_no = line.agt_reference_item_line_no
    if (
        not isinstance(reference_item_line_no, int)
        or isinstance(reference_item_line_no, bool)
        or reference_item_line_no <= 0
    ):
        raise UserError(_(
            "AGT credit note line %(line)s requires a positive original invoice line number.",
            line=line_number,
        ))
    upload_reference_map = getattr(move, '_context', {}).get('agt_refund_reference_map')
    if upload_reference_map is not None:
        reference_item_line_no = upload_reference_map.get(reference_item_line_no)
        if not reference_item_line_no:
            raise UserError(_("An allocated discount cannot be referenced as a separate AGT refund line."))
    elif move.reversed_entry_id:
        tasks = move.reversed_entry_id.sudo().agt_submission_ids.filtered(lambda task: task.state == "accepted" and task.payload_line_map).sorted("id", reverse=True)
        if tasks:
            originals = move.reversed_entry_id.invoice_line_ids.filtered(lambda item: item.display_type == "product").sorted(lambda item: (item.sequence, item.id))
            if reference_item_line_no > len(originals):
                raise UserError(_("The original AGT invoice line could not be mapped."))
            reference_item_line_no = tasks[0].payload_line_map.get(str(originals[reference_item_line_no - 1].id))
            if not reference_item_line_no:
                raise UserError(_("An allocated discount cannot be referenced as a separate AGT refund line."))
    reason = (move.reason_cancel or "").strip() or "Customer return"
    return {
        "reference": reference,
        "referenceItemLineNo": reference_item_line_no,
        "reason": reason[:60],
    }


def _line_payload(move, line, line_number, allocated_discount=Decimal("0")):
    """扣除分摊额且不重复扣行折扣；销售只传贷方、退款只传借方，零金额也不补另一字段。"""
    if line.quantity <= 0 or line.price_unit < 0:
        raise UserError(_("AGT invoice lines require positive quantities and non-negative prices."))
    quantity = abs(_decimal(line.quantity))
    if not quantity:
        raise UserError(_("AGT invoice line %(line)s must have a non-zero quantity.", line=line_number))
    currency = move.currency_id
    discounted_unit = _decimal(line.price_unit) * (
        Decimal("1") - _decimal(line.discount) / Decimal("100")
    )
    computed = line.tax_ids.compute_all(
        float(discounted_unit),
        currency=currency,
        quantity=float(quantity),
        product=line.product_id,
        partner=move.partner_id,
        is_refund=move.move_type == "out_refund",
    )
    undiscounted = line.tax_ids.compute_all(
        line.price_unit,
        currency=currency,
        quantity=float(quantity),
        product=line.product_id,
        partner=move.partner_id,
        is_refund=move.move_type == "out_refund",
    )
    net = abs(_decimal(computed["total_excluded"])) - allocated_discount
    if net < 0:
        raise UserError(_("Discount exceeds eligible goods or has no matching tax group."))
    base = abs(_decimal(undiscounted["total_excluded"]))
    is_refund = move.move_type == "out_refund"
    # 保留 Odoo 计算出的未税行金额，再反算单价，避免单价先舍入到分后
    # 被数量放大为 E21 差额；税额须按发送单价乘数量的高精度乘积计算，
    # 不能先把税基截断到分，否则整分边界会少一分并触发 E70。
    line_amount = _money(net, ROUND_DOWN)
    payload_quantity = float(quantity)
    unit_price = _unit_price_for_amount(line_amount, quantity)
    taxable_amount = _decimal(unit_price) * _decimal(payload_quantity)
    values = {
        "lineNumber": line_number,
        "operationType": _operation_type(line),
        "productCode": (line.product_id.default_code or str(line.product_id.id)).strip(),
        "productDescription": (line.product_id.name or line.name or "")[:200],
        "quantity": payload_quantity,
        "unitOfMeasure": (line.product_uom_id.name or "UN")[:20],
        "unitPriceBase": _unit_price_for_amount(_money(base, ROUND_DOWN), quantity),
        "unitPrice": unit_price,
        "debitAmount" if is_refund else "creditAmount": line_amount,
        "taxes": _tax_values(line, taxable_amount),
        "settlementAmount": _money(max(base - net, Decimal("0"))),
    }
    if is_refund:
        values["referenceInfo"] = _credit_note_reference(move, line, line_number)
    return values


def _allocate_discounts(move, lines, discounts):
    """正向销售负价行自动按同税组分摊，退款保留标记校验；只调整报文，不写会计凭证。"""
    if not discounts:
        return {}
    if move.move_type not in ("out_invoice", "out_refund") or move.currency_id.name != "AOA":
        raise UserError(_("Negative discount allocation requires an AOA invoice or credit note."))
    remaining = {line.id: _decimal(line.price_subtotal) for line in lines if line.price_unit >= 0}
    allocated = {key: Decimal("0") for key in remaining}
    for discount in discounts:
        product = discount.product_id.sudo()
        if ((move.move_type != "out_invoice" and not product.agt_discount_allocation)
                or discount.quantity <= 0 or discount.price_subtotal >= 0):
            raise UserError(_("Configure the negative product as an AGT sales discount before uploading."))
        eligible = lines.filtered(lambda line: line.id in remaining and remaining[line.id] > 0
            and set(line.tax_ids.ids) == set(discount.tax_ids.ids)
            and (not product.agt_discount_product_ids or line.product_id in product.agt_discount_product_ids))
        amount = -_decimal(discount.price_subtotal)
        total = sum((remaining[line.id] for line in eligible), Decimal("0"))
        if not eligible or amount > total:
            raise UserError(_("Discount exceeds eligible goods or has no matching tax group."))
        exact = {line.id: amount * remaining[line.id] / total for line in eligible}
        shares = {key: value.quantize(TWOPLACES, rounding=ROUND_DOWN) for key, value in exact.items()}
        cents = int((amount - sum(shares.values())) / TWOPLACES)
        # 最大余数法逐分补齐，避免尾差全压最后一个低金额商品而生成负税基。
        for key in sorted(shares, key=lambda key: (exact[key] - shares[key], -key), reverse=True)[:cents]:
            shares[key] += TWOPLACES
        for key, share in shares.items():
            allocated[key] += share
            remaining[key] -= share
    return allocated


def _apply_refund_policy(original, lines):
    """单张整单退款复用原票分摊，部分退款按原票折扣前金额；单位始终沿用原票。"""
    source = {line['lineNumber']: line for line in original['lines']}
    quantities = defaultdict(lambda: Decimal('0'))
    for line in lines:
        reference = line['referenceInfo']
        base = source.get(reference['referenceItemLineNo'])
        if reference['reference'] != original['documentNo']:
            raise UserError(_("The credit note reference does not match the original AGT invoice."))
        if not base or line['productCode'] != base['productCode']:
            raise UserError(_("The original AGT invoice line could not be mapped."))
        if {tax_key(tax) for tax in line['taxes']} != {tax_key(tax) for tax in base['taxes']}:
            raise UserError(_("The credit note tax group does not match the original AGT invoice."))
        quantities[base['lineNumber']] += _decimal(line['quantity'])
        if quantities[base['lineNumber']] > _decimal(base['quantity']):
            raise UserError(_("AGT refund balance exceeded for original line %(line)s; check earlier refunds and discount reversals.", line=base['lineNumber']))
    full_return = set(quantities) == set(source) and all(
        quantities[number] == _decimal(base['quantity']) for number, base in source.items()
    )
    returned = defaultdict(lambda: Decimal('0'))
    for line in lines:
        number = line['referenceInfo']['referenceItemLineNo']
        base = source[number]
        quantity, original_quantity = _decimal(line['quantity']), _decimal(base['quantity'])
        before = returned[number] / original_quantity
        returned[number] += quantity
        after = returned[number] / original_quantity
        base_net = _decimal(base['creditAmount'])
        discount = _decimal(base.get('settlementAmount'))
        if full_return:
            # 同一原行拆成多个退款行时用累计差分分配尾差，整单总额严格还原原报文。
            net = _decimal(_money(base_net * after)) - _decimal(_money(base_net * before))
            settlement = _decimal(_money(discount * after)) - _decimal(_money(discount * before))
        else:
            net = _decimal(_money((base_net + discount) * quantity / original_quantity))
            settlement = Decimal('0')
        line['unitOfMeasure'] = base['unitOfMeasure']
        line['unitPriceBase'] = base['unitPriceBase']
        line['debitAmount'] = float(net)
        line['unitPrice'] = _unit_price_for_amount(net, quantity)
        line['settlementAmount'] = float(settlement)
        line['taxes'] = deepcopy(base['taxes'])
        for tax in line['taxes']:
            if full_return:
                amount = _decimal(tax['taxContribution'])
                tax['taxContribution'] = float(_decimal(_money(amount * after)) - _decimal(_money(amount * before)))
            else:
                tax['taxContribution'] = _percentage_tax_contribution(
                    _decimal(line['unitPrice']) * quantity, tax.get('taxPercentage', 0),
                )


def build_document(move, config, line_map=None, current_customer=False, refund_original=None):
    """销售保留金额核对；退款有原票时按确认的全额/分摊口径生成总额后签名。"""
    move.ensure_one()
    if move.state != "posted" or move.move_type not in ("out_invoice", "out_refund"):
        raise UserError(_("Only posted customer invoices and credit notes can be uploaded."))
    lines = move.invoice_line_ids.filtered(
        lambda item: item.display_type == "product"
    ).sorted(lambda item: (item.sequence, item.id))
    if not lines:
        raise UserError(_("The AGT invoice must contain at least one product line."))
    discounts = lines.filtered(lambda line: line.price_unit < 0)
    source_refund = move.move_type == 'out_refund' and refund_original is not None
    allocations = {} if source_refund else _allocate_discounts(move, lines, discounts)
    payload_lines = []
    for line in lines:
        if line in discounts:
            if line_map is not None:
                line_map[str(line.id)] = 0
            continue
        number = len(payload_lines) + 1
        payload_lines.append(_line_payload(move, line, number, allocations.get(line.id, Decimal("0"))))
        if line_map is not None:
            line_map[str(line.id)] = number
    if source_refund:
        if not payload_lines:
            raise UserError(_("The AGT invoice must contain at least one product line."))
        _apply_refund_policy(refund_original, payload_lines)
    net_total = sum(_decimal(line.get("debitAmount", 0) or line.get("creditAmount", 0)) for line in payload_lines)
    tax_total = sum(
        _decimal(tax["taxContribution"])
        for line in payload_lines for tax in line.get("taxes", [])
    )
    totals = {
        "taxPayable": _money(tax_total),
        "netTotal": _money(net_total),
        "grossTotal": _money(net_total + tax_total),
    }
    tolerance = Decimal("100") if discounts else _decimal(move.currency_id.rounding or 0.01)
    if discounts and not source_refund:
        for original, sent in ((move.amount_untaxed, totals["netTotal"]),
                               (move.amount_tax, totals["taxPayable"]),
                               (move.amount_total, totals["grossTotal"])):
            if abs(_decimal(original) - _decimal(sent)) > tolerance:
                raise UserError(_("AGT allocation difference exceeds 100 Kz."))
    if not source_refund and abs(_decimal(move.amount_untaxed) - _decimal(totals["netTotal"])) > tolerance:
        raise UserError(_("AGT line net total does not match the posted invoice."))
    tax_component_count = sum(len(line.get("taxes", [])) for line in payload_lines)
    gross_tolerance = tolerance if discounts else tolerance * Decimal(max(1, tax_component_count + 1))
    if not source_refund and abs(_decimal(move.amount_total) - _decimal(totals["grossTotal"])) > gross_tolerance:
        raise UserError(_("AGT line gross total does not match the posted invoice."))
    country, customer_tax_id, company_name = _customer_values(move, config, current_customer=current_customer)
    document_type = _document_type(move)
    # 外币信息属于签名总额，必须在签名前完整构造，签名后不再修改。
    if move.currency_id != move.company_currency_id:
        rate = abs(_decimal(move.amount_total_signed) / _decimal(move.amount_total or 1))
        totals["currency"] = {
            "currencyCode": move.currency_id.name,
            "currencyAmount": totals['grossTotal'] if source_refund else _money(move.amount_total),
            "exchangeRate": float(rate.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)),
        }
    sign_values = {
        "documentNo": move.name,
        "taxRegistrationNumber": config.company_id.vat,
        "documentType": document_type,
        "documentDate": fields.Date.to_string(move.invoice_date or move.date),
        "customerTaxID": customer_tax_id,
        "customerCountry": country,
        "companyName": company_name,
        "documentTotals": totals,
    }
    entry_datetime = move.create_date or fields.Datetime.now()
    document = {
        "documentNo": move.name,
        "documentStatus": "C" if move.rejected_document_no else "N",
        "jwsDocumentSignature": jws_rs256(sign_values, config._document_private_key()),
        "documentDate": sign_values["documentDate"],
        "documentType": document_type,
        "systemEntryDate": fields.Datetime.to_string(entry_datetime).replace(" ", "T") + "Z",
        "customerTaxID": customer_tax_id,
        "customerCountry": country,
        "companyName": company_name,
        "lines": payload_lines,
        "documentTotals": totals,
    }
    if move.rejected_document_no:
        document["rejectedDocumentNo"] = move.rejected_document_no
    if config.default_eac_code:
        document["eacCode"] = config.default_eac_code
    return document


def build_register_payload(move, config, submission_uuid, line_map=None, current_customer=False, refund_original=None):
    """构造注册报文；保留客户重试规则，退款传入已接受原票确定分摊及单位。"""
    values = _base_payload(config, submission_uuid=submission_uuid)
    values.update({"numberOfEntries": 1, "documents": [
        build_document(move, config, line_map, current_customer=current_customer, refund_original=refund_original),
    ]})
    return values


def build_status_payload(config, request_id):
    """按 AGT 状态服务的 1.2 规范构造报文并签名税号与请求号。"""
    values = _base_payload(config)
    values["schemaVersion"] = STATUS_SCHEMA_VERSION
    signed = {"taxRegistrationNumber": config.company_id.vat, "requestID": request_id}
    values.update({"jwsSignature": jws_rs256(signed, config._document_private_key()), "requestID": request_id})
    return values


def build_invoice_query_payload(config, document_no):
    """构造单票查询报文；请求使用 invoiceNo，JWS 按 AGT 要求签署 documentNo。"""
    values = _base_payload(config)
    signed = {"taxRegistrationNumber": config.company_id.vat, "documentNo": document_no}
    values.update({
        "jwsSignature": jws_rs256(signed, config._document_private_key()),
        "invoiceNo": document_no,
    })
    return values


def build_series_request_payload(config, series):
    """签名系列申请报文，并沿用已持久化的同步申请标识。"""
    values = _base_payload(config, series.env.context.get("mdc_series_request_uuid"))
    signed = {
        "taxRegistrationNumber": config.company_id.vat,
        "seriesYear": int(series.year),
        "documentType": series.document_type,
        "establishmentNumber": series.establishment_number,
        "seriesContingencyIndicator": series.contingency_indicator,
    }
    values.update(signed)
    values["jwsSignature"] = jws_rs256(signed, config._document_private_key())
    return values


def build_series_query_payload(config, **filters):
    """构造 schema 2.0 系列查询报文，仅发送调用方给出的筛选条件。"""
    values = _base_payload(config)
    signed = {"taxRegistrationNumber": config.company_id.vat}
    values["jwsSignature"] = jws_rs256(signed, config._document_private_key())
    values.update({key: value for key, value in filters.items() if value not in (None, False, "")})
    return values
