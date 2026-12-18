from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import float_compare


_PASS = object()


def _blocked():
    # 待分摊仅标记收货流程，不允许产生实际库存增减。
    raise ValidationError(_('Stock awaiting allocation cannot be reserved, transferred or issued.'))


class Location(models.Model):
    _inherit = 'stock.location'

    pz_hold = fields.Boolean(string='Awaiting Allocation', copy=False, readonly=True)

    @api.model
    def _setup_container_locations(self):
        # 安装和升级时为两仓建立平级内部库位，独立于正式库存的子树。
        for wh in self.env['stock.warehouse'].search([('code', 'in', ['MD', 'GC'])]):
            loc = self.with_context(active_test=False).search([
                ('location_id', '=', wh.view_location_id.id), ('pz_hold', '=', True)])
            if not loc:
                loc = self.with_context(lang='en_US').create({
                    'name': 'Awaiting Allocation', 'location_id': wh.view_location_id.id,
                    'usage': 'internal', 'company_id': wh.company_id.id, 'pz_hold': True,
                })
            loc.ensure_one()
            loc.update_field_translations('name', {
                'en_US': 'Awaiting Allocation', 'zh_CN': '待分摊',
                'pt_AO': 'A aguardar repartição', 'pt_PT': 'A aguardar repartição',
            })

    def write(self, vals):
        # 避免把隔离库位改成正式库存的子节点。
        if 'pz_hold' in vals or (self.filtered('pz_hold') and
                                 {'location_id', 'usage', 'company_id', 'active'} & vals.keys()):
            _blocked()
        return super().write(vals)


class Warehouse(models.Model):
    _inherit = 'stock.warehouse'

    def _pz_hold_location(self):
        # 校验直属关系和唯一性，不依赖展示名称。
        self.ensure_one()
        loc = self.env['stock.location'].search([
            ('location_id', '=', self.view_location_id.id), ('company_id', '=', self.company_id.id),
            ('usage', '=', 'internal'), ('pz_hold', '=', True)])
        if len(loc) != 1:
            raise ValidationError(_('Check the warehouse allocation location.'))
        return loc


