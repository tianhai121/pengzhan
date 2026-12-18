from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import float_compare


class Picking(models.Model):
    _inherit = 'stock.picking'

    pz_is_issue = fields.Boolean(compute='_compute_is_issue')
    pz_project_id = fields.Many2one('account.analytic.account', string='Analytic Account',
                                    ondelete='restrict', check_company=True, index='btree_not_null', copy=False)
    # 仅保留旧单快照用于识别历史业务，新领用不再写入类型或科目。
    pz_issue_type_id = fields.Many2one('pz.project.type', string='Project Type', readonly=True,
                                       ondelete='restrict', copy=False)
    pz_material_account_id = fields.Many2one('account.account', string='Material Debit Account',
                                             readonly=True, ondelete='restrict', copy=False)

    @api.depends('picking_type_id.sequence_code', 'picking_type_id.code')
    def _compute_is_issue(self):
        # 只识别现有领用作业，不改变普通内部调拨、盘点和销售。
        for picking in self:
            operation = picking.picking_type_id
            picking.pz_is_issue = operation.code == 'internal' and operation.sequence_code == 'LY'

    def copy(self, default=None):
        # 部分领退料拆出的欠单继承表头及原单；普通复制仍须选择账户。
        if self.pz_is_issue and default and default.get('backorder_id') == self.id:
            default = dict(default, pz_project_id=self.pz_project_id.id, return_id=self.return_id.id)
        return super().copy(default)

    @api.model_create_multi
    def create(self, vals_list):
        # 禁止导入或上下文伪造旧单快照，避免新单误走历史冲销逻辑。
        for name in ('pz_issue_type_id', 'pz_material_account_id'):
            if 'default_' + name in self.env.context or any(name in vals for vals in vals_list):
                raise ValidationError(_('Historical issue settings are read-only.'))
        return super().create(vals_list)

    def write(self, vals):
        # 锁定已完成领用和退料的分析账户、作业及来源，包括没有账户的早期单据。
        if {'pz_material_account_id', 'pz_issue_type_id'} & vals.keys():
            raise ValidationError(_('Historical issue settings are read-only.'))
        if {'pz_project_id', 'picking_type_id', 'return_id'} & vals.keys():
            for picking in self.filtered(lambda p: p.pz_is_issue or p.pz_project_id or vals.get('pz_project_id')):
                if picking.state in ('done', 'cancel') or picking.return_id:
                    if any(picking[key].id != vals[key] for key in (
                            'pz_project_id', 'picking_type_id', 'return_id') if key in vals):
                        raise ValidationError(_('The analytic account and original issue are locked.'))
        return super().write(vals)

    @api.constrains('pz_project_id', 'return_id', 'picking_type_id', 'company_id')
    def _check_issue_origin(self):
        # 领用必须指定可读的本公司或共享账户；退料严格继承原单，兼容早期空账户。
        for picking in self:
            origin = picking.return_id
            if origin and (picking.pz_is_issue or origin.pz_is_issue):
                if (origin.company_id != picking.company_id or origin.return_id or origin.state != 'done'
                        or origin.picking_type_id != picking.picking_type_id
                        or origin.pz_project_id != picking.pz_project_id):
                    raise ValidationError(_('Return materials against the original issue.'))
            account = picking.pz_project_id
            if account:
                account.check_access_rights('read')
                account.check_access_rule('read')
                if not picking.pz_is_issue or (account.company_id and account.company_id != picking.company_id):
                    raise ValidationError(_('Select an analytic account available to this company.'))
            if picking.pz_is_issue and not origin and (not account or not account.active):
                raise ValidationError(_('Select an active analytic account for the material issue.'))

    def message_post_with_source(self, source_ref, render_values=None, message_type='notification',
                                 subtype_xmlid=False, subtype_id=False, **kwargs):
        # 无邮箱用户的领用退料仅记录原单链接，保留作者且不触发外发通知。
        if (source_ref == 'mail.message_origin_link' and subtype_xmlid == 'mail.mt_note'
                and not subtype_id and message_type == 'notification' and not kwargs
                and len(self) == 1 and not self.env.user.partner_id.email and self.pz_is_issue
                and self.return_id and render_values == {'self': self, 'origin': self.return_id}):
            self.check_access_rights('write')
            self.check_access_rule('write')
            return self._message_log_with_view(source_ref, render_values=render_values)
        return super().message_post_with_source(source_ref, render_values, message_type,
                                                subtype_xmlid, subtype_id, **kwargs)


