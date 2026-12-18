from odoo import _, api, fields, models
from odoo.tools import float_compare
from odoo.exceptions import AccessError, ValidationError


def _locked(pickings):
    # 同时检查变更前后所属单据，防止通过移动明细或改绑绕开表头权限。
    return pickings.filtered(lambda p: p.pz_stage and not p._pz_authorized())


def _deny_locked(pickings):
    # 只影响已提交内部单，不拦截采购、销售和无调拨单的原生盘点。
    if _locked(pickings):
        raise AccessError(_('Submitted transfers are locked.'))


class Move(models.Model):
    _inherit = 'stock.move'

    pz_product_code = fields.Char(related='product_id.default_code', string='Product Code',
                                  readonly=True, compute_sudo=False)

    @api.model_create_multi
    def create(self, vals_list):
        # 新增移动不得向已提交单据夹带产品。
        moves = super().create(vals_list)
        _deny_locked(moves.picking_id)
        if any(m.state == 'done' and not m.picking_id._pz_authorized()
               for m in moves if m.picking_id.picking_type_code == 'internal'):
            raise AccessError(_('Use the internal transfer approval buttons.'))
        return moves

    def write(self, vals):
        # 发出库管只可改需求，交给原生反预留和分配后复核整单可用量。
        if 'picking_id' in vals:
            _deny_locked(self.env['stock.picking'].browse(vals['picking_id']))
        if vals.get('state') == 'done':
            self._pz_require_approval()
        if set(vals) & {'product_uom_qty', 'product_uom', 'product_id', 'quantity', 'picked', 'move_line_ids',
                        'picking_id', 'location_id', 'location_dest_id', 'state', 'origin_returned_move_id',
                        'move_orig_ids', 'restrict_partner_id', 'lot_ids', 'picking_type_id', 'scrapped'}:
            locked = _locked(self.picking_id)
            if locked:
                if (set(vals) != {'product_uom_qty'} or len(locked) != 1
                        or self.picking_id != locked or locked.pz_stage != 'dispatch'):
                    raise AccessError(_('Only the requested quantity can be changed before dispatch.'))
                locked._pz_check_keeper('dispatch')
                p = locked._pz_processing()
                result = super(Move, self.with_env(p.env)).write(vals)
                p._pz_reserve()
                p._pz_sync_receipt()
                return result
        return super().write(vals)

    def _pz_require_approval(self):
        # 最终扣库和计价前再次阻断跳过调拨单的直接调用。
        if any(not p._pz_authorized() for p in self.picking_id._pz_internal()):
            raise AccessError(_('Use the internal transfer approval buttons.'))

    def _action_done(self, cancel_backorder=False):
        # 原生库存、领用与估值逻辑保持原有调用顺序。
        self._pz_require_approval()
        return super()._action_done(cancel_backorder=cancel_backorder)

    @api.ondelete(at_uninstall=False)
    def _pz_check_unlink(self):
        # 保护已预留及在途数量。
        _deny_locked(self.picking_id)

    @api.constrains('location_id', 'location_dest_id', 'picking_id')
    def _pz_check_locations(self):
        # 从移动记录直接改道也要受表头限制。
        for move in self:
            p = move.picking_id
            if p.picking_type_code == 'internal' and not p._pz_authorized() and (
                    move.location_id != p.location_id or move.location_dest_id != p.location_dest_id):
                raise ValidationError(_('Detailed operations must follow the transfer route.'))


class MoveLine(models.Model):
    _inherit = 'stock.move.line'

    pz_product_code = fields.Char(related='product_id.default_code', string='Product Code',
                                  readonly=True, compute_sudo=False)

    def _pz_check_locked(self):
        # 明细可能仅关联移动，两个入口都需校验。
        _deny_locked(self.picking_id | self.move_id.picking_id)

    @api.model_create_multi
    def create(self, vals_list):
        # 原生直接新增已完成明细会改库存，必须和主单一同受控。
        lines = super().create(vals_list)
        lines._pz_check_locked()
        return lines

    def write(self, vals):
        # 仅允许负责仓库的库管在审核前更换本仓明细货位，其余已提交字段继续锁定。
        if len(self) == 1 and _locked(self.picking_id) and set(vals) in ({'location_id'}, {'location_dest_id'}):
            p = self.picking_id
            sending = 'location_id' in vals
            if self.move_id.picking_id != p or (not sending and not p.pz_dispatch_id):
                raise AccessError(_('Submitted transfers are locked.'))
            p._pz_check_keeper('dispatch' if sending else 'receive')
            root = p.location_id if sending else p.location_dest_id
            dest = self.env['stock.location'].browse(next(iter(vals.values()))).exists()
            if (not dest or not dest.active or dest.usage != 'internal' or dest.pz_hold
                    or dest.company_id != p.company_id or not dest.parent_path.startswith(root.parent_path)):
                raise ValidationError(_('Detailed operations must follow the transfer route.'))
            if sending and dest != self.location_id:
                available = self.move_id._get_available_quantity(
                    dest, lot_id=self.lot_id, package_id=self.package_id, owner_id=self.owner_id, strict=True)
                if float_compare(available, self.quantity_product_uom, precision_rounding=self.product_id.uom_id.rounding) < 0:
                    raise ValidationError(_('Insufficient stock for %(product)s in %(location)s.',
                                            product=self.product_id.display_name, location=dest.display_name))
            return super(MoveLine, self.with_env(p._pz_processing().env)).write(vals)
        if set(vals) & {'quantity', 'quantity_product_uom', 'product_uom_id', 'picked', 'product_id',
                        'location_id', 'location_dest_id', 'move_id', 'picking_id', 'lot_id', 'lot_name',
                        'owner_id', 'package_id', 'result_package_id', 'quant_id', 'state'}:
            self._pz_check_locked()
            if 'picking_id' in vals:
                _deny_locked(self.env['stock.picking'].browse(vals['picking_id']))
            if 'move_id' in vals:
                _deny_locked(self.env['stock.move'].browse(vals['move_id']).picking_id)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _pz_check_unlink(self):
        # 驳回由审核动作统一释放预留，不允许手动删除已提交明细。
        self._pz_check_locked()

    @api.constrains('location_id', 'location_dest_id', 'move_id', 'picking_id')
    def _pz_check_locations(self):
        # 保留原生子库位分配，但不能通过详细操作跨出表头路线。
        for line in self:
            p = line.move_id.picking_id or line.picking_id
            if p.picking_type_code == 'internal' and not p._pz_authorized() and (
                    (line.picking_id and line.picking_id != p)
                    or not line.location_id.parent_path.startswith(p.location_id.parent_path)
                    or not line.location_dest_id.parent_path.startswith(p.location_dest_id.parent_path)):
                raise ValidationError(_('Detailed operations must follow the transfer route.'))
