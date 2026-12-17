from odoo import models


class StockLandedCost(models.Model):
    _inherit = 'stock.landed.cost'

    def reconcile_landed_cost(self):
        # 保留原生采购暂估匹配，再处理已售商品分摊产生的发出商品对冲行。
        result = super().reconcile_landed_cost()
        self._pz_reconcile_output()
        return result

    def _pz_reconcile_output(self):
        # 同一张到岸成本凭证内按商品、科目和币种匹配，不冲销其他出库或未平的差额。
        for cost in self:
            move = cost.account_move_id
            if move.state != 'posted' or not cost.company_id.anglo_saxon_accounting:
                continue
            lines = move.line_ids.filtered(lambda line: line.product_id and line.account_id.reconcile
                                            and not line.reconciled and not line.matched_debit_ids
                                            and not line.matched_credit_ids and line.balance)
            for (product, account, currency), group in lines.grouped(
                    lambda line: (line.product_id, line.account_id, line.currency_id)).items():
                accounts = product.with_company(cost.company_id).product_tmpl_id.get_product_accounts()
                if (account == accounts['stock_output'] and len(group) > 1
                        and cost.company_id.currency_id.is_zero(sum(group.mapped('balance')))
                        and currency.is_zero(sum(group.mapped('amount_currency')))):
                    group.reconcile()
