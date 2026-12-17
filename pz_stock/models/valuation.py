from odoo import Command, fields, models


class _PickingEntries:
    """仅在一次估值批次内复用尚未创建的凭证头。"""

    def __init__(self, layer_ids):
        # 限定本次库存过账，避免嵌套的价格调整加入原单。
        self.layer_ids = set(layer_ids)
        self.entries = {}

    def collect(self, move, entries):
        # 原生方法把返回的字典依次放入待创建列表，后续同组只追加明细。
        result = []
        for vals in entries:
            commands = vals['line_ids']
            links = vals['stock_valuation_layer_ids']
            if (any(cmd[0] != Command.CREATE for cmd in commands)
                    or any(cmd[0] != Command.SET for cmd in links)):
                result.append(vals)
                continue
            key = (move.company_id.id, move.picking_id.id, vals['journal_id'], vals['date'],
                   vals.get('partner_id'), vals.get('currency_id'), vals['move_type'],
                   bool(vals.get('is_storno')))
            for _, _, line in commands:
                line['pz_stock_move_id'] = move.id
            layer_ids = [layer_id for _, _, ids in links for layer_id in ids if layer_id]
            if key not in self.entries:
                # 保留首条原生库存移动关联，兼容 POS 会话按整单查找凭证。
                vals.update(ref=move.picking_id.name, pz_picking_id=move.picking_id.id,
                            stock_valuation_layer_ids=[Command.set(layer_ids)])
                self.entries[key] = vals
                result.append(vals)
            else:
                header = self.entries[key]
                header['line_ids'].extend(commands)
                header['stock_valuation_layer_ids'][0][2].extend(layer_ids)
        return result


class ValuationLayer(models.Model):
    _inherit = 'stock.valuation.layer'

    def _validate_accounting_entries(self):
        # 原生创建、过账、发票匹配与核销顺序保持不变，只合并普通调拨的原始估值。
        layers = self.filtered(lambda layer: layer.stock_move_id.picking_id and layer.quantity
                               and not layer.stock_valuation_layer_id and not layer.account_move_line_id
                               and not layer.stock_move_id.scrapped and not layer.stock_move_id.is_inventory)
        if not layers:
            return super()._validate_accounting_entries()
        batch = _PickingEntries(layers.ids)
        return super(ValuationLayer, self.with_context(_pz_entries=batch))._validate_accounting_entries()


class StockMove(models.Model):
    _inherit = 'stock.move'

    pz_valuation_line_ids = fields.One2many('account.move.line', 'pz_stock_move_id',
                                            string='Valuation Journal Items', copy=False)

    def _account_entry_move(self, qty, description, svl_id, cost):
        # 先由库存和采购模块生成完整借贷行，包括采购退货的价差。
        entries = super()._account_entry_move(qty, description, svl_id, cost)
        batch = self.env.context.get('_pz_entries')
        if isinstance(batch, _PickingEntries) and svl_id in batch.layer_ids:
            return batch.collect(self, entries)
        return entries

    def _get_all_related_aml(self):
        # 首条移动的原生反向关系包含整张凭证，必须剔除同单其他移动的分录。
        lines = super()._get_all_related_aml() | self.pz_valuation_line_ids
        return lines.filtered(lambda line: not line.pz_stock_move_id or line.pz_stock_move_id in self)

    def action_get_account_moves(self):
        # 从任一 SKU 查看凭证，兼容旧凭证和后续单独的重估。
        action = super().action_get_account_moves()
        action['domain'] = [('id', 'in', (self.account_move_ids | self.pz_valuation_line_ids.move_id).ids)]
        return action

    def _prepare_analytic_lines(self):
        # 原生分析分摊通过估值层取得整张凭证，传递当前移动限定分摊范围。
        return super(StockMove, self.with_context(_pz_analytic_move=self))._prepare_analytic_lines()


class AccountMove(models.Model):
    _inherit = 'account.move'

    pz_picking_id = fields.Many2one('stock.picking', string='Transfer', readonly=True, copy=False,
                                    check_company=True, index='btree_not_null')


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    pz_stock_move_id = fields.Many2one('stock.move', string='Source Stock Move', copy=False,
                                       readonly=True, check_company=True, index='btree_not_null')

    def _prepare_analytic_lines(self):
        # 仅库存移动发起的分析计算按来源筛选，普通财务过账仍处理全部明细。
        move = self.env.context.get('_pz_analytic_move')
        if not isinstance(move, StockMove):
            return super()._prepare_analytic_lines()
        lines = self.filtered(lambda line: not line.pz_stock_move_id or line.pz_stock_move_id == move)
        return super(AccountMoveLine, lines)._prepare_analytic_lines()

    def _reconciled_lines(self):
        # 负库存补货重估只能查找该笔出库对应的客户发票。
        move = self.env.context.get('_pz_vacuum_move')
        if not isinstance(move, StockMove):
            return super()._reconciled_lines()
        lines = self.filtered(lambda line: not line.pz_stock_move_id or line.pz_stock_move_id == move)
        return super(AccountMoveLine, lines)._reconciled_lines()


class ProductProduct(models.Model):
    _inherit = 'product.product'

    def _create_fifo_vacuum_anglo_saxon_expense_entries(self, vacuum_pairs):
        # 保留标准批量补差逻辑，仅在原出库估值层上标记要追溯的移动。
        pairs = [(adjustment, layer.with_context(_pz_vacuum_move=layer.stock_move_id))
                 for adjustment, layer in vacuum_pairs]
        return super()._create_fifo_vacuum_anglo_saxon_expense_entries(pairs)
