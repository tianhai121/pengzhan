from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    # 模块升级后补齐历史联系人；正常新建联系人继续默认客户。
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['res.partner']._backfill_partner_identity()
