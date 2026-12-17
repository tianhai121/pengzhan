from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


MATERIAL_TYPES = ('expense', 'expense_direct_cost', 'asset_fixed', 'asset_non_current', 'asset_current')
ACCOUNT_DOMAIN = "[('company_id', '=', company_id), ('deprecated', '=', False), ('account_type', 'in', %s)]" % (
    list(MATERIAL_TYPES),)


def check_account(account, company):
    # 允许财务按实际用途指定成本、费用或资产科目，禁止跨公司和停用科目。
    if (not account or account.company_id != company or account.deprecated
            or account.account_type not in MATERIAL_TYPES):
        raise ValidationError(_('Select an active material account for this company.'))


class ProjectType(models.Model):
    _name = 'pz.project.type'
    _description = 'Project Type'
    _order = 'code'
    _check_company_auto = True

    code = fields.Char(required=True)
    name = fields.Char(required=True, translate=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    default_material_account_id = fields.Many2one(
        'account.account', string='Default Material Debit Account', required=True,
        check_company=True, ondelete='restrict', domain=ACCOUNT_DOMAIN)
    active = fields.Boolean(default=True)

    _sql_constraints = [('code_company', 'unique(company_id, code)', 'Project type codes must be unique per company.')]

    @api.constrains('company_id', 'default_material_account_id')
    def _check_default_account(self):
        # 后台导入与界面选择共用同一科目校验。
        for record in self:
            check_account(record.default_material_account_id, record.company_id)

    @api.model
    def _init_project_types(self):
        # 仅在已有匹配科目的公司补缺；包括已归档的编码，升级不覆盖人工维护的配置。
        defaults = [
            ('GC', 'Contract Work', '对外工程', 'Empreitadas', '540100'),
            ('ZJ', 'Own Construction', '自建工程', 'Construção própria', '160400'),
            ('SC', 'Production', '生产加工', 'Produção', '500100'),
            ('ZZ', 'Manufacturing Overhead', '制造费用', 'Gastos gerais de fabrico', '510100'),
            ('XS', 'Selling Expenses', '销售费用', 'Despesas de vendas', '660100'),
            ('GL', 'Administrative Expenses', '管理费用', 'Despesas administrativas', '660200'),
        ]
        langs = dict(self.env['res.lang'].get_installed())
        for company in self.env['res.company'].search([('chart_template', '=', 'cn_large_bis')]):
            types = self.with_company(company).with_context(active_test=False, lang='en_US')
            existing = types.search([('company_id', '=', company.id)]).mapped('code')
            accounts = self.env['account.account'].with_company(company).search([
                ('company_id', '=', company.id), ('code', 'in', [row[-1] for row in defaults]),
                ('deprecated', '=', False), ('account_type', 'in', MATERIAL_TYPES)])
            by_code = {account.code: account for account in accounts}
            for code, name, zh, pt, number in defaults:
                if code in existing or number not in by_code:
                    continue
                record = types.create(dict(code=code, name=name, company_id=company.id,
                                           default_material_account_id=by_code[number].id))
                translations = {'zh_CN': zh, 'pt_AO': pt, 'pt_PT': pt}
                record.update_field_translations('name', {k: v for k, v in translations.items() if k in langs})


class AnalyticAccount(models.Model):
    _inherit = 'account.analytic.account'

    project_type_id = fields.Many2one('pz.project.type', string='Project Type', ondelete='restrict',
                                      domain="[('company_id', '=', company_id)]")
    material_account_id = fields.Many2one('account.account', string='Material Debit Account',
                                          domain=ACCOUNT_DOMAIN, ondelete='restrict')
    project_manager_id = fields.Many2one('res.users', string='Project Manager')
    project_state = fields.Selection([('draft', 'Draft'), ('open', 'In Progress'),
                                      ('finished', 'Completed'), ('closed', 'Closed')],
                                     string='Project Status', default='draft')

    @api.model
    def default_get(self, fields_list):
        # 专用菜单默认选中项目计划，不改其他分析账户的默认值。
        vals = super().default_get(fields_list)
        if self.env.context.get('pz_material_project') and 'plan_id' in fields_list:
            vals['plan_id'] = next(self.env['account.analytic.plan']._get_all_plans()).id
        return vals

    @api.onchange('project_type_id')
    def _onchange_material_account(self):
        # 仅切换类型时重置默认值，允许财务在项目上单独调整。
        self.material_account_id = self.project_type_id.default_material_account_id

    def _check_project_editor(self):
        # 原生分析会计组也能编辑分析账户，项目配置仅限财务和系统管理员。
        if not (self.env.su or self.env.user.has_group('account.group_account_user')
                or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only accountants and administrators can maintain material projects.'))

    @api.model_create_multi
    def create(self, vals_list):
        # 非界面创建也带出科目，并检查通过上下文默认值传入的类型。
        for vals in vals_list:
            type_id = vals.get('project_type_id', self.env.context.get('default_project_type_id'))
            if type_id:
                self._check_project_editor()
                vals.setdefault('material_account_id', self.env['pz.project.type'].browse(
                    type_id).default_material_account_id.id)
        return super().create(vals_list)

    def write(self, vals):
        # 保护已有项目的身份、状态和会计归属，不干预无关分析账户的普通编辑。
        if {'project_type_id', 'material_account_id', 'project_manager_id', 'project_state'} & vals.keys() or (
                {'company_id', 'plan_id', 'name', 'code', 'active', 'partner_id'} & vals.keys()
                and self.mapped('project_type_id')):
            self._check_project_editor()
        if 'project_type_id' in vals and 'material_account_id' not in vals:
            vals = dict(vals, material_account_id=self.env['pz.project.type'].browse(
                vals['project_type_id']).default_material_account_id.id)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _check_project_delete(self):
        # 防止通过原生分析账户入口删除项目。
        if self.mapped('project_type_id'):
            self._check_project_editor()

    @api.constrains('project_type_id', 'material_account_id', 'company_id', 'plan_id')
    def _check_material_project(self):
        # 项目必须绑定本公司类型、明细科目及原生项目计划，确保分析行写入正确维度。
        for project in self:
            if not project.project_type_id and not project.material_account_id:
                continue
            if (not project.company_id or project.company_id != project.project_type_id.company_id
                    or project.plan_id != next(self.env['account.analytic.plan']._get_all_plans())):
                raise ValidationError(_('Select a project type in the same company and use the Projects plan.'))
            check_account(project.material_account_id, project.company_id)
