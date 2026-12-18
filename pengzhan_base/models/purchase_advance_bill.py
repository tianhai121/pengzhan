from odoo import _, api, Command, fields, models
from odoo.exceptions import UserError


class AccountMove(models.Model):
    _inherit = 'account.move'

    pz_advance_order_id = fields.Many2one('purchase.order', string='Advance Purchase Order',
                                        copy=False, index='btree_not_null', check_company=True,
                                        ondelete='restrict', readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        # 覆盖采购表头、批量及财务补录入口，只处理关联了预付款的供应商账单。
        bills = super().create(vals_list)
        bills._pz_sync_advance()
        return bills

    def write(self, vals):
        # 常规草稿调整数量或金额后重新计算本次抵扣，不改已过账分录。
        if 'pz_advance_order_id' in vals and any(
                m.pz_advance_order_id.id != vals['pz_advance_order_id'] for m in self):
            raise UserError(_('The advance purchase order cannot be changed.'))
        result = super().write(vals)
        if {'invoice_line_ids', 'line_ids', 'partner_id', 'currency_id', 'state'} & vals.keys():
            self._pz_sync_advance()
        return result

    def _pz_sync_advance(self, posting=False):
        # 保存及过账时复核退货额度；过账前只校验抵扣，不静默改变金额。
        for bill in self.filtered(lambda m: m.move_type == 'in_invoice' and m.state == 'draft'):
            order = bill.pz_advance_order_id
            orders = bill.invoice_line_ids.purchase_line_id.order_id
            if orders.filtered('pz_refund_required'):
                raise UserError(_('Return quantity exceeded. Create a vendor credit note first.'))
            lines = bill.invoice_line_ids.filtered(lambda l: l.display_type == 'product')
            product = self.env.ref('pengzhan_base.product_purchase_advance', raise_if_not_found=False)
            special = lines.filtered(lambda l: product and l.product_id.product_tmpl_id == product)
            if not order and not orders.pz_advance_ids.filtered(lambda m: m.state != 'cancel'):
                if special:
                    raise UserError(_('Keep the original tax-free advance line and account.'))
                continue
            if (order and orders) or len(orders) > 1:
                raise UserError(_('Bill each purchase order with advances separately.'))
            po = order or orders
            po._pz_lock_billing()
            if (bill.company_id != po.company_id or bill.currency_id != po.currency_id or
                    bill.partner_id.commercial_partner_id != po.partner_id.commercial_partner_id):
                raise UserError(_('The company, vendor and currency must match the purchase order.'))
            if len(special) > 1 or (special and (
                    special.account_id != po._pz_advance_account() or special.tax_ids or
                    special.quantity != 1 or special.discount or special.purchase_line_id)):
                raise UserError(_('Keep the original tax-free advance line and account.'))
            if order:
                if not special or lines != special or not 0 < special.price_total <= po._pz_remaining(bill):
                    raise UserError(_('Enter a positive advance within the remaining order amount.'))
                continue
            available = po._pz_available(bill)
            gross = sum(lines.filtered('purchase_line_id').mapped('price_total'))
            amount = -min(available, max(0, po.currency_id.round(gross)))
            if po.currency_id.is_zero(amount - sum(special.mapped('price_total'))):
                continue
            if posting:
                raise UserError(_('Save the draft again to refresh the advance deduction.'))
            command = (Command.update(special.id, {'price_unit': amount}) if special else
                       Command.create(po._pz_advance_values(amount)))
            super(AccountMove, bill).write({'invoice_line_ids': [command]})

    @api.constrains('invoice_line_ids', 'line_ids', 'currency_id', 'date', 'move_type')
    def _pz_check_bill_prices(self):
        # 保存表头或明细时复核草稿，尤其是换币种或订单在开单后改价的情况。
        self.filtered(lambda m: m.move_type == 'in_invoice' and m.state == 'draft'
                      ).invoice_line_ids._pz_check_purchase_price()

    def _post(self, soft=True):
        # 在库存差价调整前再次核对采购价格及预付款，防止旧草稿按过期价格过账。
        self._pz_check_bill_prices()
        self._pz_sync_advance(posting=True)
        return super()._post(soft=soft)

    def button_draft(self):
        # 已用于常规账单的预付款不能单独撤销，否则会留下无来源的抵扣。
        for order in self.pz_advance_order_id:
            order._pz_lock_billing()
            regular = (order.invoice_ids - order.pz_advance_ids).filtered(lambda m: m.state != 'cancel')
            if order._pz_advance_product() in regular.invoice_line_ids.product_id:
                raise UserError(_('Cancel the bill using this advance first.'))
        return super().button_draft()

    def _pz_check_payment_print(self):
        # 按钮和直接访问报表共用原有账单读取权限及未结清条件。
        self.check_access_rights('read')
        self.check_access_rule('read')
        if any(m.move_type != 'in_invoice' or m.state != 'posted' or
               m.currency_id.compare_amounts(m.amount_residual, 0) <= 0 for m in self):
            raise UserError(_('Only posted vendor bills with a balance due can be printed.'))

    def action_pz_print_payment(self):
        # 只输出付款依据，不创建付款记录。
        self._pz_check_payment_print()
        return self.env.ref('pengzhan_base.action_vendor_payment_sheet').report_action(self, config=False)


class VendorPaymentReport(models.AbstractModel):
    _name = 'report.pengzhan_base.vendor_payment_sheet'
    _description = 'Vendor Payment Sheet'

    @api.model
    def _get_report_values(self, docids, data=None):
        # 通过报表网址访问时同样执行权限和状态检查。
        bills = self.env['account.move'].browse(docids)
        bills._pz_check_payment_print()
        zh = self.with_context(lang='zh_CN')._pz_labels()
        pt = self.with_context(lang='pt_AO')._pz_labels()
        return {'doc_ids': bills.ids, 'doc_model': 'account.move', 'docs': bills,
                'labels': {key: zh[key] + ' / ' + pt[key] for key in zh}}

    def _pz_labels(self):
        # 中葡双语付款单末尾仅保留付款日期和接收人。
        return {
            'title': _('Vendor Payment Sheet'),
            'vendor': _('Vendor'),
            'order': _('Purchase Order'),
            'bill': _('Bill Number'),
            'date': _('Bill Date'),
            'item': _('Item / Description'),
            'qty': _('Quantity'),
            'price': _('Unit Price'),
            'tax': _('Tax'),
            'total': _('Total'),
            'paid': _('Settled'),
            'balance': _('Balance Due'),
            'paydate': _('Payment Date'),
            'received': _('Received by'),
            'advance': _('Advance Bill'),
            'regular': _('Vendor Bill'),
        }
