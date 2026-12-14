from odoo import api, models, _
from odoo.exceptions import UserError


class PosOrder(models.Model):
    _inherit = 'pos.order'

    @api.model
    def _process_order(self, order, draft, existing_order):
        # 收银完成时必须有可访问的有效客户并开票；草稿暂存及历史单据不批量改写。
        if not draft:
            data = dict(order['data'])
            partner = self.env['res.partner'].search([('id', '=', data.get('partner_id') or 0)], limit=1)
            if not partner:
                raise UserError(_('Select a customer before completing the POS payment.'))
            partner._check_customer_tax_id()
            data['to_invoice'] = True
            order = dict(order, data=data)
        return super()._process_order(order, draft, existing_order)

    @api.constrains('partner_id')
    def _check_partner_tax_id(self):
        # POS 离线订单回传时重新检查客户税号，防止沿用旧缓存中的空值客户。
        self.partner_id._check_customer_tax_id()

    def get_receipt_document_ids(self):
        # 付款完成页只查询当前用户可读的已有单据，不开票、不确认库存，也不提升权限。
        self.ensure_one()
        self.check_access_rights('read')
        self.check_access_rule('read')
        if self.state not in ('paid', 'done', 'invoiced'):
            raise UserError(_('The POS order must be paid before printing these documents.'))
        pickings = self.picking_ids
        pickings.check_access_rights('read')
        pickings.check_access_rule('read')
        return {
            'delivery_ids': pickings.filtered(lambda p: p.state == 'done' and p.picking_type_code == 'outgoing').ids,
            'invoice_id': self.account_move.id or False,
        }
