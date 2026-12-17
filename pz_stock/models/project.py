from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


# 保留历史类型表和外键，避免升级删除旧凭证对应的项目资料；不再初始化或维护类型。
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
        check_company=True, ondelete='restrict')
    active = fields.Boolean(default=True)

    _sql_constraints = [('code_company', 'unique(company_id, code)', 'Project type codes must be unique per company.')]


class AnalyticAccount(models.Model):
    _inherit = 'account.analytic.account'

    # 旧资料只读且不参与复制，普通分析账户不再要求项目类型、状态或指定科目。
    project_type_id = fields.Many2one('pz.project.type', string='Project Type', ondelete='restrict',
                                      readonly=True, copy=False)
    material_account_id = fields.Many2one('account.account', string='Material Debit Account',
                                          ondelete='restrict', readonly=True, copy=False)
    project_manager_id = fields.Many2one('res.users', string='Project Manager', readonly=True, copy=False)
    project_state = fields.Selection([('draft', 'Draft'), ('open', 'In Progress'),
                                      ('finished', 'Completed'), ('closed', 'Closed')],
                                     string='Project Status', readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        # 禁止直接调用或默认上下文把旧字段带入新账户。
        for name in ('project_type_id', 'material_account_id', 'project_manager_id', 'project_state'):
            if self.env.context.get('default_' + name) or any(vals.get(name) for vals in vals_list):
                raise ValidationError(_('Historical issue settings are read-only.'))
        return super().create(vals_list)

    def write(self, vals):
        # 保留历史项目的编辑权限边界，新分析账户沿用原生权限。
        if {'project_type_id', 'material_account_id', 'project_manager_id', 'project_state'} & vals.keys():
            raise ValidationError(_('Historical issue settings are read-only.'))
        if {'company_id', 'plan_id', 'name', 'code', 'active', 'partner_id'} & vals.keys():
            self._check_legacy_project_access()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _check_legacy_project_access(self):
        # 历史项目资料的编辑和删除仍限会计及管理员。
        if self.mapped('project_type_id') and not (
                self.env.su or self.env.user.has_group('account.group_account_user')
                or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Only accountants and administrators can maintain material projects.'))
