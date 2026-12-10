from odoo import api, models, _
from odoo.exceptions import AccessError


class ir_model_access(models.Model):
    _inherit = 'ir.model.access'

    @api.model
    def check(self, model, mode='read', raise_exception=True):
        """先执行原生 ACL；动态权限只能拒绝，不能替代原生授权。"""
        allowed = super().check(model, mode, raise_exception=raise_exception)
        if not allowed or self.env.su:
            return allowed
        rules = self.env['ir.rule']
        if not rules._access_security_enabled(model):
            return allowed
        denied = mode != 'read' and rules._access_security_readonly()
        entries = rules._access_security_entries(model)
        permission = {'read': 'read_right', 'create': 'create_right',
                      'write': 'write_right', 'unlink': 'delete_right'}[mode]
        if entries and not any(entry[permission] for entry in entries):
            denied = True
        if denied:
            if raise_exception:
                raise AccessError(_('Access management rules deny this operation.'))
            return False
        return allowed
