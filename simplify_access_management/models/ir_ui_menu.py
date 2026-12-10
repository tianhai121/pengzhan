from odoo import fields, models, api, _
from odoo.http import request
from copy import deepcopy


# 仅服务端菜单加载期间跳过本模块过滤，RPC context 无法伪造此对象身份。
_MENU_LOADING = object()

class ir_ui_menu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def search(self, args, offset=0, limit=None, order=None):
        """按当前公司过滤菜单；整数菜单 ID 转为记录集后求差，再执行分页。"""
        if self.env.context.get('_access_menu_loading') is _MENU_LOADING:
            return super().search(args, offset=offset, limit=limit, order=order)
        ids = super(ir_ui_menu, self).search(args, offset=0, limit=None, order=order)
        user = self.env.user
        cids = self.env.company.id
        for menu_id in user.access_management_ids.filtered(
            lambda line: line.active and cids in line.company_ids.ids
        ).mapped('hide_menu_ids.menu_id'):
            ids -= self.browse(menu_id)
        if offset:
            ids = ids[offset:]
        if limit:
            ids = ids[:limit]
        return ids
        # return len(ids) if count else ids

    def _access_hidden_menu_ids(self):
        """只汇总本人当前公司启用配置，作为加载结果过滤条件。"""
        return set(self.env.user.access_management_ids.filtered(
            lambda rule: rule.active and self.env.company in rule.company_ids
        ).mapped('hide_menu_ids.menu_id'))

    @api.model
    def load_menus(self, debug):
        """缓存原生菜单后按当前公司过滤副本，保留上游继承并避免公司间串用。"""
        loader = self.with_context(_access_menu_loading=_MENU_LOADING)
        menus = deepcopy(super(ir_ui_menu, loader).load_menus(debug))
        hidden = self._access_hidden_menu_ids()
        # 从根开始保留可达节点；隐藏父菜单时其子菜单不能残留在加载结果中。
        pending = list(menus['root']['children'])
        visible = set()
        while pending:
            menu_id = pending.pop()
            if menu_id in hidden or menu_id in visible or menu_id not in menus:
                continue
            visible.add(menu_id)
            pending.extend(menus[menu_id]['children'])
        for menu_id in list(menus):
            if menu_id != 'root' and menu_id not in visible:
                del menus[menu_id]
        for menu in menus.values():
            menu['children'] = [child for child in menu['children'] if child in visible]
        return menus

    @api.model
    def load_menus_root(self):
        """根菜单同样在原生缓存外过滤副本，保持旧入口的公司隔离。"""
        loader = self.with_context(_access_menu_loading=_MENU_LOADING)
        root = deepcopy(super(ir_ui_menu, loader).load_menus_root())
        hidden = self._access_hidden_menu_ids()
        root['children'] = [menu for menu in root['children'] if menu['id'] not in hidden]
        root['all_menu_ids'] = [menu_id for menu_id in root['all_menu_ids'] if menu_id not in hidden]
        return root
    
    @api.model_create_multi
    def create(self, vals_list):
        res = super(ir_ui_menu, self).create(vals_list)
        menu_item_obj = self.env['menu.item']
        for record in res:
            menu_item_obj.create({'name':record.display_name,'menu_id':record.id})
        return res

    def unlink(self):
        menu_item_obj = self.env['menu.item']
        for record in self:
            menu_item_obj.search([('menu_id','=',record.id)]).unlink()
        return super(ir_ui_menu, self).unlink()

