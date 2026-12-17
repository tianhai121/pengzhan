from odoo import api, fields, models
from odoo.tools.translate import TranslationImporter


class BudgetLine(models.Model):
    _inherit = 'crossovered.budget.lines'

    remaining_amount = fields.Monetary(
        string='Remaining Budget', compute='_compute_budget_usage', group_operator=False)
    usage_rate = fields.Float(
        string='Budget Usage Rate', compute='_compute_budget_usage', group_operator=False)

    @api.model
    def fields_get(self, allfields=None, attributes=None):
        # 支付日期是存储字段，移除视图节点后仍会进入自定义筛选和分组候选。
        result = super().fields_get(allfields=allfields, attributes=attributes)
        date = result.get('paid_date', {})
        for attr in ('searchable', 'sortable', 'groupable'):
            if attr in date:
                date[attr] = False
        return result

    @api.depends('planned_amount', 'practical_amount')
    def _compute_budget_usage(self):
        # 支出按负数录入，退料以正数冲回；收入按正数录入，超出目标时保留差额符号。
        for line in self:
            plan = line.planned_amount
            actual = line.practical_amount
            line.remaining_amount = actual - plan if plan <= 0 else plan - actual
            line.usage_rate = actual / plan if plan else 0.0

    @api.model
    def _load_project_labels(self):
        # 仅覆盖本模块中文词条列出的标题，普通模块升级默认不会替换官方已有翻译。
        if self.env['res.lang']._lang_get('zh_CN'):
            importer = TranslationImporter(self.env.cr, verbose=False)
            importer.load_file('pz_budget/i18n/zh_CN.po', 'zh_CN')
            importer.save(overwrite=True)
