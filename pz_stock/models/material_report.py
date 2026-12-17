from odoo import api, fields, models


COST = 'pengzhan_base.group_product_cost_reader'


class MaterialReport(models.Model):
    _name = 'pz.material.report'
    _description = 'Project Material Cost'
    _auto = False
    _rec_name = 'picking_id'
    _order = 'date desc, id desc'

    company_id = fields.Many2one('res.company', readonly=True)
    currency_id = fields.Many2one('res.currency', readonly=True)
    date = fields.Datetime(readonly=True)
    project_id = fields.Many2one('account.analytic.account', string='Analytic Account', readonly=True)
    warehouse_id = fields.Many2one('stock.warehouse', readonly=True)
    picking_id = fields.Many2one('stock.picking', string='Transfer', readonly=True)
    original_id = fields.Many2one('stock.picking', string='Original Issue', readonly=True)
    operator_id = fields.Many2one('res.users', string='Operator', readonly=True)
    kind = fields.Selection([('issue', 'Issue'), ('return', 'Return')], string='Movement', readonly=True)
    product_id = fields.Many2one('product.product', readonly=True)
    sku = fields.Char(string='SKU', readonly=True)
    uom_id = fields.Many2one('uom.uom', string='Unit', readonly=True)
    quantity = fields.Float(string='Net Quantity', digits='Product Unit of Measure', readonly=True)
    issue_qty = fields.Float(string='Issued Quantity', digits='Product Unit of Measure', readonly=True)
    return_qty = fields.Float(string='Returned Quantity', digits='Product Unit of Measure', readonly=True)
    unit_cost = fields.Float(string='Material Unit Cost', digits=(16, 2), group_operator=False,
                             groups=COST, readonly=True)
    issue_amount = fields.Monetary(string='Issue Amount', groups=COST, readonly=True)
    return_amount = fields.Monetary(string='Return Amount', groups=COST, readonly=True)
    net_cost = fields.Monetary(string='Net Material Cost', groups=COST, readonly=True)
    account_id = fields.Many2one('account.account', string='Material Debit Account', readonly=True)
    entry_id = fields.Many2one('account.move', string='Valuation Entry', groups=COST, readonly=True)

    @property
    def _table_query(self):
        # 按移动汇总非零数量计价层，科目独立取实际领用借方或退料贷方，避免合并凭证重复计价。无权限不取金额。
        can_cost = self.env.su or self.env.user.has_group(COST)
        can_entry = can_cost and (self.env.su or self.env.user.has_group('account.group_account_readonly'))
        amount = 'SUM(s.value)' if can_cost else 'NULL::numeric'
        entry = 'MIN(s.account_move_id)' if can_entry else 'NULL::integer'
        return f"""
            SELECT m.id, p.company_id, c.currency_id, p.date_done AS date,
                   p.pz_project_id AS project_id, t.warehouse_id,
                   (SELECT CASE WHEN MIN(l.account_id) = MAX(l.account_id) THEN MIN(l.account_id) END
                      FROM account_move_line l
                     WHERE l.pz_stock_move_id = m.id AND l.company_id = p.company_id
                       AND l.parent_state = 'posted'
                       AND CASE WHEN p.return_id IS NULL THEN l.balance > 0 ELSE l.balance < 0 END
                       AND EXISTS (SELECT 1 FROM stock_valuation_layer sv
                                    WHERE sv.stock_move_id = m.id AND sv.quantity <> 0
                                      AND sv.account_move_id = l.move_id)) AS account_id,
                   p.id AS picking_id, p.return_id AS original_id, p.create_uid AS operator_id,
                   CASE WHEN p.return_id IS NULL THEN 'issue' ELSE 'return' END AS kind,
                   m.product_id, pr.default_code AS sku, pt.uom_id, -v.qty AS quantity,
                   CASE WHEN p.return_id IS NULL THEN -v.qty ELSE 0 END AS issue_qty,
                   CASE WHEN p.return_id IS NOT NULL THEN v.qty ELSE 0 END AS return_qty,
                   ROUND(v.amount / NULLIF(v.qty, 0), 2) AS unit_cost, v.entry_id,
                   CASE WHEN p.return_id IS NULL THEN -v.amount ELSE 0 END AS issue_amount,
                   CASE WHEN p.return_id IS NOT NULL THEN v.amount ELSE 0 END AS return_amount,
                   -v.amount AS net_cost
              FROM stock_picking p
              JOIN stock_move m ON m.picking_id = p.id AND m.company_id = p.company_id
              JOIN stock_picking_type t ON t.id = p.picking_type_id
              JOIN res_company c ON c.id = p.company_id
              JOIN product_product pr ON pr.id = m.product_id
              JOIN product_template pt ON pt.id = pr.product_tmpl_id
              JOIN LATERAL (
                  SELECT SUM(s.quantity) AS qty, {amount} AS amount, {entry} AS entry_id
                    FROM stock_valuation_layer s
                   WHERE s.stock_move_id = m.id AND s.company_id = p.company_id AND s.quantity <> 0
              ) v ON v.qty IS NOT NULL
             WHERE p.pz_project_id IS NOT NULL AND p.state = 'done' AND m.state = 'done'
        """

    def _field_to_sql(self, alias, fname, query=None):
        # 直接聚合、排序、筛选也检查成本字段权限。
        if self._fields[fname.split('.')[0]].groups == COST:
            self.check_field_access_rights('read', [fname.split('.')[0]])
        return super()._field_to_sql(alias, fname, query)

    @api.model
    def _totals(self, records, key):
        # 列表与项目按钮批量读取同一报表，避免逐单查询及退料符号不一致。
        rows = self._read_group([(key, 'in', records.ids)], [key],
                                ['issue_amount:sum', 'return_amount:sum', 'net_cost:sum'])
        return {record.id: amounts for record, *amounts in rows}


