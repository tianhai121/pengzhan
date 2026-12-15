from odoo import api, models


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    @api.constrains('partner_id')
    def _check_partner_tax_id(self):
        # 导入或接口指定客户时同样阻止使用历史空税号客户。
        self.partner_id._check_customer_tax_id()
