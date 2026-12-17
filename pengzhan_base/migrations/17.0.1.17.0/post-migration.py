from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    # 升级现有公司采购产品及已确认订单，不改销售策略和原有凭证。
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['purchase.order']._pz_apply_ordered_billing()
