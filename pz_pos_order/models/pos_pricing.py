import math

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import float_round


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    # 存储层保留输入精度，避免赋值时在校验之前把 100.001 自动舍入为 100。
    pos_max_discount = fields.Float(
        string='Maximum Line Discount (%)', digits=0, default=0.0,
        help='Enter a percentage from 0 to 100. Zero disables discounts on quotations and POS lines.')

    @api.model
    def _check_discount_input(self, vals, creating=False):
        # 导入、变体委托写入和上下文默认值都不能绕过管理员限制。普通用户新建可沿用零值。
        key = 'pos_max_discount'
        if not creating and key not in vals:
            return
        value = float(vals.get(key, self.env.context.get('default_pos_max_discount')) or 0)
        if creating and value == 0:
            return
        if not (self.env.su or self.env.user.has_group('sales_team.group_sale_manager')
                or self.env.user.has_group('point_of_sale.group_pos_manager')):
            raise AccessError(_('Only sales or POS managers can change the maximum line discount.'))
        if not 0 <= value <= 100 or round(value, 2) != value:
            raise ValidationError(_('Enter a discount from 0 to 100 with at most two decimal places.'))

    @api.model_create_multi
    def create(self, vals_list):
        # 在浮点字段自动舍入前检查原始百分比。
        for vals in vals_list:
            self._check_discount_input(vals, creating=True)
        return super().create(vals_list)

    def write(self, vals):
        # 保留产品本身的写权限、公司规则及字段跟踪。
        self._check_discount_input(vals)
        return super().write(vals)


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    @api.constrains('order_id', 'product_id', 'discount', 'price_unit', 'product_uom_qty', 'display_type')
    def _check_quotation_discount(self):
        # 明细直接写入、导入和变更商品均复用 POS 的产品上限，历史成交单不按新上限重算。
        for line in self:
            if line.display_type or line.order_id.state not in ('draft', 'sent'):
                continue
            if line.price_unit < 0 or line.product_uom_qty < 0:
                raise ValidationError(_('Quotation prices and quantities cannot be negative.'))
            limit = line.product_id.pos_max_discount
            if not 0 <= line.discount <= limit:
                raise ValidationError(_('%(product)s: maximum line discount is %(limit)s%%.',
                                        product=line.product_id.display_name, limit=limit))


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    @api.constrains('state')
    def _check_quotation_state_discount(self):
        # 取消后恢复草稿或发送报价时重新校验，避免通过状态切换绕过上限。
        self.filtered(lambda order: order.state in ('draft', 'sent')).order_line._check_quotation_discount()


class PosConfig(models.Model):
    _inherit = 'pos.config'

    @api.constrains('module_pos_discount')
    def _check_global_discount_disabled(self):
        # 禁止通过后台设置或直接写入重新启用整单折扣。
        if any(self.mapped('module_pos_discount')):
            raise ValidationError(_('Only line discounts are allowed.'))


