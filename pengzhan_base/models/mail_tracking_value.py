from odoo import api, fields, models


class MailTrackingValue(models.Model):
    _inherit = 'mail.tracking.value'

    cost_company_id = fields.Many2one('res.company', string='Cost Company', readonly=True)

    @api.model
    def _create_tracking_values(self, initial_value, new_value, col_name, col_info, record):
        # 共享产品没有固定公司，成本日志必须保存本次公司相关成本所属的公司。
        values = super()._create_tracking_values(initial_value, new_value, col_name, col_info, record)
        if col_name == 'standard_price' and record._name in ('product.template', 'product.product'):
            values['cost_company_id'] = record.env.company.id
        elif col_name == 'amount_total' and record._name == 'stock.landed.cost':
            # 分摊单属于确定的公司，与当前切换的主公司可能不同。
            values['cost_company_id'] = record.company_id.id
        return values

    def _tracking_value_format(self):
        # 消息可能以 sudo 格式化，成本和分摊金额仍按实际用户及原公司过滤。
        allowed_companies = self.env.user.company_ids
        can_read = self.env.user.has_group('pengzhan_base.group_product_cost_reader')
        protected = {('product.product', 'standard_price'), ('product.template', 'standard_price'),
                     ('stock.landed.cost', 'amount_total')}
        visible = self.filtered(lambda value:
            (value.field_id.model, value.field_id.name) not in protected
            or (can_read and value.cost_company_id in allowed_companies))
        return super(MailTrackingValue, visible)._tracking_value_format()
