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
    """累计数量不得超退；部分退款允许分摊前全额，逐行限额保留必要分位舍入。"""
    source = {line['lineNumber']: line for line in original['lines']}
    used = defaultdict(lambda: Decimal('0'))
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
            # B 口径逐张判断部分退款，不在最后一次扣回折扣；金额按原票分摊前额度限制。
            full_net = Decimal(str(base['creditAmount'])) + Decimal(str(base.get('settlementAmount', 0)))
            net_limit = (full_net * quantity / base_quantity).quantize(Decimal('0.01'), rounding=ROUND_CEILING)
            unit_limit = (net_limit / quantity).quantize(Decimal('0.00000001'), rounding=ROUND_CEILING) if quantity > 0 else Decimal('0')
            tax_limits = defaultdict(lambda: Decimal('0'))
            for tax in base['taxes']:
                proportional = (Decimal(str(tax['taxContribution'])) * quantity / base_quantity).quantize(Decimal('0.01'), rounding=ROUND_CEILING)
                full_tax = (unit_limit * quantity * Decimal(str(tax.get('taxPercentage') or 0)) / 100).quantize(Decimal('0.01'), rounding=ROUND_CEILING)
                tax_limits[tax_key(tax)] += max(proportional, full_tax)
            current_taxes = defaultdict(lambda: Decimal('0'))
            for tax in line['taxes']:
                current_taxes[tax_key(tax)] += Decimal(str(tax['taxContribution']))
            if (quantity <= 0 or used[number] > base_quantity
                    or not 0 <= Decimal(str(line['debitAmount'])) <= net_limit
                    or any(not 0 <= amount <= tax_limits[key] for key, amount in current_taxes.items())):
                raise UserError(_("AGT refund balance exceeded for original line %(line)s; check earlier refunds and discount reversals.", line=number))
