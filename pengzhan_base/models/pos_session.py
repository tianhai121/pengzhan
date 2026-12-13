from odoo import models


class PosSession(models.Model):
    _inherit = 'pos.session'

    def _loader_params_product_product(self):
        # 无成本组的收银员继续加载商品，但响应中不包含受限的产品成本。
        values = super()._loader_params_product_product()
        if not self.env.user.has_group('pengzhan_base.group_product_cost_reader'):
            values['search_params']['fields'] = [
                name for name in values['search_params']['fields'] if name != 'standard_price']
        return values
