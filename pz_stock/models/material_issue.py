from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import float_compare

from .project import check_account


class Picking(models.Model):
    _inherit = 'stock.picking'

    pz_is_issue = fields.Boolean(compute='_compute_is_issue')
    pz_project_id = fields.Many2one('account.analytic.account', string='Material Project',
                                    ondelete='restrict', check_company=True, index='btree_not_null', copy=False)
    pz_issue_type_id = fields.Many2one('pz.project.type', string='Project Type', ondelete='restrict',
                                       compute='_compute_issue_accounts', store=True, copy=False)
    pz_material_account_id = fields.Many2one('account.account', string='Material Debit Account',
                                             compute='_compute_issue_accounts', store=True,
                                             ondelete='restrict', copy=False)

    @api.depends('picking_type_id.sequence_code', 'picking_type_id.code')
    def _compute_is_issue(self):
        # 只识别现有领用作业，不改变普通内部调拨、盘点和销售。
        for picking in self:
            operation = picking.picking_type_id
            picking.pz_is_issue = operation.code == 'internal' and operation.sequence_code == 'LY'

    @api.depends('pz_project_id', 'return_id')
    def _compute_issue_accounts(self):
        # 仅在选项目或指定原单时取值，不随项目资料改动重算历史单据。
        for picking in self:
            origin = picking.return_id
            project = picking.pz_project_id
            picking.pz_issue_type_id = origin.pz_issue_type_id if origin else project.project_type_id
            picking.pz_material_account_id = origin.pz_material_account_id if origin else project.material_account_id

    @api.model_create_multi
    def create(self, vals_list):
        # 单据科目只能从项目或原单取，忽略导入及上下文提供的只读值。
        for name in ('pz_issue_type_id', 'pz_material_account_id'):
            if 'default_' + name in self.env.context or any(name in vals for vals in vals_list):
                raise ValidationError(_('Material accounts are determined by the project.'))
        return super().create(vals_list)

    def write(self, vals):
        # 完成后的项目和来源不可更换，单据不允许直接改写科目快照。
        if {'pz_material_account_id', 'pz_issue_type_id'} & vals.keys():
            raise ValidationError(_('Material accounts are determined by the project.'))
        if {'pz_project_id', 'picking_type_id', 'return_id'} & vals.keys():
            for picking in self.filtered(lambda p: p.pz_project_id or vals.get('pz_project_id')):
                if picking.state in ('done', 'cancel') or picking.return_id:
                    if any(picking[key].id != vals[key] for key in (
                            'pz_project_id', 'picking_type_id', 'return_id') if key in vals):
                        raise ValidationError(_('The project and original issue are locked.'))
        return super().write(vals)

    @api.constrains('pz_project_id', 'return_id', 'picking_type_id')
    def _check_issue_origin(self):
        # 退料继承已完成原领料，未启用项目管理前的历史单据仍走原生退回。
        for picking in self:
            origin = picking.return_id
            if origin and (picking.pz_is_issue or origin.pz_project_id):
                if (origin.return_id or origin.state != 'done' or origin.picking_type_id != picking.picking_type_id
                        or origin.pz_project_id != picking.pz_project_id):
                    raise ValidationError(_('Return materials against the original project issue.'))
            if picking.pz_project_id and (not picking.pz_is_issue
                                          or picking.pz_project_id.company_id != picking.company_id):
                raise ValidationError(_('Select a material project for this company.'))

    def message_post_with_source(self, source_ref, render_values=None, message_type='notification',
                                 subtype_xmlid=False, subtype_id=False, **kwargs):
        # 无邮箱用户的项目退料仅记录原单链接，保留作者且不触发外发通知。
        if (source_ref == 'mail.message_origin_link' and subtype_xmlid == 'mail.mt_note'
                and not subtype_id and message_type == 'notification' and not kwargs
                and len(self) == 1 and not self.env.user.partner_id.email and self.pz_project_id
                and self.return_id and render_values == {'self': self, 'origin': self.return_id}):
            self.check_access_rights('write')
            self.check_access_rule('write')
            return self._message_log_with_view(source_ref, render_values=render_values)
        return super().message_post_with_source(source_ref, render_values, message_type,
                                                subtype_xmlid, subtype_id, **kwargs)

    def _check_issue_ready(self):
        # 在出入库前复查状态，已停用项目允许按原单冲回，禁止新增领料。
        self.ensure_one()
        project = self.pz_project_id
        if self.return_id:
            self._check_issue_origin()
        elif (not project or not project.active or project.project_state != 'open'
              or not project.project_type_id.active or project.company_id != self.company_id
              or project.material_account_id != self.pz_material_account_id
              or project.project_type_id != self.pz_issue_type_id):
            raise ValidationError(_('Select an active project in progress with current material settings.'))
        check_account(self.pz_material_account_id, self.company_id)


