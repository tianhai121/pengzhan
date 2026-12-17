import re

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class _ReceiptFallback:
    """仅替换本次导出的空或非标准小票号，其他属性仍由原订单读取。"""

    def __init__(self, order):
        # 为原生导出的正则提供占位值，不写入订单或 ORM 缓存。
        self._order = order
        self.pos_reference = '00000-000-0000'

    def __getattr__(self, name):
        # 保留原订单的明细、付款、员工和扩展字段。
        return getattr(self._order, name)


class PosOrder(models.Model):
    _inherit = 'pos.order'

    def _export_for_ui(self, order):
        # 历史后台单可能没有小票号，前端使用独立标识避免与真实小票冲突。
        if re.search(r'[0-9-]{14}', order.pos_reference or ''):
            return super()._export_for_ui(order)
        result = super()._export_for_ui(_ReceiptFallback(order))
        result.update(uid=f'legacy-{order.id}', name=order.pos_reference or order.name)
        return result

    def _get_pos_anglo_saxon_price_unit(self, product, partner_id, quantity):
        # 原生销售算法会排除关联了原移动的入库层，退款需显式按退货层结转成本。
        if len(self) == 1 and self.amount_total < 0 and self.partner_id.id == partner_id:
            moves = self.picking_ids.move_ids.filtered(
                lambda m: m.product_id == product and m.origin_returned_move_id and m.state == 'done')
            if moves and product.cost_method in ('average', 'fifo'):
                return product.with_company(self.company_id)._compute_average_price(
                    0, abs(quantity), moves, is_returned=True)
        return super()._get_pos_anglo_saxon_price_unit(product, partner_id, quantity)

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


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    @api.model
    def _create_picking_from_pos_order_lines(self, location_dest_id, lines, picking_type, partner=False):
        # 原生 POS 会吞掉出库校验异常，实际库存扣减失败时必须一并回滚收款。
        pickings = super()._create_picking_from_pos_order_lines(location_dest_id, lines, picking_type, partner)
        for picking in pickings:
            if (picking.location_id.usage == 'internal' and picking.state != 'done'
                    and any(move.product_id.type == 'product' for move in picking.move_ids)):
                raise UserError(_('Delivery failed. Check stock and lot numbers before payment.'))
        return pickings

    def _prepare_stock_move_vals(self, first_line, order_lines):
        # POS 按产品合并移动。仅在整组退款唯一对应同公司原出库时关联，避免猜测批次成本。
        vals = super()._prepare_stock_move_vals(first_line, order_lines)
        if all(line.qty < 0 and line.refunded_orderline_id for line in order_lines):
            orders = order_lines.refunded_orderline_id.order_id
            if len(orders) == 1 and orders.company_id == self.company_id:
                origins = orders.picking_ids.move_ids.filtered(
                    lambda m: m.state == 'done' and m.product_id == first_line.product_id
                    and m.location_dest_id.usage == 'customer' and m.location_id.usage == 'internal')
                if len(origins) == 1:
                    vals['origin_returned_move_id'] = origins.id
        return vals


class PosOrderLine(models.Model):
    _inherit = 'pos.order.line'

    def _pz_compute_total_cost(self, stock_moves):
        # 原用户通过成本回写检查后，按原单退货层计算毛利，未处理行沿用原生算法。
        for line in self.filtered(lambda l: l.qty < 0 and l.refunded_orderline_id
                                  and not l.is_total_cost_computed and l._is_product_storable_fifo_avco()):
            moves = stock_moves.filtered(lambda m: m.product_id == line.product_id and m.state == 'done'
                                         and m.origin_returned_move_id.picking_id in
                                         line.refunded_orderline_id.order_id.picking_ids)
            if moves:
                product = line.product_id.with_company(line.company_id)
                cost = product._compute_average_price(0, -line.qty, moves, is_returned=True)
                line.total_cost = product.cost_currency_id._convert(
                    cost * line.qty, line.currency_id, line.company_id, line.order_id.date_order, round=False)
                line.is_total_cost_computed = True
        return super()._pz_compute_total_cost(stock_moves)

    # 按订单业务时间分组，商品改码后历史明细沿用当前变体的内部参考号。
    pz_order_date = fields.Datetime(string='Order Date', related='order_id.date_order', store=True, index=True)
    pz_sku = fields.Char(string='SKU', related='product_id.default_code', store=True, index='trigram')
    pz_customer_id = fields.Many2one(string='Customer', related='order_id.partner_id', compute_sudo=False)
    pz_order_state = fields.Selection(string='Status', related='order_id.state', compute_sudo=False)
    # 单价与百分比不能跨行求和，单独用于此列表，不改变原字段的统计行为。
    pz_unit_price = fields.Float(string='Line Unit Price', related='price_unit', group_operator=False, compute_sudo=False)
    pz_discount = fields.Float(string='Line Discount (%)', related='discount', group_operator=False, compute_sudo=False)
