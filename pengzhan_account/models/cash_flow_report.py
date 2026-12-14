from odoo import models


class CashFlowReportHandler(models.AbstractModel):
    _inherit = 'account.cash.flow.report.handler'

    def _dispatch_aml_data(self, tags_ids, aml_data, layout_data, report_data):
        """POS 专用应收用于关账清算，按实际收付列报，普通客户预收仍走原生逻辑。"""
        if aml_data['account_code'] == '112400' and aml_data['balance']:
            account = self.env['account.account'].browse(aml_data['account_id'])
            company = account.company_id
            if (company.chart_template == 'cn_large_bis' and company.country_id.code == 'AO'
                    and company.account_default_pos_receivable_account_id == account):
                line = 'received_operating_activities' if aml_data['balance'] > 0 else 'paid_operating_activities'
                return self._add_report_data(line, aml_data, layout_data, report_data)
        return super()._dispatch_aml_data(tags_ids, aml_data, layout_data, report_data)

    def _get_reconciled_moves(self, report, options, currency_table_query, payment_account_ids, cash_flow_tag_ids):
        """剔除成对非现金成本，按业务和收付方向分别还原共用税额科目的现金流。"""
        rows = super()._get_reconciled_moves(
            report, options, currency_table_query, payment_account_ids, cash_flow_tag_ids,
        )
        companies = self.env['res.company'].browse(report.get_report_company_ids(options))
        large = any(c.chart_template == 'cn_large_bis' and c.country_id.code == 'AO' for c in companies)
        tags = self._get_tags_ids()
        relevant = {
            (key, line['account_id']): line
            for row in rows for key, line in row.items()
            if line['account_code'] in ('2612', '7161', '140700', '640100', '222100')
            or (large and line['account_tag_id'] in cash_flow_tag_ids)
        }
        if not relevant:
            return rows

        for key, group in report._split_options_per_column_group(options).items():
            accounts = tuple(account_id for group_key, account_id in relevant if group_key == key)
            if not accounts:
                continue
            moves = self._get_move_ids_query(report, payment_account_ids, group)
            for account_id, amount, kind in self._pz_cash_adjustments(
                moves, group['date'], payment_account_ids, accounts, currency_table_query, tags['investing'],
            ):
                line = relevant[key, account_id]
                # 原生按贷减借汇总，加回带符号的非现金余额，销售与退货方向相反。
                if kind == 'invoice':
                    rows.append({key: dict(line, balance=-amount)})
                elif kind != 'cost':
                    if line['account_tag_id'] != tags['operating']:
                        continue
                    rows.append({key: dict(line, account_tag_id=tags[kind], balance=-amount)})
                line['balance'] += amount
        return rows

    def _pz_cash_adjustments(self, moves, dates, payment_accounts, accounts, currency_table, investing):
        """复用原生资金范围、核销比例和折算精度，两套科目仅处理各自公司的业务。"""
        # 未安装 POS 时仍需处理普通发票上的成本和固定资产税额。
        session = 'EXISTS (SELECT 1 FROM pos_session s WHERE s.move_id = l.move_id)' if 'pos.session' in self.env else 'FALSE'
        pos_invoice = 'EXISTS (SELECT 1 FROM pos_order o WHERE o.account_move = l.move_id)' if 'pos.order' in self.env else 'FALSE'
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
                 WHERE (company.chart_template = 'ao' OR
                       (company.chart_template = 'cn_large_bis' AND company.partner_id IN
                         (SELECT id FROM res_partner WHERE country_id = %s)))
                   AND pay.account_id NOT IN %s
                   AND part.max_date BETWEEN %s AND %s
                   AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.id = other.move_id)
                 GROUP BY other.move_id, other.account_id
            ), ratios AS (
                SELECT m.move_id, SUM(m.paid) / NULLIF(SUM(base.balance), 0) AS ratio
                  FROM matched m
                  JOIN LATERAL (
                      SELECT SUM(l.balance) AS balance FROM account_move_line l
                       WHERE l.move_id = m.move_id AND l.account_id = m.account_id
                  ) base ON TRUE
                 GROUP BY m.move_id
            ), lines AS (
                SELECT l.move_id, l.account_id, l.tax_line_id, a.code, r.ratio, l.balance, c.chart_template,
                       a.code IN ('2612', '7161', '140700', '640100')
                       AND (l.display_type = 'cogs' OR
                            (l.display_type = 'product' AND l.product_id IS NULL AND {session})) AS is_cost,
                       ROUND(l.balance * currency_table.rate, currency_table.precision) AS amount
                  FROM ratios r
                  JOIN account_move_line l ON l.move_id = r.move_id
                  JOIN account_account a ON a.id = l.account_id
                  JOIN res_company c ON c.id = l.company_id
                  JOIN {currency_table} ON currency_table.company_id = l.company_id
                 WHERE l.account_id IN %s AND r.ratio IS NOT NULL
                   AND NOT EXISTS (SELECT 1 FROM matched m WHERE m.move_id = l.move_id AND m.account_id = l.account_id)
                   AND ((c.chart_template = 'ao' AND a.code IN ('2612', '7161')
                         AND ({session} OR {pos_invoice}))
                     OR c.chart_template = 'cn_large_bis')
                   AND (l.display_type = 'cogs' OR l.tax_line_id IS NOT NULL
                        OR l.display_type = 'product')
            )
            SELECT account_id, SUM(amount * ratio), 'cost'
              FROM lines
             WHERE is_cost AND move_id IN (
                 SELECT move_id FROM lines WHERE is_cost GROUP BY move_id
                 HAVING COUNT(DISTINCT account_id) = 2 AND SUM(balance) = 0 AND SUM(amount) = 0
             )
             GROUP BY account_id
            UNION ALL
            -- 先合并同一张发票上的折扣，再区分收款和退款，避免不同单据相互冲销。
            SELECT account_id, SUM(total), 'invoice'
              FROM (
                  SELECT move_id, account_id, SUM(amount * ratio) AS total
                    FROM lines WHERE chart_template = 'cn_large_bis' AND NOT is_cost AND tax_line_id IS NULL
                   GROUP BY move_id, account_id
              ) invoice_lines
             GROUP BY account_id, SIGN(total)
            UNION ALL
            -- 混合账单按同一税种的实际计税行分配，未税行、成本行不进入分母。
            SELECT tax.account_id, SUM(tax.amount * tax.ratio * split.weight), split.kind
              FROM lines tax
              JOIN LATERAL (
                  SELECT COALESCE(SUM(CASE WHEN tag.account_account_id IS NULL THEN 0 ELSE b.balance END)
                         / NULLIF(SUM(b.balance), 0), 0) AS share
                    FROM account_move_line b
                    JOIN account_move_line_account_tax_rel rel
                      ON rel.account_move_line_id = b.id AND rel.account_tax_id = tax.tax_line_id
                    LEFT JOIN account_account_account_tag tag
                      ON tag.account_account_id = b.account_id AND tag.account_account_tag_id = %s
                   WHERE b.move_id = tax.move_id AND b.display_type = 'product'
              ) base ON TRUE
              CROSS JOIN LATERAL (VALUES ('investing', base.share), ('operating', 1 - base.share)) split(kind, weight)
             WHERE tax.code = '222100' AND tax.tax_line_id IS NOT NULL AND split.weight != 0
             GROUP BY tax.account_id, split.kind, SIGN(tax.amount * tax.ratio * split.weight)
        """, (self.env.ref('base.ao').id, payment_accounts, dates['date_from'], dates['date_to'],
              accounts, investing))
        return self.env.cr.fetchall()
