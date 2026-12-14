from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # 默认客户使用 noupdate 数据，仅定向修正公司身份，不覆盖用户维护的其他信息。
    env = api.Environment(cr, SUPERUSER_ID, {})
    partner = env.ref('pengzhan_base.partner_client_final', raise_if_not_found=False)
    if partner and not partner.is_company:
        partner.write({'is_company': True})
