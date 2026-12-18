from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import float_compare, float_round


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

    def _pz_purchase_bill_lines(self):
        # 只约束有采购来源的供应商账单商品行，预付款、抵扣和退款沿用原逻辑。
        return self.filtered(lambda line: line.move_id.move_type == 'in_invoice'
                             and line.display_type == 'product' and line.purchase_line_id)

    def _pz_purchase_unit_price(self):
        # 按原生采购开单的汇率日期换算，再按账单行单位折算，最后统一比较单价精度。
        self.ensure_one()
        source = self.purchase_line_id
        price = source.currency_id._convert(
            source.price_unit, self.move_id.currency_id or source.currency_id,
            source.company_id, self.move_id.date or fields.Date.today(), round=False)
        return source.product_uom._compute_price(price, self.product_uom_id)

    @api.constrains('price_unit', 'purchase_line_id', 'product_uom_id', 'move_id', 'display_type')
    def _pz_check_purchase_price(self):
        # 直接导入或修改明细也必须与采购行一致，不能只依赖前端只读。
        precision = self.env['decimal.precision'].precision_get('Product Price')
        for line in self._pz_purchase_bill_lines():
            if float_compare(line.price_unit, line._pz_purchase_unit_price(), precision_digits=precision):
                raise ValidationError(_(
                    'The unit price must match purchase order %s. Correct the order first, then recreate the bill.',
                    line.purchase_line_id.order_id.name))

    def _compute_price_unit(self):
        # 未显式传价或换单位时按采购行带价，其他单据继续使用原生取价。
        linked = self._pz_purchase_bill_lines()
        for line in linked:
            line.price_unit = line._pz_purchase_unit_price()
        super(AccountMoveLine, self - linked)._compute_price_unit()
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
