from odoo import _, api, models
from odoo.exceptions import ValidationError


class ResUsers(models.Model):
    _inherit = 'res.users'

    @api.model_create_multi
    def create(self, vals_list):
        # 系统用户自动生成的联系人默认归为其他，显式指定的类型仍优先。
        users = super(ResUsers, self.with_context(default_partner_type='other')).create(vals_list)
        return users.with_env(self.env)

    @api.constrains('groups_id')
    def _check_one_user_type(self):
        # 保留用户类型互斥校验；不调用含错误日志的核心实现，避免权限组变更时报日志异常。
        user_types_category = self.env.ref('base.module_category_user_type', raise_if_not_found=False)
        user_types_groups = self.env['res.groups'].search(
            [('category_id', '=', user_types_category.id)]) if user_types_category else False
        if user_types_groups:
            if self._has_multiple_groups(user_types_groups.ids):
                raise ValidationError(_('The user cannot have more than one user types.'))
