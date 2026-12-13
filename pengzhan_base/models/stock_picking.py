from odoo import fields, models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    # 使用独立存储值保留历史货柜号；原生欠单复制时继续带入。
    container_number = fields.Char(string='Container Number')
