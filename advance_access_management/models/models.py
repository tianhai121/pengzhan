from odoo import api, fields, models, tools, _
from odoo.exceptions import UserError, AccessError
from odoo.osv import expression
from odoo.tools.safe_eval import safe_eval
from odoo.http import request
from odoo.addons.simplify_access_management.models.models import BaseModel


# class Base(models.AbstractModel):
#     _inherit = 'base'

@api.model
def _get_view(self, view_id=None, view_type='form', **options):
    # 权限查询只解析模型 ID，避免普通用户关联搜索 ir.model 时触发技术模型 ACL。
    arch, view = super(BaseModel,self)._get_view(view_id, view_type, **options)
    access_management_obj = self.env['access.management']
    # cids = request.httprequest.cookies.get('cids') and request.httprequest.cookies.get('cids').split(',')[0] or request.env.company.id
    readonly_access_id = access_management_obj.search(
        [('company_ids', 'in', self.env.company.id), ('active', '=', True), ('user_ids', 'in', self.env.user.id),
            ('readonly', '=', True)])

    access_recs = self.env['access.domain.ah'].search(
        [('access_management_id.company_ids', 'in', self.env.company.id),
            ('access_management_id.user_ids', 'in', self.env.user.id), ('access_management_id.active', '=', True),
            ('model_id', '=', self.env['ir.model']._get_id(self._name) or 0)])

    access_model_recs = self.env['remove.action'].search(
        [('access_management_id.company_ids', 'in', self.env.company.id),
            ('access_management_id.user_ids', 'in', self.env.user.id),
            ('access_management_id.active', '=', True),
            ('model_id', '=', self.env['ir.model']._get_id(self._name) or 0)])
    if view_type == 'form':
        access_management_id = access_management_obj.search([('company_ids', 'in', self.env.company.id),
                                                                ('active', '=', True),
                                                                ('user_ids', 'in', self.env.user.id),
                                                                ('hide_chatter', '=', True)],
                                                            limit=1).id
        if access_management_id:
            for div in arch.xpath("//div[@class='oe_chatter']"):
                div.getparent().remove(div)
        else:
            if self.env['hide.chatter'].search([('access_management_id.company_ids', 'in', self.env.company.id),
                                                ('access_management_id.active', '=', True),
                                                ('access_management_id.user_ids', 'in', self.env.user.id),
                                                ('model_id', '=', self.env['ir.model']._get_id(self._name) or 0),
                                                ('hide_chatter', '=', True)],
                                                limit=1):

                for div in arch.xpath("//div[@class='oe_chatter']"):
                    div.getparent().remove(div)

    if view_type in ['kanban', 'tree']:
        restrict_import = access_management_obj.search([('company_ids', 'in', self.env.company.id),
                                                        ('active', '=', True),
                                                        ('user_ids', 'in', self.env.user.id),
                                                        ('hide_import', '=', True)], limit=1).id

        if access_model_recs.filtered(lambda x: x.restrict_import) or restrict_import:
            doc = arch
            doc.attrib.update({'import': 'false'})
            arch = doc

    if readonly_access_id:
        if view_type == 'form':
            arch.attrib.update({'create': 'false', 'delete': 'false', 'edit': 'false'})

        if view_type == 'tree':
            arch.attrib.update({'create': 'false', 'delete': 'false', 'edit': 'false'})

        if view_type == 'kanban':
            arch.attrib.update({'create': 'false', 'delete': 'false', 'edit': 'false'})

    else:

        if access_model_recs:
            delete = 'true'
            edit = 'true'
            create = 'true'
            for access_model in access_model_recs:
                if access_model_recs.view_ids:
                    for view in access_model_recs.view_ids:
                        if view.type == view_type:
                            if access_model.restrict_create:
                                create = 'false'
                            if access_model.restrict_edit:
                                edit = 'false'
                            if access_model.restrict_delete:
                                delete = 'false'
                            arch.attrib.update({'create': create, 'delete': delete, 'edit': edit})
                else :
                    if access_model.restrict_create:
                        create = 'false'
                    if access_model.restrict_edit:
                        edit = 'false'
                    if access_model.restrict_delete:
                        delete = 'false'
                    
                    if view_type == 'form':
                        arch.attrib.update({'create': create, 'delete': delete, 'edit': edit})

                    if view_type == 'tree':
                        arch.attrib.update({'create': create, 'delete': delete, 'edit': edit})

                    if view_type == 'kanban':
                        arch.attrib.update({'create': create, 'delete': delete, 'edit': edit})

        if access_recs:
            delete = 'false'
            edit = 'false'
            create = 'false'
            for access_rec in access_recs:
                if access_rec.create_right:
                    create = 'true'
                if access_rec.write_right:
                    edit = 'true'
                if access_rec.delete_right:
                    delete = 'true'

            if view_type == 'form':
                arch.attrib.update({'create': create, 'delete': delete, 'edit': edit})

            if view_type == 'tree':
                arch.attrib.update({'create': create, 'delete': delete, 'edit': edit})

            if view_type == 'kanban':
                arch.attrib.update({'create': create, 'delete': delete, 'edit': edit})

    return arch, view


BaseModel._get_view = _get_view
