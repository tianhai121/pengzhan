from odoo import fields, models, api, _
from odoo.http import request

class ir_ui_menu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def search(self, args, offset=0, limit=None, order=None):
        """按当前公司过滤菜单；整数菜单 ID 转为记录集后求差，再执行分页。"""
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

