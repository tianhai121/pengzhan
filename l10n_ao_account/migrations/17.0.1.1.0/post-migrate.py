from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """升级时补齐空库存默认值和中葡译名，不重载科目表或覆盖用户自定义。"""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['account.chart.template']._fill_ao_stock_account_defaults()
    env['account.chart.template']._fill_ao_account_name_translations()
