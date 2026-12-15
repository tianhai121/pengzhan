from collections import defaultdict
from decimal import Decimal, ROUND_CEILING

from odoo import _
from odoo.exceptions import UserError


def tax_key(tax):
    """按税种、税率和免税依据匹配原票税项，不把不同税组互相抵扣。"""
    return tuple(str(tax.get(key, '')) for key in (
        'taxType', 'taxCountryRegion', 'taxCode', 'taxExemptionCode')) + (
            Decimal(str(tax.get('taxPercentage') or 0)),)


def check_refund_balance(original, current, previous):
    """按原票折后金额和税组累计占用额度，分位舍入仅可用于单次比例上限。"""
    source = {line['lineNumber']: line for line in original['lines']}
    used = defaultdict(lambda: Decimal('0'))
    amounts_used = defaultdict(Decimal)
    for document in [*previous, current]:
        for line in document['lines']:
            reference = line.get('referenceInfo', {})
            if reference.get('reference') != original['documentNo']:
                raise UserError(_("The credit note reference does not match the original AGT invoice."))
            number = reference.get('referenceItemLineNo')
            base = source.get(number)
            if not base or line.get('productCode') != base.get('productCode'):
                raise UserError(_("The original AGT invoice line could not be mapped."))
            original_taxes = defaultdict(lambda: Decimal('0'))
            for tax in base['taxes']:
                original_taxes[tax_key(tax)] += Decimal(str(tax['taxContribution']))
            if {tax_key(tax) for tax in line['taxes']} != set(original_taxes):
                raise UserError(_("The credit note tax group does not match the original AGT invoice."))
            quantity = Decimal(str(line['quantity']))
            base_quantity = Decimal(str(base['quantity']))
            used[number] += quantity
            if quantity <= 0 or used[number] > base_quantity:
                raise UserError(_("AGT refund balance exceeded for original line %(line)s; check earlier refunds and discount reversals.", line=number))
            # 税组内先合并，再逐项控制当次比例上限与累计上限。
            limits = dict(original_taxes, net=Decimal(str(base['creditAmount'])))
            amounts = defaultdict(Decimal, net=Decimal(str(line['debitAmount'])))
            for tax in line['taxes']:
                amounts[tax_key(tax)] += Decimal(str(tax['taxContribution']))
            for key, value in amounts.items():
                amounts_used[number, key] += value
                limit = limits[key]
                proportional = (limit * quantity / base_quantity).quantize(Decimal('0.01'), rounding=ROUND_CEILING)
                if value < 0 or value > proportional or amounts_used[number, key] > limit:
                    raise UserError(_("AGT refund balance exceeded for original line %(line)s; check earlier refunds and discount reversals.", line=number))
