from odoo import models
from odoo.osv import expression


class PosSession(models.Model):
    _inherit = 'pos.session'

    def _get_pos_ui_pos_config(self, params):
        # 用外部 ID 标识默认客户，避免按名称或固定数据库编号置顶。
        values = super()._get_pos_ui_pos_config(params)
        partner = self.env.ref('pengzhan_base.partner_client_final', raise_if_not_found=False)
        values['pengzhan_client_final_id'] = partner.id if partner else False
        return values

    def _get_pos_ui_res_partner(self, params):
        # 默认客户也需经过正常访问规则读取，避免初始加载数量限制导致无法置顶。
        values = super()._get_pos_ui_res_partner(params)
        partner = self.env.ref('pengzhan_base.partner_client_final', raise_if_not_found=False)
        if partner and partner.id not in {row['id'] for row in values}:
            values += self.env['res.partner'].search_read(
                [('id', '=', partner.id)], params['search_params']['fields'])
        return values

    def _loader_params_res_partner(self):
        # 加载联系人类型供前端筛选，保留历史订单所需的联系人资料。
        values = super()._loader_params_res_partner()
        values['search_params']['fields'].append('partner_type')
        return values

    def get_pos_customers_by_params(self, custom_search_params):
        # 客户选择搜索独立限制类型；原生按 ID 补载历史订单联系人仍保持可用。
        params = dict(custom_search_params)
        params['domain'] = expression.AND([
            params.get('domain', []), self.env['res.partner']._customer_selection_domain()])
        return super().get_pos_ui_res_partner_by_params(params)

    def _loader_params_product_product(self):
        # 无成本组的收银员继续加载商品，但响应中不包含受限的产品成本。
        values = super()._loader_params_product_product()
        values['search_params']['fields'].append('pos_max_discount')
        if not self.env.user.has_group('pengzhan_base.group_product_cost_reader'):
            values['search_params']['fields'] = [
                name for name in values['search_params']['fields'] if name != 'standard_price']
        return values