class ReturnPicking(models.TransientModel):
    _inherit = 'stock.return.picking'

    def _prepare_picking_default_values(self):
        # 退料向导继承原领用的分析账户，不允许另选。
        vals = super()._prepare_picking_default_values()
        if self.picking_id.pz_is_issue:
            vals['pz_project_id'] = self.picking_id.pz_project_id.id
        return vals


class StockMove(models.Model):
    _inherit = 'stock.move'

    def _pz_return_bins(self):
        # 按原领用移动、批号和货位核对基本单位数量，已退或已提交待收的部分不能重复分配。
        for origin in self.origin_returned_move_id:
            used = defaultdict(float)
            prior = origin.returned_move_ids.filtered(
                lambda m: m not in self and m.state != 'cancel' and (m.state == 'done' or m.picking_id.pz_stage))
            for line in prior.move_line_ids:
                used[line.lot_id, line.location_dest_id] += line.quantity_product_uom
            # 同一货位可能不连续出现，逐行扣除历史已退，保留 A、B、A 的原始次序。
            available = defaultdict(list)
            for original in origin.move_line_ids.sorted('id'):
                key = original.lot_id, original.location_id
                consumed = min(used[key], original.quantity_product_uom)
                used[key] -= consumed
                available[original.lot_id].append([original.location_id, original.quantity_product_uom - consumed])
            rounding = origin.product_id.uom_id.rounding
            for move in self.filtered(lambda m: m.origin_returned_move_id == origin):
                for line in move.move_line_ids.sorted('id'):
                    need = line.quantity_product_uom
                    allocations = []
                    for entry in available[line.lot_id]:
                        loc, qty = entry
                        if float_compare(qty, 0, precision_rounding=rounding) <= 0:
                            continue
                        take = min(need, qty)
                        allocations.append((loc, take))
                        entry[1] -= take
                        need -= take
                        if float_compare(need, 0, precision_rounding=rounding) <= 0:
                            break
                    if float_compare(need, 0, precision_rounding=rounding) > 0:
                        raise ValidationError(_('Return materials against the original issue.'))
                    for index, (loc, take) in enumerate(allocations):
                        if len(allocations) == 1:
                            line.location_dest_id = loc
                        else:
                            vals = {'quantity': take, 'product_uom_id': move.product_id.uom_id.id,
                                    'location_dest_id': loc.id}
                            if not index:
                                line.write(vals)
                            else:
                                line.copy(dict(vals, move_id=move.id, picking_id=move.picking_id.id))

    pz_material_cost = fields.Float(string='Material Cost', compute='_compute_material_cost',
                                    digits=(16, 2), groups='pengzhan_base.group_product_cost_reader')
    pz_material_unit_cost = fields.Float(string='Material Unit Cost', compute='_compute_material_cost',
                                         digits=(16, 2), groups='pengzhan_base.group_product_cost_reader')

    @api.depends('stock_valuation_layer_ids.value', 'stock_valuation_layer_ids.quantity')
    def _compute_material_cost(self):
        # 从原生实际计价层读取已完成金额，不用当前平均价倒算历史成本。
        for move in self:
            layers = move.stock_valuation_layer_ids.filtered('quantity')
            qty = sum(layers.mapped('quantity'))
            move.pz_material_cost = abs(sum(layers.mapped('value')))
            move.pz_material_unit_cost = move.pz_material_cost / abs(qty) if qty else 0

    def _action_done(self, cancel_backorder=False):
        # 移动层兜底，避免直接验证、改库位、退错商品或超额退料绕过领料单校验。
        issues = self.filtered(lambda m: m.picking_id.pz_is_issue and m.state not in ('done', 'cancel'))
        issues.picking_id._check_issue_origin()
        # 升级前未过账的草稿可能留有旧科目；本次按原生计价，后续退料也应走新规则。
        drafts = issues.picking_id.filtered(
            lambda p: p.state not in ('done', 'cancel') and (p.pz_material_account_id or p.pz_issue_type_id))
        if drafts:
            super(Picking, drafts).write({'pz_material_account_id': False, 'pz_issue_type_id': False})
        for move in issues:
            picking = move.picking_id
            virtual = picking.picking_type_id.default_location_dest_id
            lines = move.move_line_ids.filtered('picked')
            source, dest = (move.location_dest_id, move.location_id) if picking.return_id else (
                move.location_id, move.location_dest_id)
            # 领料允许原仓下级货位；虚拟一端仍须严格匹配，退料再按原明细核对。
            if (source.usage != 'internal' or dest != virtual or virtual.usage != 'inventory'
                    or move.product_id.type != 'product' or move.product_id.valuation != 'real_time'
                    or any(l._should_exclude_for_valuation() for l in lines)):
                raise ValidationError(_('Check the material product and issue locations.'))
            for line in lines:
                loc, other = (line.location_dest_id, line.location_id) if picking.return_id else (
                    line.location_id, line.location_dest_id)
                if (other != virtual or loc.usage != 'internal' or loc.pz_hold or not loc.active
                        or loc.warehouse_id != source.warehouse_id or not loc.parent_path.startswith(source.parent_path)):
                    raise ValidationError(_('Check the material product and issue locations.'))
            if picking.return_id:
                original = move.origin_returned_move_id
                if (original.picking_id != picking.return_id or original.product_id != move.product_id
                        or original.state != 'done' or source != original.location_id or dest != original.location_dest_id):
                    raise ValidationError(_('Return materials against the original issue.'))
        result = super()._action_done(cancel_backorder=cancel_backorder)
        for origin in issues.exists().origin_returned_move_id:
            # 按产品基本单位累计全部已完成退料，覆盖分次退回与拆行。
            returned = origin.returned_move_ids.filtered(lambda m: m.state == 'done')
            if float_compare(sum(returned.mapped('product_qty')), origin.product_qty,
                             precision_rounding=origin.product_id.uom_id.rounding) > 0:
                raise ValidationError(_('Returned quantity exceeds the original material issue.'))
        return result

    def _get_src_account(self, accounts_data):
        # 新领退料取原生库位科目。旧单按原移动的已过账借方冲销，合并凭证不可按整单取首行。
        issue = self.picking_id.return_id
        if not (self.picking_id.pz_is_issue and issue and
                (issue.pz_material_account_id or not issue.pz_project_id)):
            return super()._get_src_account(accounts_data)
        original = self.origin_returned_move_id
        if not original or original.picking_id != issue or original.company_id != self.company_id:
            raise ValidationError(_('Return materials against the original issue.'))
        entries = original.stock_valuation_layer_ids.filtered(
            lambda layer: layer.quantity and layer.company_id == self.company_id
        ).account_move_id.filtered(lambda entry: entry.state == 'posted' and entry.company_id == self.company_id)
        # 早期未合并的凭证仅在凭证头标记移动，不能将合并凭证的其他行归给首个移动。
        lines = entries.line_ids.filtered(
            lambda line: line.balance > 0 and line.product_id == original.product_id and (
                line.pz_stock_move_id == original or (
                    not line.pz_stock_move_id and not line.move_id.pz_picking_id
                    and line.move_id.stock_move_id == original)))
        if not lines or len(lines.account_id) != 1:
            raise ValidationError(_('Cannot identify a unique debit account on the posted original issue.'))
        return lines.account_id.id

    def _get_accounting_data_for_valuation(self):
        # 沿用原生科目解析，领退料的成本侧不能与库存计价侧相同。
        journal, src, dest, valuation = super()._get_accounting_data_for_valuation()
        if self.picking_id.pz_is_issue and (src if self.picking_id.return_id else dest) == valuation:
            raise ValidationError(_('The material account must differ from the stock valuation account.'))
        return journal, src, dest, valuation

    def _generate_valuation_lines_data(self, partner_id, qty, debit_value, credit_value, debit_account_id,
                                       credit_account_id, svl_id, description):
        # 表头账户只分摊成本侧，退料在贷方冲回，避免库存侧重复分摊。
        vals = super()._generate_valuation_lines_data(partner_id, qty, debit_value, credit_value,
                                                       debit_account_id, credit_account_id, svl_id, description)
        picking = self.picking_id
        if picking.pz_is_issue and picking.pz_project_id:
            key = 'credit_line_vals' if picking.return_id else 'debit_line_vals'
            stock_key = 'debit_line_vals' if picking.return_id else 'credit_line_vals'
            vals[stock_key]['analytic_distribution'] = False
            vals[key]['analytic_distribution'] = {str(picking.pz_project_id.id): 100.0}
        return vals
