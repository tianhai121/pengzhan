from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.float_utils import float_compare
from odoo.tools.misc import clean_context


# 仅当前 Python 调用链持有该对象，客户端传入同名上下文不能获得审批权限。
_FLOW = object()
_AUDIT = {
    'pz_stage', 'pz_dispatch_id', 'pz_source_wh_id', 'pz_target_wh_id',
    'pz_requested_by', 'pz_requested_at', 'pz_sent_by', 'pz_sent_at',
    'pz_received_by', 'pz_received_at', 'pz_reject_reason',
    'pz_original_id', 'pz_return_id', 'pz_cancel_by', 'pz_cancel_reason', 'pz_receipt_ids',
}


class Warehouse(models.Model):
    _inherit = 'stock.warehouse'

    pz_keeper_ids = fields.Many2many('res.users', 'pz_warehouse_keeper_rel', 'warehouse_id', 'user_id',
                                     string='Warehouse Keepers', copy=False)

    @api.constrains('pz_keeper_ids', 'company_id')
    def _pz_check_keepers(self):
        # 名单只能由库存管理员维护，不给被选用户授予库存或跨公司权限。
        for warehouse in self:
            keepers = warehouse.with_context(active_test=False).pz_keeper_ids
            if keepers and not self.env.user.has_group('stock.group_stock_manager'):
                raise AccessError(_('Only inventory administrators can configure warehouse keepers.'))
            for user in keepers:
                if (user.share or not user.active or warehouse.company_id not in user.company_ids
                        or not user.with_user(user).has_group('stock.group_stock_user')):
                    raise ValidationError(_('Select active inventory users with access to the warehouse company.'))

    def write(self, vals):
        # 清空名单也需要配置权限。
        if 'pz_keeper_ids' in vals and not self.env.user.has_group('stock.group_stock_manager'):
            raise AccessError(_('Only inventory administrators can configure warehouse keepers.'))
        return super().write(vals)


