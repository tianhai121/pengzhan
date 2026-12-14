from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """仅为使用安哥拉科目表的独立公司补齐现金流量标签，不重载整套科目表。"""
    env = api.Environment(cr, SUPERUSER_ID, {})
    companies = env['res.company'].with_context(active_test=False).search([
        ('chart_template', '=', 'ao'), ('parent_id', '=', False),
    ])
    env['account.chart.template']._fill_ao_cash_flow_tags(companies)
