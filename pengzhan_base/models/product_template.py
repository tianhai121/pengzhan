from odoo import api, fields, models


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    # 新建默认可库存并开启 POS；用户显式选择其他类型或关闭 POS 时不覆盖。
    detailed_type = fields.Selection(default='product')
    available_in_pos = fields.Boolean(default=True)
    list_price = fields.Float(tracking=True, digits=(16, 0))
    default_code = fields.Char(tracking=True)
    standard_price = fields.Float(
        tracking=True, digits=(16, 2), groups='pengzhan_base.group_product_cost_reader')

    @api.model
    def default_get(self, fields_list):
        # 保留框架的产品类型默认值，仅清除不符合末级选择要求的默认类别。
        values = super().default_get(fields_list)
        return self._prepare_creation_defaults(values, fields_list)

    @api.model
    def _prepare_creation_defaults(self, values, fields_list):
        # 模板和变体共享末级类别默认值规则，不覆盖用户显式指定的产品类型。
        if 'categ_id' in fields_list and values.get('categ_id'):
            category = self.env['product.category'].browse(values['categ_id'])
            if category.with_context(active_test=False).child_id:
                values['categ_id'] = False
        return values
