from odoo import api, fields, models


class StockLocation(models.Model):
    _inherit = 'stock.location'
    _rec_names_search = ['name', 'complete_name', 'barcode']

    name = fields.Char(translate=True)
    display_name = fields.Char(compute='_compute_display_name', recursive=True)

    @api.depends('name', 'location_id.complete_name', 'usage')
    def _compute_complete_name(self):
        # 存储路径固定使用源名称，防止翻译操作改变排序及旧接口的路径标识。
        super(StockLocation, self.with_context(lang='en_US'))._compute_complete_name()

    @api.depends('name', 'location_id.display_name', 'usage')
    @api.depends_context('lang')
    def _compute_display_name(self):
        # 按当前语言拼接显示路径，保留标准视图位置不带父路径的规则。
        for location in self:
            if location.location_id and location.usage != 'view':
                location.display_name = '%s/%s' % (
                    location.location_id.display_name, location.name,
                )
            else:
                location.display_name = location.name
