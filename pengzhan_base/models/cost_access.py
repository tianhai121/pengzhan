import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError


COST_GROUP = 'pengzhan_base.group_product_cost_reader'
# 仅限服务端调用链使用，客户端传入同名上下文无法通过对象身份校验。
_MOVE_PRICE_READ = object()
_MOVE_PRICE_WRITE = object()
_MOVE_PRICE_MERGE = object()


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

    purchase_price = fields.Float(digits=(16, 2), groups=COST_GROUP)
    margin = fields.Float(digits=(16, 2), groups=COST_GROUP)
    margin_percent = fields.Float(groups=COST_GROUP)


class PosOrder(models.Model):
    _inherit = 'pos.order'

    margin = fields.Monetary(groups=COST_GROUP)
    margin_percent = fields.Float(groups=COST_GROUP)


class PosOrderLine(models.Model):
    _inherit = 'pos.order.line'

    total_cost = fields.Float(digits=(16, 2), groups=COST_GROUP)
    margin = fields.Monetary(groups=COST_GROUP)
    margin_percent = fields.Float(groups=COST_GROUP)

    def _compute_total_cost(self, stock_moves):
        # 销售与退款共用同一权限入口，原用户通过行写入和公司检查后才能回写系统成本。
        lines = self
        if self and not self.env.su and not self.env.user.has_group(COST_GROUP):
            self.check_access_rights('write')
            self.check_access_rule('write')
            self._check_company()
            lines = self.sudo()
        lines._pz_compute_total_cost(stock_moves)

    def _pz_compute_total_cost(self, stock_moves):
        # 仅在校验后的私有调用链内扩展计价，未处理的行沿用原生算法。
        return super()._compute_total_cost(stock_moves)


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


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    def write(self, vals):
        # 采购改价时原生逻辑按税率、单位和汇率同步未完成的移动单价。
        if 'price_unit' in vals:
            self = self.with_context(pz_move_price=_MOVE_PRICE_WRITE)
        return super().write(vals)


class StockMove(models.Model):
    _inherit = 'stock.move'

    price_unit = fields.Float(groups=COST_GROUP)

    def _prepare_move_split_vals(self, qty):
        # 部分收货时，欠单继承原移动单价。
        return super(StockMove, self.with_context(pz_move_price=_MOVE_PRICE_READ))._prepare_move_split_vals(qty)

    def _prepare_extra_move_vals(self, qty):
        # 超收生成的额外移动也要沿用原单价。
        return super(StockMove, self.with_context(pz_move_price=_MOVE_PRICE_READ))._prepare_extra_move_vals(qty)

    def _get_price_unit(self):
        # 入库及退货按原生逻辑取价，保留用户、公司和记录规则。
        return super(StockMove, self.with_context(pz_move_price=_MOVE_PRICE_READ))._get_price_unit()

    def _merge_moves(self, merge_into=False):
        # 原生合并按单价匹配并重算正负移动，返回时恢复调用方环境。
        moves = self.with_context(pz_move_price=_MOVE_PRICE_MERGE)
        if merge_into:
            merge_into = merge_into.with_env(moves.env)
        return super(StockMove, moves)._merge_moves(merge_into).with_env(self.env)

    @api.model
    def check_field_access_rights(self, operation, field_names):
        # 公开读取、聚合、导出和直接改价仍走字段权限，不放宽任何其他字段。
        token = self.env.context.get('pz_move_price')
        if field_names and 'price_unit' in field_names and (
            (operation in ('read', 'write') and token is _MOVE_PRICE_MERGE)
            or (operation == 'read' and token is _MOVE_PRICE_READ)
            or (operation == 'write' and token is _MOVE_PRICE_WRITE)
        ):
            others = [name for name in field_names if name != 'price_unit']
            if others:
                super().check_field_access_rights(operation, others)
            return field_names
        return super().check_field_access_rights(operation, field_names)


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

    unit_cost = fields.Float(digits=(16, 2), groups=COST_GROUP)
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
