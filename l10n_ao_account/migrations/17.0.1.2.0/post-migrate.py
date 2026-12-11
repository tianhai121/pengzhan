from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """升级商品贸易默认科目、过渡科目核销及中葡名称，不重写既有凭证。"""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['account.chart.template']._migrate_ao_trade_accounts()
    env['account.chart.template']._simplify_ao_chinese_account_names()
    env['account.chart.template']._fill_ao_journal_name_translations()