class Picking(models.Model):
    _inherit = 'stock.picking'

    pz_release_id = fields.Many2one('stock.picking', string='Release Transfer', copy=False, readonly=True)

    pz_waiting_receipt = fields.Boolean(related='location_dest_id.pz_hold', string='Awaiting Allocation')
    pz_arrival_at = fields.Datetime(string='Physical Arrival', copy=False, readonly=True)
    pz_arrival_by = fields.Many2one('res.users', string='Arrival Confirmed By', copy=False, readonly=True)

    def _pz_check_arrival_lock(self):
        # 只允许本次整柜放行流程变更已确认的明细，普通仓库操作不受影响。
        if self.env.context.get('_pz_release') is not _PASS and self.filtered('pz_arrival_at'):
            raise ValidationError(_('Physical arrival is confirmed. Complete the allocation to receive this stock.'))

    @api.model_create_multi
    def create(self, vals_list):
        # 到货人和时间只能从业务按钮产生，禁止导入伪造状态。
        for field in ('pz_release_id', 'pz_arrival_at', 'pz_arrival_by'):
            if self.env.context.get('default_' + field) or any(v.get(field) for v in vals_list):
                _blocked()
        return super().create(vals_list)

    def write(self, vals):
        # 保护已完成收货路线与放行关联，货柜号由采购单维护。
        if {'pz_release_id', 'pz_arrival_at', 'pz_arrival_by'} & vals.keys():
            _blocked()
        if {'location_id', 'location_dest_id', 'container_number', 'picking_type_id',
                'move_ids', 'move_ids_without_package', 'move_line_ids', 'state'} & vals.keys():
            self._pz_check_arrival_lock()
        if {'location_dest_id', 'container_number', 'picking_type_id'} & vals.keys():
            for p in self.filtered(lambda p: p.location_dest_id.pz_hold):
                if p.state == 'done' or ('container_number' in vals and
                                         vals['container_number'] != p.purchase_id.container_number):
                    _blocked()
        return super().write(vals)

    def _pz_full_receipt(self):
        # 按订单行基本单位对账，不能通过缩小需求、取消单行或只勾选部分明细绕过。
        self.ensure_one()
        order = self.purchase_id
        batch = order.pz_batch_id
        wh = order.picking_type_id.warehouse_id
        moves = self.move_ids.filtered(lambda m: m.state != 'cancel' and m.product_id.type == 'product')
        if (not batch or not batch.open_number or order.state not in ('purchase', 'done')
                or order.picking_ids._pz_purchase_receipts().filtered(lambda p: p.state != 'cancel') != self
                or self.container_number != order.container_number or self.picking_type_id != order.picking_type_id
                or self.location_dest_id != wh._pz_hold_location() or not moves
                or moves.purchase_line_id.order_id != order):
            raise ValidationError(_('Check the container, purchase order and receipt location.'))
        for line in order.order_line.filtered(lambda l: l.product_id.type == 'product'):
            items = moves.filtered(lambda m: m.purchase_line_id == line)
            qty = line.product_uom._compute_quantity(line.product_qty, line.product_id.uom_id)
            if (not items or float_compare(sum(items.mapped('product_qty')), qty,
                                           precision_rounding=line.product_id.uom_id.rounding)):
                raise ValidationError(_('Receive every container order line in full.'))
        for move in moves:
            if (not move.purchase_line_id or move.product_id != move.purchase_line_id.product_id
                    or move.location_dest_id != self.location_dest_id or move.location_id.usage != 'supplier'
                    or move.product_id.cost_method not in ('fifo', 'average')
                    or move.product_id.valuation != 'real_time'
                    or float_compare(move.quantity, move.product_uom_qty, precision_rounding=move.product_uom.rounding)
                    or any(ml.location_dest_id != self.location_dest_id or ml.owner_id or
                           ml.location_id.usage != 'supplier' for ml in move.move_line_ids)):
                raise ValidationError(_('Receive every container order line in full.'))

    def button_validate(self):
        # 带柜验证只记录实物到货，保留原收货单及其批号、包装，等待会计放行。
        receipts = self._pz_purchase_receipts().filtered(lambda p: p.purchase_id.pz_batch_id and p.state != 'done')
        if not receipts:
            return super().button_validate()
        receipts.check_access_rights('write')
        receipts.check_access_rule('write')
        if not self.env.user.has_group('stock.group_stock_user'):
            _blocked()
        receipts._pz_check_arrival_lock()
        for p in receipts:
            batch = p.purchase_id.pz_batch_id
            batch._touch()
            if batch.frozen or p.state != 'assigned':
                raise ValidationError(_('Check the container, purchase order and receipt location.'))
            p._pz_full_receipt()
            p._sanity_check()
            p.move_line_ids.filtered(lambda line: not line.pz_storage_id).pz_storage_id = p.picking_type_id.warehouse_id.lot_stock_id
            p.move_line_ids._pz_check_storage()
            p.move_ids.filtered(lambda m: m.state != 'cancel').picked = True
            super(Picking, p).write({'pz_arrival_at': fields.Datetime.now(), 'pz_arrival_by': self.env.uid})
        others = self - receipts
        return super(Picking, others).button_validate() if others else True

    def _pz_release_receipt(self):
        # 放行时表头归主库位，逐行落到库管确认的实际货位，再走原生收货计价。
        self.ensure_one()
        self._pz_full_receipt()
        if not self.pz_arrival_at or self.state != 'assigned':
            raise ValidationError(_('Receive all purchase orders for this container in full first.'))
        p = self.with_context(_pz_release=_PASS)
        p.move_line_ids._pz_check_storage()
        dest = p.picking_type_id.warehouse_id.lot_stock_id
        p.location_dest_id = dest
        moves = p.move_ids.filtered(lambda m: m.state != 'cancel')
        moves.location_dest_id = dest
        for line in moves.move_line_ids:
            line.location_dest_id = line.pz_storage_id or dest
        super(Picking, p).button_validate()
        if p.state != 'done':
            raise ValidationError(_('Receive every container order line in full.'))


