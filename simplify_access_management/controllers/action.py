from odoo.addons.web.controllers.utils import ensure_db
from odoo.addons.web.controllers.action import Action
from odoo.addons.web.controllers.home import Home
from odoo.tools.translate import _
from odoo.http import request
from odoo.exceptions import UserError
from odoo import http

class Action(Action):
    
    @http.route('/web/action/run', type='json', auth="user")
    def run(self, action_id, context=None):
        # 权限查询只解析模型 ID，避免普通用户关联搜索 ir.model 时触发技术模型 ACL。
        res = super(Action,self).run(action_id, context)
        actions_and_prints = []
        if res:
            for access in request.env['remove.action'].search([('access_management_id.company_ids','in',request.env.company.id),('access_management_id','in',request.env.user.access_management_ids.ids),('model_id', '=', request.env['ir.model']._get_id(res.get('res_model')) or 0)]):
                actions_and_prints = actions_and_prints + access.mapped('report_action_ids.action_id').ids
                actions_and_prints = actions_and_prints + access.mapped('server_action_ids.action_id').ids
                for view_data in access.view_data_ids:
                    for b_view in res['views']:
                        if b_view[1] == view_data.techname:
                            res['views'].pop(res['views'].index(b_view))
        return res
    
    @http.route('/web/action/load', type='json', auth="user")
    def load(self, action_id, additional_context=None):
        # 权限查询只解析模型 ID，避免普通用户关联搜索 ir.model 时触发技术模型 ACL。
        """在当前已验证公司的权限范围中限制动作视图。"""
        res = super(Action,self).load(action_id, additional_context=additional_context)
        if res:
            cids = request.env.company.id
            for view_data in set(request.env['remove.action'].sudo().search([('view_data_ids','!=',False),('access_management_id.company_ids','in',int(cids)),('access_management_id','in',request.env.user.access_management_ids.ids),('model_id', '=', request.env['ir.model']._get_id(res.get('res_model')) or 0)]).mapped('view_data_ids.techname')):
                for views_data_list in res.get('views'):
                    if view_data == views_data_list[1]:
                        res['views'].pop(res['views'].index(views_data_list))       
            if 'views' in res.keys() and not len(res.get('views')):
                raise UserError(_("You don't have the permission to access any views. Please contact to administrator."))
        return res
    

class Home(Home):

    @http.route('/web', type='http', auth="none")
    def web_client(self, s_action=None, **kw):
        """对已登录用户按服务端公司判断调试限制，匿名请求交由原生登录处理。"""
        ensure_db()
        if not request.session.uid:
            return super().web_client(s_action=s_action, **kw)
        # request.env['ir.ui.view'].flush_recordset()
        # request.env.flush_all()
        # request.env['ir.qweb'].clear_caches()
        # request.env['ir.actions.actions'].clear_caches()
        # request.env.registry.clear_cache()
        request.env.registry.clear_all_caches()
        
        user = request.env.user.browse(request.session.uid)
        # if len(user.company_ids) > 1:
        #     request.env['ir.ui.menu'].clear_caches()
        if not kw.get('debug') or kw.get('debug') != "0":
            cids = request.env.company.id
            access_management = request.env['access.management'].sudo().search([('active','=',True),('company_ids','in',int(cids)),('disable_debug_mode','=',True),('user_ids','in',user.id)],limit=1)
            if access_management.id:
                return request.redirect('/web?debug=0')
                # request.session.debug = '0'

        return super(Home, self).web_client(s_action=s_action, **kw)
