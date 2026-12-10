from odoo import models,fields,api,_

class ir_module_module(models.Model):
    _inherit = "ir.module.module"


    def button_immediate_uninstall(self):
        config_parameter_obj = self.env['ir.config_parameter'].sudo()
        if self.name == 'simplify_access_management':
            value = config_parameter_obj.search([('key','=','uninstall_simplify_access_management')],limit=1)
            if value:
                value.value = 'True'
            else:
                config_parameter_obj.create({'key':'uninstall_simplify_access_management','value':'True'})
            
        res = super(ir_module_module,self).button_immediate_uninstall()
        config_parameter_obj.search([('key','=','uninstall_simplify_access_management')],limit=1).unlink()

        return res

    def post_install_action_dup_hook(self, env):
        action_data_obj = env['action.data']
        menu_item_obj = env['menu.item']
        # 设置上下文为中文
        ctx = env.context.copy()
        ctx.update({'lang': 'zh_CN'})

        for action in env['ir.actions.actions'].with_context(ctx).search([]):
            action_obj = action_data_obj.search([('action_id', '=', action.id)], limit=1)
            if not action_obj:
                action_data_obj.create({'name': action.name, 'action_id': action.id})
            else:
                if action_obj.name != action.name:
                    action_obj.name = action.name
        for menu in env['ir.ui.menu'].with_context(ctx).search([]):
            menu_obj = menu_item_obj.search([('menu_id', '=', menu.id)], limit=1)
            if not menu_obj:
                menu_item_obj.create({'name': menu.display_name, 'menu_id': menu.id})
            else:
                if menu_obj.name != menu.display_name:
                    menu_obj.name = menu.display_name


    @api.model_create_multi
    def create(self, vals_list):
        res = super().create(vals_list)
        for r in res:
            if r.state == 'installed':
                r.post_install_action_dup_hook(r.env)
        return res

    def write(self, vals):
        res = super().write(vals)
        if 'state' in vals and vals['state'] == 'installed':
            self.post_install_action_dup_hook(self.env)
        return res


