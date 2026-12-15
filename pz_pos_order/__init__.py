from . import models


def pre_init_hook(env):
    # 旧库沿用原字段、视图和约束记录，避免升级清理旧模块时删除折扣及分类映射。
    identifiers = env['ir.model.data'].search([
        ('module', '=', 'pengzhan_base'),
        ('name', 'in', [
            'field_product_template__pos_max_discount',
            'field_product_product__pos_max_discount',
            'field_pos_category__pz_root_id',
            'constraint_pos_category_pz_root_unique',
            'pos_order_system_price',
            'pos_config_kanban_balance_label',
        ]),
    ])
    if identifiers:
        identifiers.write({'module': 'pz_pos_order'})
    # 外键没有独立的外部 ID，和唯一约束一起转移到新模块。
    constraints = env['ir.model.constraint'].search([
        ('module.name', '=', 'pengzhan_base'),
        ('model.model', '=', 'pos.category'),
        ('name', 'in', ['pos_category_pz_root_unique', 'pos_category_pz_root_id_fkey']),
    ])
    if constraints:
        constraints.write({'module': env.ref('base.module_pz_pos_order').id})