class PosOrder(models.Model):
    _inherit = 'pos.order'

    @api.onchange('partner_id')
    def _onchange_partner_id(self):
        # 后台收银单选择客户也保持门店定价，不影响销售报价单。
        super()._onchange_partner_id()
        self.pricelist_id = self.session_id.config_id.pricelist_id if self.session_id.config_id.use_pricelist else False

    def _check_pos_pricing(self):
        # 同步时以服务端门店、商品、税和数量复算，不信任客户端传来的价目表和折扣额度。
        digits = self.env['product.template']._fields['list_price'].get_digits(self.env)[1]
        for order in self:
            config = order.session_id.config_id
            pricelist = config.pricelist_id if config.use_pricelist else self.env['product.pricelist']
            if order.pricelist_id != pricelist and (config.use_pricelist or order.pricelist_id != config.pricelist_id):
                raise ValidationError(_('Use the default POS pricelist.'))
            for line in order.lines:
                product = line.product_id
                source = line.refunded_orderline_id
                if source:
                    # 原单退货只认同公司、同产品的已售正数行，忽略此后调价或折扣上限变化。
                    if not (line.qty < 0 < source.qty and source.product_id == product
                            and source.company_id == order.company_id
                            and source.order_id.state in ('paid', 'done', 'invoiced')
                            and source.order_id.currency_id == order.currency_id
                            and line.discount == source.discount and line.price_unit == source.price_unit):
                        raise ValidationError(_('Refunds must match the original sale price and discount.'))
                    continue
                if not 0 <= line.discount <= product.pos_max_discount or (line.discount and not config.manual_discount):
                    raise ValidationError(_('%(product)s: maximum POS discount is %(limit)s%%.',
                                            product=product.display_name,
                                            limit=product.pos_max_discount if config.manual_discount else 0))
                extra = product._get_product_price_context(line.attribute_value_ids)
                extra.setdefault('no_variant_attributes_price_extra', ())
                price = pricelist._get_product_price(
                    product.with_context(**extra), line.qty, currency=order.currency_id)
                taxes = product.taxes_id.filtered_domain(self.env['account.tax']._check_company_domain(order.company_id))
                price = self.env['account.tax']._fix_tax_included_price_company(
                    price, taxes, order.fiscal_position_id.map_tax(taxes), order.company_id)
                expected = round(float_round(price, precision_digits=digits), digits)
                if not math.isfinite(line.price_unit) or line.price_unit < 0 or line.price_unit != expected:
                    raise ValidationError(_('The POS unit price for %s must match the system price.', product.display_name))

    def _process_saved_order(self, draft):
        # 价格校验包括草稿，库存只在完成收款时复核，覆盖离线回传。
        self._check_pos_pricing()
        if not draft:
            self.session_id.check_sale_stock([(line.product_id.id, line.qty) for line in self.lines])
        # 同步载荷另带行小计，避免仅改小计或应付总额绕过单价、折扣校验。
        for line in self.lines:
            amounts = line._compute_amount_line_all()
            if any(self.currency_id.compare_amounts(line[key], amount) for key, amount in amounts.items()):
                raise ValidationError(_('POS totals must match the calculated prices and discounts.'))
        if self.currency_id.compare_amounts(self.amount_total, sum(self.lines.mapped('price_subtotal_incl'))):
            raise ValidationError(_('POS totals must match the calculated prices and discounts.'))
        return super()._process_saved_order(draft)

    def write(self, vals):
        # 仅在离开草稿时验证，关账与历史开票不按今天的价格重算。
        settling = self.browse()
        if vals.get('state') in ('paid', 'done', 'invoiced'):
            settling = self.filtered(lambda o: o.state in ('draft', 'cancel'))
        if 'pricelist_id' in vals:
            for order in self:
                config = order.session_id.config_id
                if order.state not in ('draft', 'cancel'):
                    allowed = [order.pricelist_id.id]
                else:
                    allowed = [config.pricelist_id.id] if config.use_pricelist else [False, config.pricelist_id.id]
                if vals['pricelist_id'] not in allowed:
                    raise ValidationError(_('Use the default POS pricelist.'))
        result = super().write(vals)
        if settling:
            settling._check_pos_pricing()
        return result


class PosOrderLine(models.Model):
    _inherit = 'pos.order.line'

    @api.model_create_multi
    def create(self, vals_list):
        # 直接创建终态订单或通过接口追加成交行时同样校验，草稿在同步或结算时统一检查。
        lines = super().create(vals_list)
        completed = lines.order_id.filtered(lambda order: order.state not in ('draft', 'cancel'))
        if completed:
            completed._check_pos_pricing()
        return lines

    def write(self, vals):
        # 已成交行也是后续原单退款的依据，锁定影响原售价的字段。
        if not {'price_unit', 'discount', 'product_id', 'qty', 'order_id', 'refunded_orderline_id'} & vals.keys():
            return super().write(vals)
        orders = self.order_id | self.env['pos.order'].browse(vals.get('order_id') or [])
        if any(order.state not in ('draft', 'cancel') for order in orders):
            raise ValidationError(_('A completed POS sale cannot be repriced.'))
        result = super().write(vals)
        self.order_id._check_pos_pricing()
        return result