class MaterialProject(models.Model):
    _inherit = 'account.analytic.account'

    pz_issue_amount = fields.Monetary(string='Issue Amount', compute='_compute_material_totals', groups=COST)
    pz_return_amount = fields.Monetary(string='Return Amount', compute='_compute_material_totals', groups=COST)
    pz_net_cost = fields.Monetary(string='Net Material Cost', compute='_compute_material_totals', groups=COST)

    def action_material_lines(self):
        # 用固定域锁定当前项目和业务方向，取消分组时仍只显示该按钮对应的明细。
        self.ensure_one()
        self.check_access_rights('read')
        self.check_access_rule('read')
        self.check_field_access_rights('read', ['pz_net_cost'])
        action = self.env['ir.actions.actions']._for_xml_id('pz_stock.material_report_action')
        action['domain'] = [('project_id', '=', self.id)]
        kind = self.env.context.get('material_kind')
        if kind in ('issue', 'return'):
            action['domain'].append(('kind', '=', kind))
        action['context'] = {}
        return action

    @api.depends_context('uid', 'company')
    def _compute_material_totals(self):
        # 项目按钮只反映领退料，不混入其他分析账收支。
        totals = self.env['pz.material.report']._totals(self, 'project_id')
        for project in self:
            project.pz_issue_amount, project.pz_return_amount, project.pz_net_cost = totals.get(
                project.id, (0, 0, 0))


class Picking(models.Model):
    _inherit = 'stock.picking'

    pz_issue_amount = fields.Float(string='Issue Amount', compute='_compute_material_totals', groups=COST,
                                   digits=(16, 2))
    pz_return_amount = fields.Float(string='Return Amount', compute='_compute_material_totals', groups=COST,
                                    digits=(16, 2))

    @api.depends('state', 'move_ids.stock_valuation_layer_ids.value')
    def _compute_material_totals(self):
        # 领用列表展示单据的正向金额，净额由报表汇总。
        totals = self.env['pz.material.report']._totals(self, 'picking_id')
        for picking in self:
            picking.pz_issue_amount, picking.pz_return_amount, _net = totals.get(picking.id, (0, 0, 0))


class PickingType(models.Model):
    _inherit = 'stock.picking.type'

    def _get_action(self, action_xmlid):
        # 只在领用作业入口使用项目列表，其他调拨沿用原视图。
        action = super()._get_action(action_xmlid)
        if (action['res_model'] == 'stock.picking' and len(self) == 1
                and self.code == 'internal' and self.sequence_code == 'LY'):
            tree = self.env.ref('pz_stock.material_issue_tree')
            action['search_view_id'] = (self.env.ref('pz_stock.material_issue_search').id, 'search')
            action['views'] = [(tree.id if mode == 'tree' else view, mode) for view, mode in action['views']]
        return action
