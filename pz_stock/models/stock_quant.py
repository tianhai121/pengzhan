from odoo import _, api, models
from odoo.exceptions import ValidationError
from odoo.tools import float_compare


class StockQuant(models.Model):
    _inherit = 'stock.quant'

    @api.constrains('inventory_quantity')
    def _check_counted_quantity(self):
        # 盘点实数不能为负，历史负库存仍能通过正向入库逐步恢复。
        if any(quant.inventory_quantity < 0 for quant in self):
            raise ValidationError(_('Counted quantity cannot be negative.'))

    @api.model
    def _update_available_quantity(self, product_id, location_id, quantity=False, reserved_quantity=False,
                                   lot_id=None, package_id=None, owner_id=None, in_date=None):
        # 仅在实物扣减时锁定来源库存，避免原生 SKIP LOCKED 让并发销售另建负数库存行。
        if quantity < 0 and location_id.usage == 'internal' and product_id.type == 'product':
            quants = self._gather(product_id, location_id, lot_id=lot_id, package_id=package_id,
                                  owner_id=owner_id, strict=True)
            on_hand = 0
            if quants:
                quants.flush_recordset(['quantity'])
                self.env.cr.execute(
                    'SELECT quantity FROM stock_quant WHERE id IN %s ORDER BY id FOR NO KEY UPDATE',
                    [tuple(quants.ids)])
                # 本次移动可能正在释放其他预留，只按实际在手量判断。
                on_hand = sum(row[0] for row in self.env.cr.fetchall())
            if float_compare(on_hand, -quantity, precision_rounding=product_id.uom_id.rounding) < 0:
                raise ValidationError(_('Insufficient stock for %(product)s in %(location)s.',
                                        product=product_id.display_name, location=location_id.display_name))
        return super()._update_available_quantity(product_id, location_id, quantity, reserved_quantity,
                                                  lot_id, package_id, owner_id, in_date)
