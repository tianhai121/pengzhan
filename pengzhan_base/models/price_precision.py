from odoo import api, fields, models
from odoo.tools import float_round


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    price_unit = fields.Float(digits=(16, 0))


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    def _integer_sale_lines(self):
        # 仅处理客户发票商品行，避开冲销、成本分录和按金额开具的预收款。
        return self.filtered(lambda line: line.move_id.move_type == 'out_invoice'
                             and line.display_type == 'product' and not line.is_downpayment)

    @api.onchange('price_unit')
    def _round_sale_unit_price(self):
        # 在计算折扣与税额前统一售价，不对折后金额取整。
        for line in self._integer_sale_lines():
            line.price_unit = float_round(line.price_unit, precision_digits=0)

    def _compute_price_unit(self):
        # 保留标准税价、单位转换和供应商带价逻辑。
        super()._compute_price_unit()
        self.filtered('product_id')._round_sale_unit_price()

    @api.model_create_multi
    def create(self, vals_list):
        # 导入和后台生成的发票可以直接给出单价，不经过表单 onchange。
        moves = self.env['account.move'].browse({v['move_id'] for v in vals_list})
        sales = set(moves.filtered(lambda m: m.move_type == 'out_invoice').ids)
        vals_list = [
            dict(v, price_unit=float_round(float(v['price_unit'] or 0), precision_digits=0))
            if v['move_id'] in sales and 'price_unit' in v and not v.get('is_downpayment')
            and v.get('display_type', 'product') == 'product' else v
            for v in vals_list
        ]
        return super().create(vals_list)

    def write(self, vals):
        # 仅显式改单价时处理，批量更新中保留供应商账单的四位小数。
        if 'price_unit' not in vals or not float(vals['price_unit'] or 0) % 1:
            return super().write(vals)
        sales = self._integer_sale_lines()
        if sales:
            price = float_round(float(vals['price_unit']), precision_digits=0)
            super(AccountMoveLine, sales).write(dict(vals, price_unit=price))
        others = self - sales
        return super(AccountMoveLine, others).write(vals) if others else True
