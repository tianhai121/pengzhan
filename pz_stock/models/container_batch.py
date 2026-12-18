import re
from collections import Counter

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


_RELEASE = object()


def _number(value):
    # 同一公司的柜号不区分大小写，禁止把多个柜号填进一张单。
    number = (value or '').strip().upper()
    if number and not re.fullmatch(r'[\w.-]+', number):
        raise ValidationError(_('Enter one container number without spaces or separators.'))
    return number or False


class ContainerBatch(models.Model):
    _name = 'pz.container.batch'
    _description = 'Container Batch'
    _check_company_auto = True

    name = fields.Char(required=True)
    company_id = fields.Many2one('res.company', required=True)
    open_number = fields.Char()
    released_by = fields.Many2one('res.users')
    released_at = fields.Datetime()
    frozen = fields.Boolean()
    revision = fields.Integer()
    _sql_constraints = [
        ('open_number_unique', 'unique(company_id, open_number)',
         'This container already has an open batch. Reload the document.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        # 禁止客户端伪造批次，只有下方私有方法能通过父类建立记录。
        raise AccessError(_('Container batches are managed by the system.'))

    def write(self, vals):
        # 放行状态和审计字段只能由本模型的受控流程写入。
        raise AccessError(_('Container batches are managed by the system.'))

    @api.model
    def _attach(self, company, number):
        # 以公司和未放行柜号唯一归集，放行后新单另起一批。
        number = _number(number)
        if not number:
            return self.browse()
        if company not in self.env.companies:
            raise AccessError(_('Switch to the document company first.'))
        batch = self.search([('company_id', '=', company.id), ('open_number', '=', number)])
        if not batch:
            batch = super(ContainerBatch, self.with_context(
                {}, allowed_company_ids=self.env.companies.ids)).create({
                'name': number, 'company_id': company.id, 'open_number': number,
            }).with_env(self.env)
        batch._touch()
        return batch

    def _touch(self):
        # 更新同一行使并发收货、补录费用、验证和放行串行执行，陈旧快照不能同时提交。
        for batch in self.sorted('id'):
            if batch.company_id not in self.env.companies or not batch.open_number:
                raise ValidationError(_('The container is released or outside the active companies.'))
            super(ContainerBatch, batch).write({'revision': batch.revision + 1})

    def _receipts(self, ready=True):
        # 全柜采购单逐单收齐，草稿和未完成单不能被静默漏掉。
        self.ensure_one()
        orders = self.env['purchase.order'].search([
            ('pz_batch_id', '=', self.id), ('state', '!=', 'cancel')])
        receipts = orders.picking_ids._pz_purchase_receipts().filtered(lambda p: p.state != 'cancel')
        if ready and (not orders or len(receipts) != len(orders)
                      or any(o.state not in ('purchase', 'done') for o in orders)
                      or receipts.purchase_id != orders or any(
                          p.state != 'assigned' or not p.pz_arrival_at or not p.location_dest_id.pz_hold for p in receipts)):
            raise ValidationError(_('Receive all purchase orders for this container in full first.'))
        return receipts.filtered('pz_arrival_at')

    def _freeze(self):
        # 第一张分摊确认后不再增加收货，费用仍可继续按实际账单登记。
        self._touch()
        super().write({'frozen': True})

    def _release(self):
        # 核实全部实际账单，包括草稿；检查完成后按原仓、原批次、原包装一并转入。
        self.ensure_one()
        self._touch()
        receipts = self._receipts()
        bills = self.env['account.move'].search([
            ('pz_batch_id', '=', self.id), ('state', '!=', 'cancel')])
        if not bills or not self.frozen:
            raise ValidationError(_('Validate actual landed costs before releasing the container.'))
        for bill in bills:
            costs = bill.landed_costs_ids.filtered(lambda c: c.state != 'cancel')
            if (bill.state != 'posted' or len(costs) != 1 or costs.state != 'draft'
                    or not costs.pz_confirmed or costs.picking_ids != receipts):
                raise ValidationError(_('Post and allocate every expense bill for this container first.'))
            costs._pz_check_actual()
        for receipt in receipts:
            receipt._pz_release_receipt()
        bills.landed_costs_ids.filtered(lambda c: c.state == 'draft')._pz_post_confirmed()
        super().write({'open_number': False, 'released_by': self.env.uid, 'released_at': fields.Datetime.now()})


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    pz_batch_id = fields.Many2one('pz.container.batch', readonly=True, copy=False, index=True, check_company=True)

    @api.model_create_multi
    def create(self, vals_list):
        # 先按采购单实际公司和商品归集，纯消耗品单继续使用既有备注字段。
        orders = super().create([dict(vals, pz_batch_id=False) for vals in vals_list])
        orders._pz_bind_container()
        return orders

    def _pz_bind_container(self):
        # 支持新建后补货柜号，以及确认前后更正尚未收货的订单。
        for order in self:
            tracked = order.container_number and any(p.type == 'product' for p in order.order_line.product_id)
            number = _number(order.container_number) if tracked else False
            if order.pz_batch_id.name == number and (not number or order.pz_batch_id.company_id == order.company_id):
                continue
            if order.pz_batch_id.frozen or any(p.pz_arrival_at or p.state == 'done' for p in order.picking_ids):
                raise ValidationError(_('The container cannot change after receipt or allocation.'))
            order.pz_batch_id._touch()
            batch = self.env['pz.container.batch']._attach(order.company_id, number)
            if batch.frozen:
                raise ValidationError(_('This container is already being allocated.'))
            super(PurchaseOrder, order).write({'pz_batch_id': batch.id})
            for picking in order.picking_ids._pz_purchase_receipts().filtered(
                    lambda p: p.state not in ('done', 'cancel')):
                dest = order._get_destination_location()
                picking.write({'location_dest_id': dest})
                picking.move_ids.write({'location_dest_id': dest})
                picking.move_line_ids.write({'location_dest_id': dest})

    def write(self, vals):
        # 禁止指定历史批次，正常改价和开单不触发重新归集。
        if 'pz_batch_id' in vals:
            raise AccessError(_('Container batches are managed by the system.'))
        if 'container_number' in vals and any(o.pz_batch_id and o.container_number != vals['container_number']
                                               and 'done' in o.picking_ids.mapped('state') for o in self):
            raise ValidationError(_('The container cannot change after receipt or allocation.'))
        result = super().write(vals)
        if {'container_number', 'order_line', 'company_id'} & vals.keys():
            self._pz_bind_container()
        return result

    def _create_picking(self):
        # 采购明细单独导入时在生成收货单前补齐关联。
        self._pz_bind_container()
        return super()._create_picking()

    def _get_destination_location(self):
        # 单步采购按仓切换目的库位，不改仓库标准收货路线。
        dest = super()._get_destination_location()
        if self.pz_batch_id:
            wh = self.picking_type_id.warehouse_id
            if self.pz_batch_id.frozen or dest != wh.lot_stock_id.id:
                raise ValidationError(_('Use a standard warehouse receipt for an open container.'))
            return wh._pz_hold_location().id
        return dest


class VendorBill(models.Model):
    _inherit = 'account.move'

    pz_expense_container = fields.Char(string='Expense Container', copy=False)
    pz_batch_id = fields.Many2one('pz.container.batch', readonly=True, copy=False, index=True, check_company=True)

    @api.model_create_multi
    def create(self, vals_list):
        # 费用单可以先于收货录入，普通供应商账单和预付款不自动挂柜。
        bills = super().create([dict(vals, pz_batch_id=False) for vals in vals_list])
        bills.filtered('pz_expense_container')._pz_bind_expense()
        return bills

    def _pz_bind_expense(self):
        # 只接受单柜供应商费用账单，禁止将其他公司的账单混入。
        for bill in self:
            if bill.move_type != 'in_invoice' or bill.state != 'draft':
                raise ValidationError(_('Set the expense container on a draft vendor bill.'))
            bill.pz_batch_id._touch()
            batch = self.env['pz.container.batch']._attach(bill.company_id, bill.pz_expense_container)
            super(VendorBill, bill).write({'pz_batch_id': batch.id})

    def write(self, vals):
        # 锁定已关联费用的来源和币种，避免分摊凭证与费用账单脱节。
        if 'pz_batch_id' in vals:
            raise AccessError(_('Container batches are managed by the system.'))
        binding = 'pz_expense_container' in vals or (
            {'company_id', 'move_type'} & vals.keys() and any(
                b.pz_batch_id and (vals.get('company_id', b.company_id.id) != b.company_id.id
                                   or vals.get('move_type', b.move_type) != b.move_type) for b in self))
        if binding or vals.get('state') in ('draft', 'cancel'):
            for bill in self.filtered('pz_batch_id'):
                if bill.landed_costs_ids.filtered(lambda c: c.state != 'cancel'):
                    raise ValidationError(_('Cancel the linked landed cost first.'))
                bill.pz_batch_id._touch()
        result = super().write(vals)
        if binding:
            self._pz_bind_expense()
        return result

    def _post(self, soft=True):
        # 柜号只用于有真实分摊费用行的供应商账单。
        for bill in self.filtered('pz_batch_id'):
            bill.pz_batch_id._touch()
            if not bill.invoice_line_ids.filtered('is_landed_costs_line'):
                raise ValidationError(_('Add an actual landed cost line to the expense bill.'))
        return super()._post(soft=soft)


class LandedCost(models.Model):
    _inherit = 'stock.landed.cost'

    pz_batch_id = fields.Many2one(related='vendor_bill_id.pz_batch_id', string='Container Batch')
    pz_confirmed = fields.Boolean(string='Allocation Confirmed', readonly=True, copy=False)
    pz_released_at = fields.Datetime(related='pz_batch_id.released_at', string='Released At')

    @api.model_create_multi
    def create(self, vals_list):
        # 沿用原生账单生成分摊行，只为带柜费用自动选取同批全部收货单。
        costs = super().create([dict(vals, pz_confirmed=False) for vals in vals_list])
        for cost in costs.filtered('pz_batch_id'):
            cost.pz_batch_id._touch()
            if cost.state != 'draft':
                raise ValidationError(_('Use the original expense bill and the validation action.'))
            cost.picking_ids = cost.pz_batch_id._receipts(ready=False)
        return costs

    def write(self, vals):
        # 禁止改绑已分摊单据或直接伪造完成状态。
        if 'pz_confirmed' in vals:
            raise AccessError(_('Use the original expense bill and the validation action.'))
        guarded = self.filtered(lambda c: c.pz_batch_id or c.picking_ids.location_dest_id.filtered('pz_hold'))
        if vals.get('vendor_bill_id') and self.env['account.move'].browse(vals['vendor_bill_id']).pz_batch_id:
            raise ValidationError(_('Use the original expense bill and the validation action.'))
        if guarded and (('state' in vals and vals['state'] == 'done' and
                         self.env.context.get('_pz_validate') is not _RELEASE)
                        or ('vendor_bill_id' in vals and guarded.filtered('pz_batch_id'))
                        or (guarded.filtered(lambda c: c.state == 'done') and
                            {'picking_ids', 'cost_lines', 'valuation_adjustment_lines', 'state'} & vals.keys())):
            raise ValidationError(_('Use the original expense bill and the validation action.'))
        return super().write(vals)

    def _pz_check_actual(self):
        # 校验费用商品与账单日折算的不含税金额，逐行比较避免少摊、替换或重复使用。
        self.ensure_one()
        bill = self.vendor_bill_id
        if (not self.pz_batch_id or bill.state != 'posted' or bill.move_type != 'in_invoice'
                or self.company_id != bill.company_id or self.target_model != 'picking'
                or bill.landed_costs_ids.filtered(lambda c: c.state != 'cancel') != self):
            raise ValidationError(_('Use one posted expense bill per container allocation.'))
        expected = Counter((line.product_id.id, line.product_id.product_tmpl_id.with_company(
            bill.company_id).get_product_accounts()['stock_input'].id, line.currency_id._convert(
            line.price_subtotal, bill.company_currency_id, bill.company_id, bill.date))
            for line in bill.invoice_line_ids.filtered('is_landed_costs_line') if line.product_id.landed_cost_ok)
        actual = Counter((line.product_id.id, line.account_id.id, self.currency_id.round(line.price_unit))
                         for line in self.cost_lines)
        if not expected or expected != actual or self.amount_total <= 0:
            raise ValidationError(_('Allocate the exact actual charges from the posted expense bill.'))

    def get_valuation_lines(self):
        # 实物到货尚无计价层，按原生采购入库单价、基本单位和公司币种预览分摊。
        lines = super().get_valuation_lines()
        if self.pz_batch_id:
            for line in lines:
                move = self.env['stock.move'].browse(line['move_id'])
                if move.state != 'done':
                    line['former_cost'] = self.currency_id.round(abs(move._get_price_unit()) * line['quantity'])
        return lines

    def compute_landed_cost(self):
        # 带柜收货不能混入普通手工分摊；重新计算时取最新整柜明细。
        for cost in self:
            if cost.pz_batch_id:
                cost._pz_check_actual()
                if cost.state != 'draft':
                    raise ValidationError(_('Only draft landed costs can be validated'))
                super(LandedCost, cost).write({'pz_confirmed': False})
                cost.picking_ids = cost.pz_batch_id._receipts()
            elif cost.picking_ids.filtered(lambda p: p.pz_arrival_at or p.location_dest_id.pz_hold):
                raise ValidationError(_('Use a posted expense bill with the matching container.'))
        return super().compute_landed_cost()

    def button_validate(self):
        # 有柜号只确认计算结果，待整柜放行才过账。普通分摊仍直接验证。
        for cost in self:
            if cost.pz_batch_id:
                cost.pz_batch_id._freeze()
                cost.compute_landed_cost()
                super(LandedCost, cost).write({'pz_confirmed': True})
            elif (cost.picking_ids.filtered(lambda p: p.pz_arrival_at or p.location_dest_id.pz_hold)
                  or cost.valuation_adjustment_lines.move_id.location_dest_id.filtered('pz_hold')):
                raise ValidationError(_('Use a posted expense bill with the matching container.'))
        ordinary = self - self.filtered('pz_batch_id')
        return super(LandedCost, ordinary).button_validate() if ordinary else True

    def _pz_snapshot(self):
        # 对比各单费用、收货行及分配结果，防止确认后被替换。
        return Counter((line.cost_id.id, line.move_id.id, line.cost_line_id.id,
                        line.former_cost, line.additional_landed_cost) for line in self.valuation_adjustment_lines)

    def _pz_post_confirmed(self):
        # 先统一复算，避免同柜前一笔费用影响后一笔；不一致则回滚本次全部入库。
        before = self._pz_snapshot()
        super().compute_landed_cost()
        if before != self._pz_snapshot():
            raise ValidationError(_('Receipt values changed. Recalculate and confirm the allocation again.'))
        super(LandedCost, self.with_context(_pz_validate=_RELEASE)).button_validate()
        if any(c.state != 'done' or c.account_move_id.state != 'posted' for c in self):
            raise ValidationError(_('Post and allocate every expense bill for this container first.'))

    def action_pz_release(self):
        # 财务确认费用齐全后整柜一次放行，保留原库存、成本权限和公司记录规则。
        self.ensure_one()
        self.check_access_rights('write')
        self.check_access_rule('write')
        self.check_field_access_rights('read', ['amount_total'])
        if not self.env.user.has_group('account.group_account_user'):
            raise AccessError(_('Only accountants can release a container.'))
        if self.state != 'draft' or not self.pz_confirmed or not self.pz_batch_id:
            raise ValidationError(_('Validate actual landed costs before releasing the container.'))
        self.pz_batch_id._release()
        return True
