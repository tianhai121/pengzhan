from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class Picking(models.Model):
    _inherit = 'stock.picking'

    def action_detailed_operations(self):
        # 单独打开详细操作时按当前收货或审核阶段显示货位，普通业务沿用原视图。
        action = super().action_detailed_operations()
        action['context'].update(
            pz_choose_bin=self.pz_waiting_receipt,
            pz_arrived=bool(self.pz_arrival_at),
            pz_source_choice=self.pz_stage == 'dispatch' and self.pz_can_approve,
            pz_fixed_lines=bool(self.pz_stage or self.pz_arrival_at),
            pz_receive_choice=bool(self.pz_dispatch_id and self.pz_stage == 'receive' and self.pz_can_approve),
        )
        return action


class Move(models.Model):
    _inherit = 'stock.move'

    # 行内弹窗由前端直接打开，通过父记录判断是否显示货位及锁定状态。
    pz_choose_bin = fields.Boolean(related='picking_id.pz_waiting_receipt')
    pz_arrived_at = fields.Datetime(related='picking_id.pz_arrival_at')


class MoveLine(models.Model):
    _inherit = 'stock.move.line'

    pz_storage_id = fields.Many2one('stock.location', string='Final Storage Location', copy=False,
                                    check_company=True, ondelete='restrict')
    pz_stock_root_id = fields.Many2one(related='picking_id.picking_type_id.warehouse_id.lot_stock_id')
    pz_base_uom_id = fields.Many2one(related='product_id.uom_id', string='Stock Unit')
    pz_bin_warehouse_id = fields.Many2one(related='pz_storage_id.warehouse_id', store=True, string='Warehouse')
    pz_container = fields.Char(related='picking_id.container_number', store=True, string='Container Number')
    pz_received_at = fields.Datetime(related='picking_id.pz_arrival_at', store=True, string='Physical Arrival')
    pz_arrival_user_id = fields.Many2one(related='picking_id.pz_arrival_by', string='Arrival Confirmed By')

    @api.model_create_multi
    def create(self, vals_list):
        # 只在带柜收货建立明细时默认主库存，保留人工拆分时逐行指定的货架。
        lines = super().create(vals_list)
        for line in lines.filtered(lambda l: l.picking_id.pz_waiting_receipt and not l.pz_storage_id):
            line.pz_storage_id = line.pz_stock_root_id
        return lines

    @api.constrains('pz_storage_id')
    def _pz_check_storage(self):
        # 选择和正式入库时都复查库位树，避免停用、跨仓、跨公司及虚拟库位。
        for line in self:
            dest, root = line.pz_storage_id, line.pz_stock_root_id
            if not dest and not line.picking_id.pz_waiting_receipt:
                continue
            if (not line.picking_id.pz_waiting_receipt or not root or not dest or not dest.active
                    or dest.usage != 'internal' or dest.pz_hold or dest.company_id != line.company_id
                    or not dest.parent_path.startswith(root.parent_path)):
                raise ValidationError(_('Select an active stock location in the receiving warehouse.'))


class Product(models.Model):
    _inherit = 'product.product'

    pz_pending_qty = fields.Float(string='Awaiting Allocation Qty', compute='_pz_compute_physical',
                                  digits='Product Unit of Measure', groups='stock.group_stock_user')
    pz_physical_qty = fields.Float(string='Physical Qty', compute='_pz_compute_physical',
                                   digits='Product Unit of Measure', groups='stock.group_stock_user')

    @api.depends('qty_available', 'stock_move_ids.move_line_ids.pz_received_at',
                 'stock_move_ids.move_line_ids.pz_storage_id', 'stock_move_ids.picking_id.state')
    @api.depends_context('location', 'warehouse', 'allowed_company_ids')
    def _pz_compute_physical(self):
        # 用最终货位替换在手量查询中的位置条件，按商品基本单位批量汇总，沿用明细记录规则。
        # 手工拆行后移动可能仍显示部分预留，以完成实收核对的收货单为准。
        domain = [('product_id', 'in', self.ids), ('pz_received_at', '!=', False),
                  ('picking_id.state', '=', 'assigned'), ('state', 'not in', ('cancel', 'done')),
                  ('company_id', 'in', self.env.companies.ids)]
        for term in self._get_domain_locations()[0]:
            if isinstance(term, tuple) and term[0] == 'location_id':
                term = ('pz_storage_id', *term[1:])
            domain.append(term)
        pending = dict(self.env['stock.move.line']._read_group(
            domain, ['product_id'], ['quantity_product_uom:sum']))
        for product in self:
            product.pz_pending_qty = pending.get(product, 0.0)
            product.pz_physical_qty = product.qty_available + product.pz_pending_qty
