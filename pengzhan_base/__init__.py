from . import models


def post_init_hook(env):
    # 安装时同步采购开单和欠单规则并补齐已有联系人身份。
    env['purchase.order']._pz_apply_ordered_billing()
    env['stock.picking.type'].with_context(active_test=False).search([
        ('code', '!=', 'incoming'), ('create_backorder', '!=', 'never'),
    ]).write({'create_backorder': 'never'})
    env['res.partner']._backfill_partner_identity()
