from odoo import models


class CashFlowReportHandler(models.AbstractModel):
    _inherit = 'account.cash.flow.report.handler'

    def _get_reconciled_moves(self, report, options, currency_table_query, payment_account_ids, cash_flow_tag_ids):
        """仅冲回安哥拉 POS 成本配对在核销汇总中的贡献，保留同科目的其他收付。"""
        rows = super()._get_reconciled_moves(
            report, options, currency_table_query, payment_account_ids, cash_flow_tag_ids,
        )
        if 'pos.session' not in self.env:
            return rows

        # 原生返回值已按科目和列组汇总，不能按科目整行删除或修改实际核销比例。
        costs = {
            (key, line['account_id']): line
            for row in rows for key, line in row.items()
            if line['account_code'] in ('2612', '7161')
        }
        if not costs:
            return rows

        for key, group in report._split_options_per_column_group(options).items():
            accounts = tuple(account_id for group_key, account_id in costs if group_key == key)
            if len(accounts) < 2:
                continue
            moves = self._get_move_ids_query(report, payment_account_ids, group)
            for account_id, amount in self._ao_pos_cost_adjustments(
                moves, group['date'], payment_account_ids, accounts, currency_table_query,
            ):
                # 原生按贷减借汇总；加回带符号的分摊余额，销售和退货方向相反。
                costs[key, account_id]['balance'] += amount
        return rows

    def _ao_pos_cost_adjustments(self, moves, dates, payment_accounts, cost_accounts, currency_table):
        """复用报表资金凭证范围，按原生分摊和逐行汇率舍入规则还原非现金结转。"""
        # matched 以资金行的对方为准，同一应收科目多次核销时分母只取一次。
        # 仅插入 Odoo 已参数化的资金查询和汇率表，其他值均通过参数绑定。
        self.env.cr.execute(f"""
            WITH payments AS (
                SELECT unnest(move_id) AS id FROM ({moves}) AS selected
            ), matched AS (
                SELECT other.move_id, other.account_id,
                       SUM(CASE WHEN pay.credit > 0 THEN part.amount ELSE -part.amount END) AS paid
                  FROM payments
                  JOIN account_move_line pay ON pay.move_id = payments.id
                  JOIN account_partial_reconcile part
                    ON (part.credit_move_id = pay.id AND pay.credit > 0)
                    OR (part.debit_move_id = pay.id AND pay.debit > 0)
                  JOIN account_move_line other ON other.id = CASE
                       WHEN part.credit_move_id = pay.id THEN part.debit_move_id ELSE part.credit_move_id END
                  JOIN res_company company ON company.id = other.company_id
                 WHERE company.chart_template = 'ao'
                   AND pay.account_id NOT IN %s
                   AND part.max_date BETWEEN %s AND %s
                   AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.id = other.move_id)
                   AND (EXISTS (SELECT 1 FROM pos_session s WHERE s.move_id = other.move_id)
                     OR EXISTS (SELECT 1 FROM pos_order o WHERE o.account_move = other.move_id))
                 GROUP BY other.move_id, other.account_id
            ), ratios AS (
                SELECT m.move_id, SUM(m.paid) / NULLIF(SUM(base.balance), 0) AS ratio
                  FROM matched m
                  JOIN LATERAL (
                      SELECT SUM(l.balance) AS balance FROM account_move_line l
                       WHERE l.move_id = m.move_id AND l.account_id = m.account_id
                  ) base ON TRUE
                 GROUP BY m.move_id
                HAVING NOT BOOL_OR(m.account_id IN %s)
            ), paired AS (
                SELECT l.move_id, l.account_id, r.ratio,
                       SUM(l.balance) AS raw_amount,
                       SUM(ROUND(l.balance * currency_table.rate, currency_table.precision)) AS amount
                  FROM ratios r
                  JOIN account_move_line l ON l.move_id = r.move_id
                  JOIN {currency_table} ON currency_table.company_id = l.company_id
                 WHERE l.account_id IN %s AND r.ratio IS NOT NULL
                   AND (l.display_type = 'cogs' OR
                        (l.display_type = 'product' AND l.product_id IS NULL
                         AND EXISTS (SELECT 1 FROM pos_session s WHERE s.move_id = l.move_id)))
                 GROUP BY l.move_id, l.account_id, r.ratio
            )
            SELECT account_id, SUM(amount * ratio)
              FROM paired
             WHERE move_id IN (
                 SELECT move_id FROM paired GROUP BY move_id
                 HAVING COUNT(*) = 2 AND SUM(raw_amount) = 0 AND SUM(amount) = 0
             )
             GROUP BY account_id
        """, (payment_accounts, dates['date_from'], dates['date_to'], cost_accounts, cost_accounts))
        return self.env.cr.fetchall()
