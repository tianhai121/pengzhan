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
        return values

    def _tracking_value_format(self):
        # 原生消息使用 sudo 格式化日志，仍按实际用户的公司范围过滤产品成本。
        allowed_companies = self.env.user.company_ids
        visible = self.filtered(lambda value: not (
            value.field_id.name == 'standard_price'
            and value.field_id.model in ('product.template', 'product.product')
        ) or value.cost_company_id in allowed_companies)
        return super(MailTrackingValue, visible)._tracking_value_format()