class Picking(models.Model):
    _inherit = 'stock.picking'

    pz_stage = fields.Selection([
        ('dispatch', 'Awaiting Dispatch'), ('receive', 'Awaiting Receipt'),
        ('waiting', 'Waiting for Dispatch'), ('held', 'Receipt Suspended'),
        ('returning', 'Return Requested'), ('back', 'Awaiting Return'),
        ('returned', 'Returned to Source'), ('cancelled', 'Transfer Cancelled'),
        ('transit', 'In Transit'), ('done', 'Transfer Completed'),
    ], string='Transfer Approval', copy=False, readonly=True, tracking=True, index=True)
    pz_source_wh_id = fields.Many2one('stock.warehouse', string='Source Warehouse', check_company=True,
                                      readonly=True, copy=False)
    pz_target_wh_id = fields.Many2one('stock.warehouse', string='Destination Warehouse', check_company=True,
                                      readonly=True, copy=False)
    pz_dispatch_id = fields.Many2one('stock.picking', string='Dispatch Transfer', ondelete='restrict',
                                     check_company=True, copy=False, readonly=True)
    pz_receipt_ids = fields.One2many('stock.picking', 'pz_dispatch_id', string='Linked Receipts', readonly=True)
    pz_receipt_id = fields.Many2one('stock.picking', string='Receipt Transfer', compute='_pz_compute_receipt')
    pz_requested_by = fields.Many2one('res.users', string='Submitted By', readonly=True, copy=False)
    pz_requested_at = fields.Datetime(string='Submitted At', readonly=True, copy=False)
    pz_sent_by = fields.Many2one('res.users', string='Dispatched By', readonly=True, copy=False)
    pz_sent_at = fields.Datetime(string='Dispatched At', readonly=True, copy=False)
    pz_received_by = fields.Many2one('res.users', string='Received By', readonly=True, copy=False)
    pz_received_at = fields.Datetime(string='Received At', readonly=True, copy=False)
    pz_reject_reason = fields.Text(string='Rejection Reason', copy=False, readonly=True, tracking=True)
    pz_original_id = fields.Many2one('stock.picking', string='Original Dispatch', check_company=True,
                                      readonly=True, copy=False, ondelete='restrict')
    pz_return_id = fields.Many2one('stock.picking', string='Transit Return', check_company=True,
                                    readonly=True, copy=False, tracking=True, ondelete='restrict')
    pz_cancel_by = fields.Many2one('res.users', string='Cancellation Requested By', readonly=True,
                                    copy=False, tracking=True)
    pz_cancel_reason = fields.Text(string='Cancellation Reason', copy=False, readonly=True, tracking=True)
    pz_can_cancel_pair = fields.Boolean(compute='_pz_compute_pair_controls')
    pz_can_request_return = fields.Boolean(compute='_pz_compute_pair_controls')
    pz_can_withdraw = fields.Boolean(compute='_pz_compute_pair_controls')
    pz_can_confirm_return = fields.Boolean(compute='_pz_compute_pair_controls')
    pz_can_approve = fields.Boolean(compute='_pz_compute_controls')
    pz_fixed_route = fields.Boolean(compute='_pz_compute_controls')

    _sql_constraints = [
        ('single_receipt', 'unique(pz_dispatch_id)', 'A dispatch can have only one receipt.'),
    ]

    @api.depends('pz_receipt_ids')
    def _pz_compute_receipt(self):
        # 唯一约束保证最多一张接收单，表单直接展示可点击的单据链接。
        for p in self:
            p.pz_receipt_id = p.pz_receipt_ids

    def _pz_internal(self):
        # 已进入审核的单据不能通过更改作业类型配置绕过控制。
        return self.filtered(lambda p: p.pz_stage or p.picking_type_code == 'internal')

    def _pz_same_warehouse(self):
        # 根据作业的默认位置判断免审资格，不能由申请人自行指定路线触发免审。
        operation = self.picking_type_id
        src, dst = operation.default_location_src_id, operation.default_location_dest_id
        return (src.usage == dst.usage == 'internal' and src.warehouse_id
                and src.warehouse_id == dst.warehouse_id == operation.warehouse_id)

    @api.depends_context('uid')
    @api.depends('pz_stage', 'return_id', 'picking_type_id', 'pz_source_wh_id.pz_keeper_ids',
                 'pz_target_wh_id.pz_keeper_ids')
    def _pz_compute_controls(self):
        # 仅界面显示使用；提交和审核均重新校验实时权限。
        for p in self:
            p.pz_fixed_route = bool(p.picking_type_code == 'internal' and (
                p.return_id or p.pz_stage or not p._pz_same_warehouse()))
            wh = p.pz_source_wh_id if p.pz_stage == 'dispatch' else p.pz_target_wh_id
            p.pz_can_approve = p.pz_stage in ('dispatch', 'receive') and self.env.user in wh.pz_keeper_ids

    @api.depends_context('uid')
    @api.depends('pz_stage', 'pz_dispatch_id.pz_stage', 'pz_original_id.pz_stage', 'pz_receipt_ids',
                 'pz_source_wh_id.pz_keeper_ids', 'pz_requested_by', 'pz_cancel_by')
    def _pz_compute_pair_controls(self):
        # 两端显示相同的取消入口，退回单只让发出仓库管确认。
        for p in self:
            sent = p.pz_dispatch_id or p.pz_original_id or p
            keeper = self.env.user in sent.pz_source_wh_id.pz_keeper_ids
            can_cancel = keeper or sent.pz_requested_by == self.env.user
            p.pz_can_cancel_pair = bool(can_cancel and sent.pz_receipt_ids and sent.pz_stage == 'dispatch'
                                        and p.pz_stage in ('dispatch', 'waiting'))
            p.pz_can_request_return = bool(can_cancel and sent.pz_stage == 'transit'
                                            and p.pz_stage in ('transit', 'receive'))
            p.pz_can_withdraw = (p.pz_stage in ('returning', 'held', 'back')
                                 and sent.pz_cancel_by == self.env.user)
            p.pz_can_confirm_return = keeper and p.pz_stage == 'back'

    def _pz_route(self):
        # 实际库位取所属仓库，虚拟位置不设审核人。退回按原单反向，禁止伪造来源。
        self.ensure_one()
        src, dst, op = self.location_id, self.location_dest_id, self.picking_type_id
        if (op.code != 'internal' or not src.active or not dst.active or
                any(loc.company_id and loc.company_id != self.company_id for loc in src | dst)):
            raise ValidationError(_('Check the internal operation type and company locations.'))
        if self.pz_dispatch_id:
            sent = self.pz_dispatch_id
            valid = (sent.pz_stage == 'transit' and src == sent.location_dest_id and src.usage == 'transit'
                     and dst.usage == 'internal' and dst.warehouse_id == sent.pz_target_wh_id)
        elif op.sequence_code == 'DBIN':
            raise AccessError(_('Transfer receipts can only be generated by dispatch.'))
        elif self.pz_stage == 'dispatch' and self.pz_receipt_id:
            # 提交后实际目的地已变为中转位置，最终仓库由接收单保留。
            receipt = self.pz_receipt_id
            if (src != op.default_location_src_id or dst != self.company_id.internal_transit_location_id
                    or receipt.location_id != dst or receipt.location_dest_id != op.default_location_dest_id
                    or receipt.pz_stage != 'waiting'):
                raise ValidationError(_('The warehouse route has changed. Reject and resubmit the transfer.'))
            return src.warehouse_id, receipt.location_dest_id.warehouse_id
        elif self.return_id:
            origin = self.return_id
            valid = (origin.state == 'done' and origin.picking_type_code == 'internal'
                     and not origin.pz_dispatch_id and not origin.pz_receipt_ids
                     and op in (origin.picking_type_id, origin.picking_type_id.return_picking_type_id)
                     and src == origin.location_dest_id and dst == origin.location_id)
        elif self._pz_same_warehouse():
            valid = src.usage == dst.usage == 'internal' and src.warehouse_id == dst.warehouse_id == op.warehouse_id
        else:
            valid = src == op.default_location_src_id and dst == op.default_location_dest_id
        if not valid:
            raise ValidationError(_('Use the locations defined by the operation type or original transfer.'))
        source = src.warehouse_id if src.usage == 'internal' else self.env['stock.warehouse']
        target = dst.warehouse_id if dst.usage == 'internal' else self.env['stock.warehouse']
        if (not (source or target) or (src.usage == 'internal' and not source)
                or (dst.usage == 'internal' and not target)
                or any(not w.active or w.company_id != self.company_id for w in source | target)):
            raise ValidationError(_('Cannot determine the responsible warehouse.'))
        return source, target

    @api.constrains('location_id', 'location_dest_id', 'picking_type_id', 'return_id')
    def _pz_check_route(self):
        # 表头保存时即阻止改道，发出时的在途改道仅由系统执行。
        for p in self._pz_internal():
            if not p._pz_authorized() and self.env.context.get('_pz_new_receipt') is not _FLOW and p.state not in ('done', 'cancel'):
                p._pz_route()

    def _pz_authorized(self):
        # 限定为已检查过的本张调拨单，防止上下文传播到其他单据。
        return self.env.context.get('_pz_flow') == (_FLOW, self.id)

    def _pz_processing(self):
        # 保留真实用户及记录规则，只允许该单执行原生库存内部写入。
        return self.with_context(_pz_flow=(_FLOW, self.id))

    def _pz_lock(self, allow_done=False):
        # 锁定单据，避免重复点击和并发审批；同一事务内检查公司、权限和最新状态。
        self.ensure_one()
        self.check_access_rights('write')
        self.check_access_rule('write')
        if (self.picking_type_code != 'internal' or self.company_id not in self.env.companies
                or not self.env.user.has_group('stock.group_stock_user')):
            raise AccessError(_('Only inventory users in the transfer company can process internal transfers.'))
        self.env.cr.execute('SELECT id FROM stock_picking WHERE id = %s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        if self.state == 'cancel' or (self.state == 'done' and not allow_done):
            raise ValidationError(_('This transfer is already closed.'))

    def _pz_check_keeper(self, stage):
        # 审核取提交时的负责仓库和当前库管名单，管理员也必须在名单中。
        self._pz_lock()
        if self.pz_stage != stage or stage not in ('dispatch', 'receive'):
            raise ValidationError(_('The transfer is not awaiting this approval.'))
        warehouse = self.pz_source_wh_id if stage == 'dispatch' else self.pz_target_wh_id
        if not warehouse or self.env.user not in warehouse.pz_keeper_ids:
            raise AccessError(_('Only a configured keeper of the responsible warehouse can approve this transfer.'))

    @api.model_create_multi
    def create(self, vals_list):
        # 防止从导入及上下文伪造审批、接收关联或已完成状态。
        generated = self.env.context.get('_pz_new_receipt') is _FLOW
        if not generated:
            if any('default_' + key in self.env.context for key in _AUDIT) or any(
                    _AUDIT.intersection(vals) for vals in vals_list):
                raise AccessError(_('Transfer approval fields are managed by the system.'))
        pickings = super().create(vals_list)
        for p in pickings._pz_internal():
            if not generated and p.picking_type_id.sequence_code == 'DBIN':
                raise AccessError(_('Transfer receipts can only be generated by dispatch.'))
            if p.state == 'done':
                raise AccessError(_('Use the internal transfer approval buttons.'))
        return pickings

    def write(self, vals):
        # 审批信息仅允许流程写入，已提交的单据只允许发出库管调整需求。
        for p in self:
            if p._pz_authorized():
                continue
            if _AUDIT.intersection(vals):
                raise AccessError(_('Transfer approval fields are managed by the system.'))
            if 'picking_type_id' in vals and self.env['stock.picking.type'].browse(
                    vals['picking_type_id']).sequence_code == 'DBIN':
                raise AccessError(_('Transfer receipts can only be generated by dispatch.'))
            if p.picking_type_code == 'internal' and (
                    vals.get('state') == 'done' or ('picking_type_id' in vals and
                    self.env['stock.picking.type'].browse(vals['picking_type_id']).code != 'internal')):
                raise AccessError(_('Use the internal transfer approval buttons.'))
            if p.pz_stage and set(vals) - {'move_ids', 'move_ids_without_package', 'message_follower_ids',
                                          'message_main_attachment_id', 'activity_ids'}:
                raise AccessError(_('Submitted transfers are locked.'))
            if p.pz_stage and {'move_ids', 'move_ids_without_package'}.intersection(vals):
                p._pz_check_keeper('dispatch')
                for key in ('move_ids', 'move_ids_without_package'):
                    for command in vals.get(key, []):
                        if command[0] != 1 or set(command[2]) != {'product_uom_qty'} or command[1] not in p.move_ids.ids:
                            raise AccessError(_('Only the requested quantity can be changed before dispatch.'))
        return super().write(vals)

    def unlink(self):
        # 已提交和在途的单据保留审计链。
        if self.filtered('pz_stage'):
            raise AccessError(_('Submitted transfers are locked.'))
        return super().unlink()

    def button_validate(self):
        # 原生列表、条码和直接调用均不能绕过内部审批。
        if any(not p._pz_authorized() for p in self._pz_internal()):
            raise AccessError(_('Use the internal transfer approval buttons.'))
        return super().button_validate()

    def action_cancel(self):
        # 跨仓发出前可从任一端同步取消；已发出只能使用带原因的退回流程。
        if not self.filtered('pz_stage'):
            return super().action_cancel()
        handled = self.browse()
        for item in self.sorted('id'):
            if item in handled:
                continue
            if not item.pz_stage:
                super(Picking, item).action_cancel()
                continue
            if item.pz_stage not in ('dispatch', 'waiting'):
                raise AccessError(_('Submitted transfers are locked.'))
            sent, receipt = item._pz_pair('dispatch', 'waiting')
            sent._pz_check_canceller()
            receipt._pz_cancel_leg()
            sent._pz_cancel_leg()
            handled |= sent | receipt
        return True

    def _pz_cancel_leg(self):
        # 先取消下游，避免原生级联使另一端跳过审核状态处理。
        p = self._pz_processing()
        super(Picking, p).action_cancel()
        p.write({'pz_stage': 'cancelled'})

    def _pz_pair(self, dispatch_stage, receipt_stage):
        # 始终先锁发出单，再锁接收单和退回单，接收、撤销和退回相互排斥。
        self.ensure_one()
        sent = self.pz_dispatch_id or self.pz_original_id or self
        sent._pz_lock(allow_done=True)
        receipt = sent.pz_receipt_id
        if (not receipt or sent.pz_stage != dispatch_stage or sent.company_id != self.company_id
                or self not in (sent | receipt | sent.pz_return_id)):
            raise ValidationError(_('The linked transfers are no longer in the required state.'))
        receipt._pz_lock()
        if receipt.pz_stage != receipt_stage or receipt.pz_dispatch_id != sent:
            raise ValidationError(_('The linked transfers are no longer in the required state.'))
        if dispatch_stage == 'returning':
            back = sent.pz_return_id
            if not back or back.pz_original_id != sent or back.pz_stage != 'back':
                raise ValidationError(_('The linked transfers are no longer in the required state.'))
            back._pz_lock()
        return sent, receipt

    def _pz_check_canceller(self):
        # 申请人和当前发出库管可发起，接收库管身份本身不授予取消权限。
        if self.env.user != self.pz_requested_by and self.env.user not in self.pz_source_wh_id.pz_keeper_ids:
            raise AccessError(_('Only the applicant or a source warehouse keeper can request cancellation.'))

    def _pz_check_moves(self):
        # 在确认可能合并移动之前核验正数需求、路线、计量单位及累计可退量。
        moves = self.move_ids.filtered(lambda m: m.state != 'cancel')
        if not moves or self.location_id == self.location_dest_id:
            raise ValidationError(_('Add products and select different source and destination locations.'))
        returned = defaultdict(float)
        for move in moves:
            if (move.location_id != self.location_id or move.location_dest_id != self.location_dest_id
                    or move.company_id != self.company_id or move.state == 'done'
                    or move.product_uom.category_id != move.product_id.uom_id.category_id
                    or float_compare(move.product_qty, 0, precision_rounding=move.product_id.uom_id.rounding) <= 0):
                raise ValidationError(_('Check the transfer locations and enter a positive demand for every product.'))
            if self.return_id:
                origin = move.origin_returned_move_id
                if (not origin or origin.picking_id != self.return_id or origin.state != 'done'
                        or origin.product_id != move.product_id):
                    raise ValidationError(_('Return materials against the original issue.'))
                returned[origin] += move.product_qty
        for origin, qty in returned.items():
            self.env.cr.execute('SELECT id FROM stock_move WHERE id = %s FOR UPDATE', [origin.id])
            previous = origin.returned_move_ids.filtered(
                lambda m: m.picking_id != self and m.state != 'cancel' and (
                    m.state == 'done' or m.picking_id.pz_stage))
            if float_compare(qty + sum(previous.mapped('product_qty')), origin.product_qty,
                             precision_rounding=origin.product_id.uom_id.rounding) > 0:
                raise ValidationError(_('Returned quantity exceeds the original material issue.'))
        return moves

    def _pz_reserve(self):
        # 使用原生预留结果按基本单位合并缺货项；任何不足均由外层事务整单回滚。
        moves = self._pz_check_moves()
        # 锁定来源商品的库存行，复核已录入明细的实际可用量，防止手填预留超过在手。
        if not self.location_id.should_bypass_reservation():
            quants = self.env['stock.quant']._get_quants_by_products_locations(moves.product_id, self.location_id)
            ids = sorted({q.id for records in quants.values() for q in records})
            if ids:
                self.env['stock.quant'].flush_model(['quantity', 'reserved_quantity'])
                self.env.cr.execute(
                    'SELECT id FROM stock_quant WHERE id IN %s ORDER BY id FOR NO KEY UPDATE', [tuple(ids)])
                self.env['stock.quant'].browse(ids).invalidate_recordset(['quantity', 'reserved_quantity'])
        if self.pz_is_issue:
            self._check_issue_origin()
        if any(m.state == 'draft' for m in moves):
            moves._action_confirm(merge=False)
        moves._action_assign()
        if self.pz_is_issue and self.return_id and not self.pz_stage:
            moves._pz_return_bins()
        totals = defaultdict(lambda: [0.0, 0.0])
        for move in moves:
            demand, reserved = totals[move.product_id]
            totals[move.product_id] = [demand + move.product_qty, reserved + sum(
                move.move_line_ids.mapped('quantity_product_uom'))]
        shortages = []
        for product, (demand, reserved) in totals.items():
            if float_compare(demand, reserved, precision_rounding=product.uom_id.rounding) > 0:
                shortages.append(_('%(product)s: requested %(need)s, available %(free)s, short %(missing)s %(unit)s',
                                   product=product.display_name, need=demand, free=reserved,
                                   missing=round(demand - reserved, 6), unit=product.uom_id.display_name))
        if shortages:
            raise ValidationError(_('Insufficient stock in %(location)s:\n%(details)s',
                                    location=self.location_id.display_name, details='\n'.join(shortages)))
        for move in moves:
            if float_compare(move.quantity, move.product_uom_qty, precision_rounding=move.product_uom.rounding):
                raise ValidationError(_('The processed quantity must equal the requested quantity.'))
        if moves.move_line_ids != self.move_line_ids:
            raise ValidationError(_('Detailed operations must follow the transfer route.'))
        for line in self.move_line_ids:
            if not line.move_id._should_bypass_reservation() and line.move_id._get_available_quantity(
                    line.location_id, lot_id=line.lot_id, package_id=line.package_id, owner_id=line.owner_id,
                    strict=True, allow_negative=True) < -line.product_id.uom_id.rounding / 2:
                raise ValidationError(_('Insufficient stock for %(product)s in %(location)s.',
                                        product=line.product_id.display_name, location=line.location_id.display_name))
            if (line.move_id not in moves or line.product_id != line.move_id.product_id
                    or line.quantity <= 0 or line.picking_id != self
                    or not line.location_id.parent_path.startswith(self.location_id.parent_path)
                    or not line.location_dest_id.parent_path.startswith(self.location_dest_id.parent_path)
                    or line.location_id.warehouse_id != self.location_id.warehouse_id
                    or line.location_dest_id.warehouse_id != self.location_dest_id.warehouse_id):
                raise ValidationError(_('Detailed operations must follow the transfer route.'))
        self._sanity_check()
        return moves

    def _pz_finish(self):
        # 只完成本单且不创建欠单，保留原生跟踪、计价、领用分摊和数量校验。
        moves = self.move_ids.filtered(lambda m: m.state != 'cancel')
        moves.move_line_ids.picked = True
        moves.picked = True
        self.with_context(cancel_backorder=True)._action_done()
        if self.state != 'done':
            raise ValidationError(_('The transfer could not be completed in full.'))

    def action_pz_submit(self):
        # 提交时检查全部预留，只有同仓实际库位之间的移动直接完成。
        self._pz_lock()
        if self.pz_stage:
            raise ValidationError(_('This transfer has already been submitted.'))
        source, target = self._pz_route()
        p = self._pz_processing()
        p._pz_reserve()
        same = source == target
        p.write({'pz_requested_by': self.env.uid, 'pz_requested_at': fields.Datetime.now(),
                 'pz_source_wh_id': source.id, 'pz_target_wh_id': target.id, 'pz_reject_reason': False,
                 'pz_stage': 'done' if same else ('dispatch' if source else 'receive')})
        if same:
            p._pz_finish()
        elif source and target:
            destination = p.location_dest_id
            transit = p.company_id.internal_transit_location_id
            if not transit.active or transit.usage != 'transit' or transit.company_id != p.company_id:
                raise ValidationError(_('Configure an active company transit location.'))
            p.location_dest_id = transit
            p.move_line_ids.write({'location_dest_id': transit.id})
            p._pz_create_leg(target, destination)
        return True

    def _pz_create_leg(self, warehouse, destination, returning=False):
        # DBIN 为该仓专用接收作业。下游移动保留一对一来源，草稿阶段不占用其他在途货物。
        operation = self.env['stock.picking.type'].search([
            ('company_id', '=', self.company_id.id), ('warehouse_id', '=', warehouse.id),
            ('code', '=', 'internal'), ('sequence_code', '=', 'DBIN'),
            ('default_location_src_id', '=', self.location_dest_id.id),
            ('default_location_dest_id', '=', warehouse.lot_stock_id.id),
        ], limit=2)
        if len(operation) != 1 or destination.warehouse_id != warehouse:
            raise ValidationError(_('Configure one DBIN receipt operation for %(wh)s.', wh=warehouse.display_name))
        vals = {
            'picking_type_id': operation.id, 'location_id': self.location_dest_id.id,
            'location_dest_id': destination.id, 'origin': self.name, 'user_id': False,
            'pz_requested_by': self.pz_requested_by.id, 'pz_requested_at': self.pz_requested_at,
            'pz_source_wh_id': self.pz_source_wh_id.id, 'pz_target_wh_id': warehouse.id,
            'pz_stage': 'back' if returning else 'waiting',
        }
        if returning:
            vals.update(pz_original_id=self.id, pz_cancel_by=self.env.uid, pz_cancel_reason=self.pz_cancel_reason,
                        pz_sent_by=self.pz_sent_by.id, pz_sent_at=self.pz_sent_at)
        else:
            vals['pz_dispatch_id'] = self.id
        leg = self.env['stock.picking'].with_context(
            clean_context(self.env.context), _pz_new_receipt=_FLOW).create(vals)
        leg = leg.with_context(_pz_new_receipt=None)._pz_processing()
        leg.env['stock.move'].create([{
            'name': m.name, 'product_id': m.product_id.id, 'product_uom': m.product_uom.id,
            'product_uom_qty': m.product_uom_qty, 'move_orig_ids': [(4, m.id)], 'picking_id': leg.id,
            'company_id': leg.company_id.id, 'location_id': leg.location_id.id,
            'location_dest_id': destination.id,
        } for m in self.move_ids if m.state != 'cancel'])
        return leg

    def _pz_sync_receipt(self):
        # 逐原移动同步需求，同一产品拆行时不按产品合并。
        receipt = self.pz_receipt_id
        if not receipt:
            return
        if receipt.pz_stage != 'waiting':
            raise ValidationError(_('The linked transfers are no longer in the required state.'))
        for move in receipt._pz_processing().move_ids:
            origin = move.move_orig_ids
            if len(origin) != 1 or origin.picking_id != self or move.state != 'draft':
                raise ValidationError(_('Receipt must match the dispatched products and quantities exactly.'))
            if move.product_uom_qty != origin.product_uom_qty:
                move.product_uom_qty = origin.product_uom_qty

    def action_pz_dispatch(self):
        # 只在发出审核时实际扣库，再激活提交时生成的接收单。
        self._pz_check_keeper('dispatch')
        source, target = self._pz_route()
        if source != self.pz_source_wh_id or target != self.pz_target_wh_id:
            raise ValidationError(_('The warehouse route has changed. Reject and resubmit the transfer.'))
        p = self._pz_processing()
        if target:
            self._pz_pair('dispatch', 'waiting')
            p._pz_sync_receipt()
        p._pz_reserve()
        p._pz_finish()
        values = {'pz_sent_by': self.env.uid, 'pz_sent_at': fields.Datetime.now()}
        p.write(dict(values, pz_stage='transit' if target else 'done'))
        if target:
            receipt = p.pz_receipt_id._pz_processing()
            receipt.write(dict(values, pz_stage='receive'))
            receipt._pz_match_dispatch(p)
        return True

    def _pz_match_dispatch(self, sent):
        # 接收和退回都按实际发出的每行、单位、数量全额预留。
        moves = self._pz_reserve()
        originals = sent.move_ids.filtered(lambda m: m.state == 'done')
        if (len(moves) != len(originals) or moves.move_orig_ids != originals or any(
                len(m.move_orig_ids) != 1 or m.product_id != m.move_orig_ids.product_id
                or m.product_uom != m.move_orig_ids.product_uom or float_compare(
                    m.quantity, m.move_orig_ids.quantity, precision_rounding=m.product_uom.rounding)
                for m in moves)):
            raise ValidationError(_('Receipt must match the dispatched products and quantities exactly.'))

    def action_pz_receive(self):
        # 跨仓先锁发出单，普通虚拟入库继续按原有接收规则处理。
        self.ensure_one()
        if self.pz_dispatch_id:
            self._pz_pair('transit', 'receive')
        self._pz_check_keeper('receive')
        source, target = self._pz_route()
        if source or target != self.pz_target_wh_id:
            raise ValidationError(_('Cannot determine the responsible warehouse.'))
        p = self._pz_processing()
        sent = p.pz_dispatch_id
        if sent:
            p._pz_match_dispatch(sent)
        else:
            p._pz_reserve()
        p._pz_finish()
        values = {'pz_stage': 'done', 'pz_received_by': self.env.uid, 'pz_received_at': fields.Datetime.now()}
        p.write(values)
        if sent:
            sent._pz_processing().write(values)
        return True

    def action_pz_request_return(self):
        # 弹窗只采集原因，最终提交时再次核对两单状态和权限。
        sent, receipt = self._pz_pair('transit', 'receive')
        sent._pz_check_canceller()
        return {'type': 'ir.actions.act_window', 'res_model': 'pz.transit.cancellation',
                'view_mode': 'form', 'target': 'new', 'context': {'default_picking_id': sent.id}}

    def _pz_request_return(self, reason):
        # 暂停原接收单但保留在途预留；退回确认前不发生任何实物移动。
        sent, receipt = self._pz_pair('transit', 'receive')
        sent._pz_check_canceller()
        if not (reason or '').strip():
            raise ValidationError(_('Enter a cancellation reason.'))
        values = {'pz_cancel_by': self.env.uid, 'pz_cancel_reason': reason.strip()}
        sent = sent._pz_processing()
        sent.write(dict(values, pz_stage='returning'))
        back = sent._pz_create_leg(sent.pz_source_wh_id, sent.location_id, returning=True)
        sent.pz_return_id = back
        receipt._pz_processing().write(dict(values, pz_stage='held', pz_return_id=back.id))

    def action_pz_withdraw_return(self):
        # 只允许本次取消申请人撤销，恢复原接收单和原预留，保留已作废的退回单。
        sent, receipt = self._pz_pair('returning', 'held')
        if sent.pz_cancel_by != self.env.user:
            raise AccessError(_('Only the cancellation requester can withdraw this request.'))
        sent.pz_return_id._pz_cancel_leg()
        values = {'pz_return_id': False, 'pz_cancel_by': False, 'pz_cancel_reason': False}
        sent._pz_processing().write(dict(values, pz_stage='transit'))
        receipt._pz_processing().write(dict(values, pz_stage='receive'))
        return True

    def action_pz_confirm_return(self):
        # 只有原发出仓库管确认实收才能恢复库存。先释放原接收预留，同事务完成退回。
        self.ensure_one()
        sent, receipt = self._pz_pair('returning', 'held')
        if self != sent.pz_return_id or self.env.user not in sent.pz_source_wh_id.pz_keeper_ids:
            raise AccessError(_('Only a configured keeper of the responsible warehouse can approve this transfer.'))
        if self.location_id != sent.location_dest_id or self.location_dest_id != sent.location_id:
            raise ValidationError(_('Detailed operations must follow the transfer route.'))
        receipt._pz_cancel_leg()
        back = self._pz_processing()
        back._pz_match_dispatch(sent)
        back._pz_finish()
        values = {'pz_stage': 'returned', 'pz_received_by': self.env.uid, 'pz_received_at': fields.Datetime.now()}
        back.write(values)
        sent._pz_processing().write(values)
        return True

    def action_pz_reject(self):
        # 只允许当前审核人驳回尚未发生实物流转的申请。
        self._pz_check_keeper(self.pz_stage)
        if self.pz_dispatch_id:
            raise ValidationError(_('Dispatched goods cannot be rejected or cancelled.'))
        return {'type': 'ir.actions.act_window', 'res_model': 'pz.transfer.rejection',
                'view_mode': 'form', 'target': 'new', 'context': {'default_picking_id': self.id}}


class Rejection(models.TransientModel):
    _name = 'pz.transfer.rejection'
    _description = 'Transfer Rejection'

    picking_id = fields.Many2one('stock.picking', string='Transfer', required=True, readonly=True)
    reason = fields.Text(string='Rejection Reason', required=True)

    def action_reject(self):
        # 二次确认时重查权限，释放全部预留并恢复原单草稿，保留驳回原因。
        self.ensure_one()
        self.check_access_rights('read')
        self.check_access_rule('read')
        if not (self.reason or '').strip():
            raise ValidationError(_('Enter a rejection reason.'))
        self.picking_id.action_pz_reject()
        p = self.picking_id._pz_processing()
        moves = p.move_ids.filtered(lambda m: m.state != 'cancel')
        if p.pz_receipt_id:
            # 驳回保留已取消单对原单的引用，释放当前关联供重新提交使用。
            sent, receipt = p._pz_pair('dispatch', 'waiting')
            receipt._pz_cancel_leg()
            receipt._pz_processing().write({'pz_original_id': p.id, 'pz_dispatch_id': False,
                                            'pz_reject_reason': self.reason.strip()})
            p.location_dest_id = receipt.location_dest_id
        moves.move_line_ids.picked = False
        moves.picked = False
        moves._do_unreserve()
        moves.write({'state': 'draft', 'reservation_date': False})
        p.write({'pz_stage': False, 'pz_reject_reason': self.reason.strip()})
        return {'type': 'ir.actions.act_window_close'}


class TransitCancellation(models.TransientModel):
    _name = 'pz.transit.cancellation'
    _description = 'Transit Cancellation'

    picking_id = fields.Many2one('stock.picking', string='Dispatch Transfer', required=True, readonly=True)
    reason = fields.Text(string='Cancellation Reason', required=True)

    def action_request(self):
        # 防止通过直接调用其他用户的向导发起退回。
        self.ensure_one()
        self.check_access_rights('read')
        self.check_access_rule('read')
        self.picking_id._pz_request_return(self.reason)
        return {'type': 'ir.actions.act_window_close'}
