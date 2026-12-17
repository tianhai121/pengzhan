from odoo import _, api, Command, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    pz_net_return_qty = fields.Float(string='Net Returned Quantity', compute='_compute_pz_net_return_qty',
                                    digits='Product Unit of Measure', store=True)

    @api.depends('product_qty', 'product_uom', 'product_id', 'move_ids.state', 'move_ids.quantity',
                 'move_ids.product_uom', 'move_ids.product_id', 'move_ids.origin_returned_move_id',
                 'move_ids.location_id.usage', 'move_ids.location_dest_id.usage', 'move_ids.scrapped')
    def _compute_pz_net_return_qty(self):
        # 所有完成的供应商退货均计入，不依赖更新数量勾选项；补发只恢复一次。
        for line in self:
            returned = received = replacement = 0.0
            for move in line.move_ids:
                if move.state != 'done' or move.scrapped or move.product_id != line.product_id:
                    continue
                qty = move.product_uom._compute_quantity(move.quantity, line.product_uom, round=False)
                if move._is_purchase_return():
                    returned += qty
                elif move.location_id.usage == 'supplier':
                    received += qty
                    if move.origin_returned_move_id and move.origin_returned_move_id._is_purchase_return():
                        replacement += qty
            # 独立补发收货超出原订购量的部分也能恢复额度，不能将正常分批收货当成补发。
            restored = max(replacement, received - line.product_qty)
            line.pz_net_return_qty = max(0.0, min(line.product_qty, returned - restored))

    @api.depends('pz_net_return_qty', 'product_id.purchase_method')
    def _compute_qty_invoiced(self):
        # 保留原生退款、草稿与单位换算，负数留给退款入口，按收货量开单不重复扣减。
        super()._compute_qty_invoiced()
        for line in self:
            if (line.state in ('purchase', 'done') and line.product_id.purchase_method == 'purchase'
                    and line.pz_net_return_qty):
                line.qty_to_invoice -= line.pz_net_return_qty


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    pz_refund_required = fields.Boolean(string='Vendor Credit Required', compute='_compute_pz_refund_required')

    @api.depends('state', 'order_line.qty_to_invoice', 'order_line.pz_net_return_qty')
    def _compute_pz_refund_required(self):
        # 仅退货导致超开时切换入口，混合订单先处理超开行，避免与正常商品对冲。
        precision = self.env['decimal.precision'].precision_get('Product Unit of Measure')
        for order in self:
            order.pz_refund_required = order.state in ('purchase', 'done') and any(
                line.pz_net_return_qty and float_compare(line.qty_to_invoice, 0, precision_digits=precision) < 0
                for line in order.order_line)

    def _pz_billable_total(self):
        # 只重算退货行，复用税引擎处理折扣、固定税和含税价。
        self.ensure_one()
        total = self.amount_total
        for line in self.order_line.filtered('pz_net_return_qty'):
            total -= line.price_total
            qty = line.product_qty - line.pz_net_return_qty
            if qty > 0:
                base = dict(line._convert_to_tax_base_line_dict(), quantity=qty)
                amounts = self.env['account.tax']._compute_taxes([base])['totals'][self.currency_id]
                total += amounts['amount_untaxed'] + amounts['amount_tax']
        return self.currency_id.round(total)

    def action_create_invoice(self):
        # 列表批量开单和直接调用也不能绕过退货限制。
        if self.filtered('pz_refund_required'):
            raise UserError(_('Return quantity exceeded. Create a vendor credit note first.'))
        return super().action_create_invoice()

    def action_pz_create_refund(self):
        # 只生成超开商品的退款草稿，正数待开行与原有预付抵扣不参与。
        self.ensure_one()
        self._pz_lock_billing()
        order = self.with_company(self.company_id)
        if not order.pz_refund_required:
            raise UserError(_('No returned items require a credit note.'))
        vals = order._prepare_invoice()
        vals['move_type'] = 'in_refund'
        for line in order.order_line:
            if line.pz_net_return_qty and line.qty_to_invoice < 0:
                item = line._prepare_account_move_line()
                item['quantity'] = -line.qty_to_invoice
                vals['invoice_line_ids'].append(Command.create(item))
        refund = order.env['account.move'].with_context(default_move_type='in_refund').create(vals)
        return order.action_view_invoice(refund)
