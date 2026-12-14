from ast import literal_eval

from odoo import models
from odoo.osv import expression


class AccountReport(models.Model):
    _inherit = 'account.report'

    def _compute_formula_batch_with_engine_domain(self, options, date_scope, formulas_dict,
                                                 current_groupby, next_groupby, offset=0,
                                                 limit=None, warnings=None):
        """按本列期末净额重分类采购暂估和留抵税，保留原生合计、下钻和公司过滤。"""
        engine = super()._compute_formula_batch_with_engine_domain
        original = {}
        if self == self.env.ref('account_reports.balance_sheet'):
            targets = {
                formula: exprs.report_line_id.code for formula, exprs in formulas_dict.items()
                if len(exprs.report_line_id) == 1 and exprs.report_line_id.code in ('CAS', 'CL1')
            }
            if targets:
                credit, debit = self._pz_reclassified_accounts(options, date_scope)
                if credit or debit:
                    formulas_dict = dict(formulas_dict)
                    for formula, line in targets.items():
                        revised = str(self._pz_balance_domain(literal_eval(formula), line, credit, debit))
                        original[revised] = formula
                        formulas_dict[revised] = formulas_dict.pop(formula)

        values = engine(options, date_scope, formulas_dict, current_groupby, next_groupby,
                        offset=offset, limit=limit, warnings=warnings)
        return {(original.get(key, key), exprs): value for (key, exprs), value in values.items()}

    def _pz_balance_domain(self, domain, line, credit, debit):
        """报表金额和下钻明细共用同一套重分类条件。"""
        remove, add = (credit, debit) if line == 'CAS' else (debit, credit)
        remaining = expression.AND([domain, [('account_id', 'not in', remove)]])
        return expression.OR([remaining, [('account_id', 'in', add)]])

    def _get_expression_audit_aml_domain(self, expression_to_audit, options):
        """下钻按对应报表列的日期和余额方向选择分录。"""
        domain = super()._get_expression_audit_aml_domain(expression_to_audit, options)
        line = expression_to_audit.report_line_id
        if (line.code in ('CAS', 'CL1') and expression_to_audit.engine == 'domain'
                and line.report_id == self.env.ref('account_reports.balance_sheet')):
            credit, debit = self._pz_reclassified_accounts(options, expression_to_audit.date_scope)
            if credit or debit:
                return self._pz_balance_domain(domain, line.code, credit, debit)
        return domain

    def _pz_reclassified_accounts(self, options, date_scope):
        """只在鹏展安哥拉公司的中国大企业账套内按科目分别判断余额方向。"""
        domain = [
            ('company_id.chart_template', '=', 'cn_large_bis'),
            ('company_id.partner_id.country_id', '=', self.env.ref('base.ao').id),
            ('account_id.code', 'in', ['140100', '222100']),
        ]
        tables, where, params = self._query_get(options, date_scope, domain=domain)
        self.env.cr.execute(f"""
            SELECT account_move_line.account_id, pz_account.code, SUM(account_move_line.balance)
              FROM {tables}
              JOIN account_account pz_account ON pz_account.id = account_move_line.account_id
             WHERE {where}
             GROUP BY account_move_line.account_id, pz_account.code
        """, params)
        balances = self.env.cr.fetchall()
        return (
            [account for account, code, total in balances if code == '140100' and total < 0],
            [account for account, code, total in balances if code == '222100' and total > 0],
        )
