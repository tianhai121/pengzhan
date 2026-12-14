from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # 一次性处理所有公司的非接收作业类型，包含归档记录，保留接收的原有策略。
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False})
    picking_types = env['stock.picking.type'].search([
        ('code', '!=', 'incoming'),
        ('create_backorder', '!=', 'never'),
    ])
    if picking_types:
        picking_types.write({'create_backorder': 'never'})
