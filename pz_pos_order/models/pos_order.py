from odoo import api, fields, models, _
from odoo.exceptions import UserError


class PosOrder(models.Model):
    _inherit = 'pos.order'

    @api.model
    def _process_order(self, order, draft, existing_order):
        # 收银完成时校验客户并开票，仅在本次非草稿同步中缩短发票 PDF 等待。
        if not draft:
            data = dict(order['data'])
            partner = self.env['res.partner'].search([('id', '=', data.get('partner_id') or 0)], limit=1)
            if not partner:
                raise UserError(_('Select a customer before completing the POS payment.'))
            partner._check_customer_tax_id()
            data['to_invoice'] = True
            order = dict(order, data=data)
        processor = self.with_context(pz_pos_payment=not draft)
        return super(PosOrder, processor)._process_order(order, draft, existing_order)

    @api.constrains('partner_id')
    def _check_partner_tax_id(self):
        # POS 离线订单回传时重新检查客户税号，防止沿用旧缓存中的空值客户。
        self.partner_id._check_customer_tax_id()

    def get_receipt_document_ids(self):
        # 付款完成页只返回可读的已完成销售及退款单据，不开票、不确认库存，也不提升权限。
        self.ensure_one()
        self.check_access_rights('read')
        self.check_access_rule('read')
        if self.state not in ('paid', 'done', 'invoiced'):
            raise UserError(_('The POS order must be paid before printing these documents.'))
        pickings = self.picking_ids
        pickings.check_access_rights('read')
        pickings.check_access_rule('read')
        return {
            'delivery_ids': pickings.filtered(lambda p: p._is_completed_delivery_note()).ids,
            'invoice_id': self.account_move.id or False,
        }


class PosOrderLine(models.Model):
    _inherit = 'pos.order.line'

    # 按订单业务时间分组，商品改码后历史明细沿用当前变体的内部参考号。
    pz_order_date = fields.Datetime(string='Order Date', related='order_id.date_order', store=True, index=True)
    pz_sku = fields.Char(string='SKU', related='product_id.default_code', store=True, index='trigram')
    pz_customer_id = fields.Many2one(string='Customer', related='order_id.partner_id', compute_sudo=False)
    pz_order_state = fields.Selection(string='Status', related='order_id.state', compute_sudo=False)
    # 单价与百分比不能跨行求和，单独用于此列表，不改变原字段的统计行为。
    pz_unit_price = fields.Float(string='Line Unit Price', related='price_unit', group_operator=False, compute_sudo=False)
    pz_discount = fields.Float(string='Line Discount (%)', related='discount', group_operator=False, compute_sudo=False)
