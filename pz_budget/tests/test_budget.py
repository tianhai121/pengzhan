from odoo.tests.common import TransactionCase


class TestBudgetUsage(TransactionCase):

    def test_balances(self):
        # 验证支出、超支、退料、收入及零预算；不创建实际凭证。
        for plan, actual, remaining, rate in [
            (-100, -20, 80, 0.2), (-100, -100, 0, 1), (-100, -110, -10, 1.1),
            (-100, 0, 100, 0), (-100, 10, 110, -0.1), (100, 30, 70, 0.3),
            (100, 125, -25, 1.25), (0, 0, 0, 0), (0, -25, -25, 0),
        ]:
            with self.subTest(plan=plan, actual=actual):
                line = self.env['crossovered.budget.lines'].new({
                    'planned_amount': plan, 'practical_amount': actual,
                })
                self.assertAlmostEqual(line.remaining_amount, remaining)
                self.assertAlmostEqual(line.usage_rate, rate)

    def test_project_labels(self):
        # 本地启用中文时检查预算和库存沿用相同的项目名称。
        if not self.env['res.lang']._lang_get('zh_CN'):
            self.skipTest('Chinese is not installed')
        for model, name in [('stock.picking', 'pz_project_id'),
                            ('crossovered.budget.lines', 'analytic_account_id')]:
            info = self.env[model].with_context(lang='zh_CN').fields_get([name])
            self.assertEqual(info[name]['string'], '项目分析')

    def test_simplified_views(self):
        # 核对合并后的视图，覆盖内嵌子表单、可选列和统计视图，原生模型字段仍保留。
        lines = self.env['crossovered.budget.lines']
        removed = {'paid_date', 'theoritical_amount', 'percentage'}
        self.assertTrue(removed.issubset(lines._fields))
        date = lines.fields_get(['paid_date'])['paid_date']
        self.assertFalse(date['sortable'])
        self.assertFalse(date['searchable'])
        for view in ('crossovered_budget_view_form', 'view_account_analytic_account_form_inherit_budget',
                     'view_crossovered_budget_line_tree', 'view_crossovered_budget_line_form',
                     'view_crossovered_budget_line_pivot', 'view_crossovered_budget_line_graph'):
            with self.subTest(view=view):
                arch = self.env.ref('account_budget.' + view)._get_combined_arch()
                names = set(arch.xpath("//field/@name"))
                self.assertFalse(removed & names)
                self.assertTrue({'planned_amount', 'practical_amount'} <= names)
                if arch.tag in ('tree', 'form'):
                    self.assertTrue({'remaining_amount', 'usage_rate'} <= names)
