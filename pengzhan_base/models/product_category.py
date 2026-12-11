from odoo import api, fields, models


class ProductCategory(models.Model):
    _inherit = 'product.category'
    _rec_names_search = ['name', 'complete_name', 'code']

    name = fields.Char(translate=True)
    code = fields.Char(string='Category Code', index=True, copy=False)
    category_level = fields.Integer(
        string='Category Level', compute='_compute_category_level',
        store=True, recursive=True, index=True,
        help='Root categories are level 1. Each child adds one level.',
    )
    display_name = fields.Char(compute='_compute_display_name', recursive=True)

    _sql_constraints = [
        ('code_unique', 'unique(code)', 'The category code must be unique.'),
    ]

    @api.depends('parent_id.category_level')
    def _compute_category_level(self):
        # 按实际父子关系存储层级，移动节点时由依赖链更新全部后代。
        for category in self:
            category.category_level = category.parent_id.category_level + 1

    @api.depends('name', 'parent_id.display_name')
    @api.depends_context('lang', 'hierarchical_naming')
    def _compute_display_name(self):
        # 完整显示路径按当前语言实时拼接，避免存储路径缓存另一语言的名称。
        for category in self:
            if self.env.context.get('hierarchical_naming', True) and category.parent_id:
                category.display_name = '%s / %s' % (
                    category.parent_id.display_name, category.name,
                )
            else:
                category.display_name = category.name
