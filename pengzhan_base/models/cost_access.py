import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError


COST_GROUP = 'pengzhan_base.group_product_cost_reader'


class CostExport(models.AbstractModel):
    _inherit = 'base'

    def _export_rows(self, fields, *, _is_toplevel_call=True):
        # 原生导出逐层直接取值，非存储或已缓存字段也须经过字段权限检查。
        protected = {path[0] for path in fields if path and path[0] in self._fields
                     and self._fields[path[0]].groups == COST_GROUP}
        if protected:
            self.check_field_access_rights('read', protected)
        return super()._export_rows(fields, _is_toplevel_call=_is_toplevel_call)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    margin = fields.Monetary(groups=COST_GROUP)
    margin_percent = fields.Float(groups=COST_GROUP)


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    purchase_price = fields.Float(groups=COST_GROUP)
    margin = fields.Float(groups=COST_GROUP)
    margin_percent = fields.Float(groups=COST_GROUP)


class PosOrder(models.Model):
    _inherit = 'pos.order'

    margin = fields.Monetary(groups=COST_GROUP)
    margin_percent = fields.Float(groups=COST_GROUP)


class PosOrderLine(models.Model):
    _inherit = 'pos.order.line'

    total_cost = fields.Float(groups=COST_GROUP)
    margin = fields.Monetary(groups=COST_GROUP)
    margin_percent = fields.Float(groups=COST_GROUP)

    def _compute_total_cost(self, stock_moves):
        # 收银和关账都要回写系统成本。先校验原用户的行权限，仅在私有计算中写入受限字段。
        if not self or self.env.su or self.env.user.has_group(COST_GROUP):
            return super()._compute_total_cost(stock_moves)
        self.check_access_rights('write')
        self.check_access_rule('write')
        self._check_company()
        super(PosOrderLine, self.sudo())._compute_total_cost(stock_moves)


class SaleReport(models.Model):
    _inherit = 'sale.report'

    margin = fields.Float(groups=COST_GROUP)


class PosReport(models.Model):
    _inherit = 'report.pos.order'

    margin = fields.Float(groups=COST_GROUP)


class InvoiceReport(models.Model):
    _inherit = 'account.invoice.report'

    price_margin = fields.Float(groups=COST_GROUP)
    inventory_value = fields.Float(groups=COST_GROUP)


class ProductCostProperty(models.Model):
    _inherit = 'ir.property'

    @api.model
    def search_multi(self, name, model, operator, value):
        # 公司属性的公开查询可直接按成本筛选商品，先检查源字段权限。
        if name == 'standard_price' and model in ('product.product', 'product.template'):
            self.env[model].check_field_access_rights('read', [name])
        return super().search_multi(name, model, operator, value)


class ProductProduct(models.Model):
    _inherit = 'product.product'

    avg_cost = fields.Monetary(groups=COST_GROUP)
    total_value = fields.Monetary(groups=COST_GROUP)
    value_svl = fields.Float(groups=COST_GROUP)

    def action_revaluation(self):
        # 直接调用重估向导入口也需具有成本查看权限。
        self.check_field_access_rights('read', ['value_svl'])
        return super().action_revaluation()


class StockReport(models.Model):
    _inherit = 'stock.report'

    valuation = fields.Float(groups=COST_GROUP)
    stock_value = fields.Float(groups=COST_GROUP)

    @api.model
    def read_group(self, domain, fields, *args, **kwargs):
        # 企业版先移除估值度量再单独查询，必须在移除前拦截含别名的请求。
        if any(re.search(r'\b(stock_value|valuation)\b', spec) for spec in fields):
            self.check_field_access_rights('read', ['valuation', 'stock_value'])
        return super().read_group(domain, fields, *args, **kwargs)


class StockQuant(models.Model):
    _inherit = 'stock.quant'

    value = fields.Monetary(groups=COST_GROUP)

    @api.model
    def fields_get(self, allfields=None, attributes=None):
        # 数量表估值还要满足原生库存管理员限制，两个组不能用逗号做并集。
        result = super().fields_get(allfields, attributes)
        if 'value' in result and not self.env.su and not self.env.user.has_group('stock.group_stock_manager'):
            result.pop('value')
        return result

    @api.model
    def check_field_access_rights(self, operation, field_names):
        # 无库存管理权限时拒绝显式请求，默认读取则剔除估值。
        names = super().check_field_access_rights(operation, field_names)
        if 'value' in names and not self.env.su and not self.env.user.has_group('stock.group_stock_manager'):
            if field_names:
                raise AccessError(_('Inventory valuation requires inventory administrator access.'))
            return [name for name in names if name != 'value']
        return names

    @api.model
    def _read_group(self, domain, groupby=(), aggregates=(), having=(), offset=0, limit=None, order=None):
        # 库存余额的非存储价值由原生代码手工求和，未走通用聚合权限检查。
        if 'value:sum' in aggregates:
            self.check_field_access_rights('read', ['value'])
        return super()._read_group(domain, groupby, aggregates, having, offset, limit, order)


class ValuationLayer(models.Model):
    _inherit = 'stock.valuation.layer'

    unit_cost = fields.Float(groups=COST_GROUP)
    value = fields.Monetary(groups=COST_GROUP)
    remaining_value = fields.Monetary(groups=COST_GROUP)
    price_diff_value = fields.Float(groups=COST_GROUP)
    # 手动调价和重估会把调整前后的成本直接写入描述。
    description = fields.Char(groups=COST_GROUP)


class Revaluation(models.TransientModel):
    _inherit = 'stock.valuation.layer.revaluation'

    current_value_svl = fields.Float(groups=COST_GROUP)
    added_value = fields.Monetary(groups=COST_GROUP)
    new_value = fields.Monetary(groups=COST_GROUP)
    new_value_by_qty = fields.Monetary(groups=COST_GROUP)

    def action_validate_revaluation(self):
        # 防止绕过入口直接提交重估。
        self.check_field_access_rights('write', ['added_value'])
        return super().action_validate_revaluation()


class VendorBill(models.Model):
    _inherit = 'account.move'

    def button_create_landed_costs(self):
        # 仅限制从账单生成成本分摊单，保留账单本身的读取和过账权限。
        self.env['stock.landed.cost.lines'].check_field_access_rights('write', ['price_unit'])
        return super().button_create_landed_costs()


class LandedCost(models.Model):
    _inherit = 'stock.landed.cost'

    amount_total = fields.Monetary(groups=COST_GROUP)

    def get_valuation_lines(self):
        # 原生公开方法直接返回含原成本的字典。
        self.check_field_access_rights('read', ['amount_total'])
        return super().get_valuation_lines()

    def compute_landed_cost(self):
        # 在清理旧分摊行之前校验。
        self.check_field_access_rights('read', ['amount_total'])
        return super().compute_landed_cost()

    def button_validate(self):
        # 分摊过账前检查金额权限，原模型继续负责状态和公司校验。
        self.check_field_access_rights('read', ['amount_total'])
        return super().button_validate()


class LandedCostLine(models.Model):
    _inherit = 'stock.landed.cost.lines'

    price_unit = fields.Monetary(groups=COST_GROUP)


class ValuationAdjustment(models.Model):
    _inherit = 'stock.valuation.adjustment.lines'

    former_cost = fields.Monetary(groups=COST_GROUP)
    additional_landed_cost = fields.Monetary(groups=COST_GROUP)
    final_cost = fields.Monetary(groups=COST_GROUP)
