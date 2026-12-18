from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # 只修复上一版撤除货柜流程时归档的三个原始变体，不强制重置其他版本或手工维护的产品。
    if version != '17.0.1.15.0':
        return
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False})
    for key in ('duty', 'clearance', 'service'):
        template = env.ref('pz_stock.import_' + key)
        variant = template.product_variant_ids
        code = 'LC-' + key.upper()
        if (template.active or len(variant) != 1 or variant.active
                or variant.default_code != code + '-deactivated'):
            continue
        # 先启用原变体再恢复模板，保留原账单关联。编号冲突由唯一约束阻止，不能挪用其他产品。
        variant.write({'active': True, 'default_code': code})
        template.action_unarchive()
