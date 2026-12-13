from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    # 接管此前手动配置的费用产品，保留 ID 和业务引用；首次升级同时清空默认税。
    env = api.Environment(cr, SUPERUSER_ID, {})
    for xml_name, code in (
        ('product_international_freight', 'LC-FREIGHT'),
        ('product_customs_clearance', 'LC-CUSTOMS'),
    ):
        if env.ref('pengzhan_base.' + xml_name, raise_if_not_found=False):
            continue
        variants = env['product.product'].with_context(active_test=False).search([
            ('default_code', '=', code),
        ])
        if not variants:
            continue
        product = variants.product_tmpl_id
        if len(variants) != 1 or len(product.product_variant_ids) != 1 or (
            product.detailed_type != 'service' or not product.landed_cost_ok
        ):
            raise ValueError('Cannot adopt conflicting landed cost product: ' + code)
        env['ir.model.data'].create({
            'module': 'pengzhan_base',
            'name': xml_name,
            'model': 'product.template',
            'res_id': product.id,
            'noupdate': True,
        })
        product.write({'taxes_id': [(5, 0, 0)], 'supplier_taxes_id': [(5, 0, 0)]})