class ReturnPicking(models.TransientModel):
    _inherit = 'stock.return.picking'

    def _prepare_picking_default_values(self):
        # 仅通过退料向导复制项目，普通复制新单仍需重新选择。
        vals = super()._prepare_picking_default_values()
        if self.picking_id.pz_project_id:
            vals['pz_project_id'] = self.picking_id.pz_project_id.id
        return vals


class StockMove(models.Model):
    _inherit = 'stock.move'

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
        for picking in issues.picking_id:
            if picking.return_id and not picking.return_id.pz_project_id:
                picking._check_issue_origin()
            else:
                picking._check_issue_ready()
        for move in issues:
            picking = move.picking_id
            virtual = picking.picking_type_id.default_location_dest_id
            lines = move.move_line_ids.filtered('picked')
            source, dest = (move.location_dest_id, move.location_id) if picking.return_id else (
                move.location_id, move.location_dest_id)
            if (source.usage != 'internal' or dest != virtual or virtual.usage != 'inventory'
                    or move.product_id.type != 'product' or move.product_id.valuation != 'real_time'
                    or any(l.location_id != move.location_id or l.location_dest_id != move.location_dest_id
                           or l._should_exclude_for_valuation() for l in lines)):
                raise ValidationError(_('Check the material product and issue locations.'))
            if picking.return_id:
                original = move.origin_returned_move_id
                if (original.picking_id != picking.return_id or original.product_id != move.product_id
                        or original.state != 'done' or source != original.location_id or dest != original.location_dest_id):
                    raise ValidationError(_('Return materials against the original project issue.'))
        result = super()._action_done(cancel_backorder=cancel_backorder)
        for origin in issues.exists().origin_returned_move_id:
            # 按产品基本单位累计全部已完成退料，覆盖分次退回与拆行。
            returned = origin.returned_move_ids.filtered(lambda m: m.state == 'done')
            if float_compare(sum(returned.mapped('product_qty')), origin.product_qty,
                             precision_rounding=origin.product_id.uom_id.rounding) > 0:
                raise ValidationError(_('Returned quantity exceeds the original material issue.'))
        return result

    def _get_accounting_data_for_valuation(self):
        # 库存商品端由原生计价确定；领料借记项目科目，退料贷记原单科目。
        journal, src, dest, valuation = super()._get_accounting_data_for_valuation()
        picking = self.picking_id
        if picking.pz_project_id:
            account = picking.pz_material_account_id.id
            if account == valuation:
                raise ValidationError(_('The material account must differ from the stock valuation account.'))
            if picking.return_id:
                src = account
            else:
                dest = account
        return journal, src, dest, valuation

    def _generate_valuation_lines_data(self, partner_id, qty, debit_value, credit_value, debit_account_id,
                                       credit_account_id, svl_id, description):
        # 只在项目成本侧分摊，库存侧不带同一分析账户，防止借贷互抵。
        vals = super()._generate_valuation_lines_data(partner_id, qty, debit_value, credit_value,
                                                       debit_account_id, credit_account_id, svl_id, description)
        picking = self.picking_id
        if picking.pz_project_id:
            key = 'credit_line_vals' if picking.return_id else 'debit_line_vals'
            vals[key]['analytic_distribution'] = {str(picking.pz_project_id.id): 100.0}
        return vals