class Move(models.Model):
    _inherit = 'stock.move'

    def _action_done(self, cancel_backorder=False):
        # 通过采购来源识别改道、拆单和反向移动，整张收货单在同一事务一次完成。
        todo = self.filtered(lambda m: m.state not in ('done', 'cancel'))
        if (todo.origin_returned_move_id.purchase_line_id.order_id.pz_batch_id
                or todo.picking_id.return_id.purchase_id.pz_batch_id):
            raise ValidationError(_('Returns are not allowed for container purchases.'))
        if self.env.context.get('_pz_release') is not _PASS and todo.location_id.filtered('pz_hold'):
            _blocked()
        receipts = todo.filtered(lambda m: m.purchase_line_id.order_id.pz_batch_id)
        if receipts and self.env.context.get('_pz_release') is not _PASS:
            raise ValidationError(_('Physical arrival is confirmed. Complete the allocation to receive this stock.'))
        if todo.filtered(lambda m: (m.location_dest_id.pz_hold or m.move_line_ids.location_dest_id.filtered('pz_hold'))
                         and m not in receipts):
            _blocked()
        return super()._action_done(cancel_backorder=cancel_backorder)

    @api.model_create_multi
    def create(self, vals_list):
        # 到货确认后不得追加未核实的移动。
        moves = super().create(vals_list)
        moves.picking_id._pz_check_arrival_lock()
        return moves

    def write(self, vals):
        # 同时核对改绑前后收货单，保留非数量的采购改价逻辑。
        if {'picking_id', 'product_id', 'product_uom', 'product_uom_qty', 'quantity', 'state',
                'location_id', 'location_dest_id', 'purchase_line_id', 'picked', 'move_line_ids'} & vals.keys():
            self.picking_id._pz_check_arrival_lock()
            if vals.get('picking_id'):
                self.env['stock.picking'].browse(vals['picking_id'])._pz_check_arrival_lock()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _pz_keep_arrival(self):
        # 防止通过删除移动拆分已经确认的实收数量。
        self.picking_id._pz_check_arrival_lock()


class MoveLine(models.Model):
    _inherit = 'stock.move.line'

    def _pz_check_arrival_lines(self):
        # 详细操作也必须遵守收货单锁定。
        (self.picking_id | self.move_id.picking_id)._pz_check_arrival_lock()

    @api.model_create_multi
    def create(self, vals_list):
        # 禁止通过新增批次行改变实收商品。
        lines = super().create(vals_list)
        lines._pz_check_arrival_lines()
        return lines

    def write(self, vals):
        # 验证移动改绑前后两侧，防止通过明细直接改变实收数量和跟踪信息。
        if {'move_id', 'picking_id', 'product_id', 'product_uom_id', 'quantity', 'quantity_product_uom',
                'lot_id', 'lot_name', 'package_id', 'result_package_id', 'picked', 'location_id',
                'location_dest_id', 'owner_id', 'state', 'pz_storage_id'} & vals.keys():
            self._pz_check_arrival_lines()
            result = super().write(vals)
            self._pz_check_arrival_lines()
            return result
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _pz_keep_arrival(self):
        # 已确认的批次明细不能删除。
        self._pz_check_arrival_lines()


class Quant(models.Model):
    _inherit = 'stock.quant'

    def _get_gather_domain(self, product_id, location_id, lot_id=None, package_id=None, owner_id=None, strict=False):
        # 上级库位自动预留时排除待分摊，保留精确的库存查询。
        domain = super()._get_gather_domain(product_id, location_id, lot_id, package_id, owner_id, strict)
        if not strict and self.env.context.get('_pz_release') is not _PASS:
            domain.append(('location_id.pz_hold', '=', False))
        return domain

    @api.model
    def _update_available_quantity(self, product_id, location_id, quantity=False, reserved_quantity=False,
                                   lot_id=None, package_id=None, owner_id=None, in_date=None):
        # 库存最终边界禁止手工预留、销售、领用和盘点直接扣用待分摊库存。
        if location_id.pz_hold:
            _blocked()
        return super()._update_available_quantity(product_id, location_id, quantity, reserved_quantity,
                                                  lot_id, package_id, owner_id, in_date)


class ReturnPicking(models.TransientModel):
    _inherit = 'stock.return.picking'

    def _create_returns(self):
        # 放行前后均禁止原采购单退货，普通收货保持不变。
        if self.picking_id.purchase_id.pz_batch_id:
            raise ValidationError(_('Returns are not allowed for container purchases.'))
        return super()._create_returns()
