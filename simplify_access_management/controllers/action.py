from odoo.addons.web.controllers.utils import ensure_db
from odoo.addons.web.controllers.action import Action
from odoo.addons.web.controllers.home import Home
from odoo.tools.translate import _
from odoo.http import request
from odoo.exceptions import UserError
from odoo import http

class Action(Action):

    def _filter_hidden_views(self, views, hidden_types):
        """比较时将 tree/list 视为同类，保留返回类型及顺序，并移除全部匹配视图。"""
        hidden_types = {'list' if kind == 'tree' else kind for kind in hidden_types}
        return [view for view in views
                if ('list' if view[1] == 'tree' else view[1]) not in hidden_types]
    
    @http.route('/web/action/run', type='json', auth="user")
    def run(self, action_id, context=None):
        """先执行原生动作，对窗口结果应用本人视图限制并兼容 tree/list。"""
        res = super(Action,self).run(action_id, context)
        # 客户端仪表板、URL、关闭动作不提供业务模型，不能把空值传入模型查询。
        if (not isinstance(res, dict) or res.get('type') != 'ir.actions.act_window'
                or not isinstance(res.get('res_model'), str) or not res['res_model'].strip()):
            return res
        actions_and_prints = []
        if res:
            for access in request.env['remove.action'].search([('access_management_id.company_ids','in',request.env.company.id),('access_management_id','in',request.env.user.access_management_ids.ids),('model_id', '=', request.env['ir.model']._get_id(res.get('res_model')) or 0)]):
                actions_and_prints = actions_and_prints + access.mapped('report_action_ids.action_id').ids
                actions_and_prints = actions_and_prints + access.mapped('server_action_ids.action_id').ids
                res['views'] = self._filter_hidden_views(res['views'], access.view_data_ids.mapped('techname'))
        return res
    
    @http.route('/web/action/load', type='json', auth="user")
    def load(self, action_id, additional_context=None):
        """先加载原生动作，对窗口应用当前公司及本人视图限制并兼容 tree/list。"""
        res = super(Action,self).load(action_id, additional_context=additional_context)
        # 非窗口动作交回原生流程，窗口动作仍使用原有权限查询和视图限制。
        if (not isinstance(res, dict) or res.get('type') != 'ir.actions.act_window'
                or not isinstance(res.get('res_model'), str) or not res['res_model'].strip()):
            return res
        if res:
            cids = request.env.company.id
            hidden_types = request.env['remove.action'].sudo().search([('view_data_ids','!=',False),('access_management_id.company_ids','in',int(cids)),('access_management_id','in',request.env.user.access_management_ids.ids),('model_id', '=', request.env['ir.model']._get_id(res.get('res_model')) or 0)]).mapped('view_data_ids.techname')
            res['views'] = self._filter_hidden_views(res.get('views', []), hidden_types)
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
