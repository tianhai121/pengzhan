from odoo import _, api, fields, models, tools
from odoo.exceptions import ValidationError


class StockWarehouse(models.Model):
    _inherit = 'stock.warehouse'

    name = fields.Char(translate=True)

    def init(self):
        # JSON 翻译集合不能替代名称唯一性；源名称索引同时保护并发和翻译入口。
        super().init()
        tools.create_unique_index(
            self.env.cr, 'stock_warehouse_pz_name_company_uniq', self._table,
            ["(name->>'en_US')", 'company_id'],
        )

    @api.constrains('name', 'company_id')
    def _check_source_name_unique(self):
        # 即使翻译不同，同一公司仍不能拥有相同源名称的仓库。
        for warehouse in self.with_context(lang='en_US', active_test=False):
            if self.with_context(lang='en_US', active_test=False).search_count([
                ('name', '=', warehouse.name),
                ('company_id', '=', warehouse.company_id.id),
                ('id', '!=', warehouse.id),
            ], limit=1):
                raise ValidationError(_(
                    'The name of the warehouse must be unique per company!'
                ))

    @api.depends('name')
    @api.depends_context('lang')
    def _compute_display_name(self):
        # 同一请求切换语言时分别缓存仓库显示名，避免复用其他语言的名称。
        super()._compute_display_name()
