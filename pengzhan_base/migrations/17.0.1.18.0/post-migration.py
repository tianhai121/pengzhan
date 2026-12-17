from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    # 只更新存在已完成供应商退货的订单计算值，不修改历史账单、付款或核销。
    env = api.Environment(cr, SUPERUSER_ID, {})
    lines = env['stock.move'].search([
        ('purchase_line_id.order_id.state', 'in', ('purchase', 'done')),
        ('location_dest_id.usage', '=', 'supplier'), ('state', '=', 'done'),
    ]).purchase_line_id
    lines._compute_pz_net_return_qty()
    lines._compute_qty_invoiced()
    lines.order_id._get_invoiced()
