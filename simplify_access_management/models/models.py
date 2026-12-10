from odoo import api, fields, models, tools, _
from odoo.exceptions import UserError, AccessError
from odoo.osv import expression
from odoo.tools.safe_eval import safe_eval
from odoo.addons.advanced_web_domain_widget.models.domain_prepare import prepare_domain_v2


class BaseModel(models.AbstractModel):
    _inherit = 'base'

    @api.model
    def _get_view_cache_key(self, view_id=None, view_type='form', **options):
        """动态视图依赖用户及公司，保留原生键并隔离各身份和公司上下文。"""
        key = super()._get_view_cache_key(view_id, view_type, **options)
        return key + (self.env.uid, self.env.su, self.env.company.id, tuple(self.env.companies.ids))

    @api.model
    def get_views(self, views, options=None):
        # 权限查询只解析模型 ID，避免普通用户关联搜索 ir.model 时触发技术模型 ACL。
        res = super().get_views(views, options)
        form_toolbar = res['views'].get('form', {}).get('toolbar') or False
        tree_toolbar = res['views'].get('list', {}).get('toolbar') or False
        remove_action = self.env['remove.action'].search(
            [('access_management_id.company_ids', 'in', self.env.company.id),
             ('access_management_id', 'in', self.env.user.access_management_ids.ids),
             ('model_id', '=', self.env['ir.model']._get_id(self._name) or 0)])
        if form_toolbar or tree_toolbar:
            remove_server_action = remove_action.mapped('server_action_ids.action_id').ids
            remove_print_action = remove_action.mapped('report_action_ids.action_id').ids
        if form_toolbar:
            if res['views']['form']['toolbar'].get('action', False):
                action = [rec for rec in res['views']['form']['toolbar']['action'] if
                          rec.get('id', False) not in remove_server_action]
                res['views']['form']['toolbar']['action'] = action
            if res['views']['form']['toolbar'].get('print', False):
                prints = [rec for rec in res['views']['form']['toolbar']['print'] if
                          rec.get('id', False) not in remove_print_action]
                res['views']['form']['toolbar']['print'] = prints
        if tree_toolbar:
            if res['views']['list']['toolbar'].get('action', False):
                action = [rec for rec in res['views']['list']['toolbar']['action'] if
                          rec.get('id', False) not in remove_server_action]
                res['views']['list']['toolbar']['action'] = action
            if res['views']['list']['toolbar'].get('print', False):
                prints = [rec for rec in res['views']['list']['toolbar']['print'] if
                          rec.get('id', False) not in remove_print_action]
                res['views']['list']['toolbar']['print'] = prints

        # views_keys = res['views'].keys()
        # for view in remove_action.mapped('view_data_ids.techname'):
        #     if view in views_keys:
        #         res['views'].pop(view)
        return res

    @api.model
    def load_views(self, views, options=None):
        # 权限查询只解析模型 ID，避免普通用户关联搜索 ir.model 时触发技术模型 ACL。
        actions_and_prints = []
        for access in self.env['remove.action'].search([('access_management_id.company_ids', 'in', self.env.company.id),
                                                        ('access_management_id', 'in',
                                                         self.env.user.access_management_ids.ids),
                                                        ('model_id', '=', self.env['ir.model']._get_id(self._name) or 0)]):
            actions_and_prints = actions_and_prints + access.mapped('report_action_ids.action_id').ids
            actions_and_prints = actions_and_prints + access.mapped('server_action_ids.action_id').ids
            for view_data in access.view_data_ids:
                for view_data_list in views:
                    if view_data.techname == view_data_list[1]:
                        views.pop(views.index(view_data_list))

        res = super(BaseModel, self).load_views(views, options=options)

        if 'fields_views' in res.keys():
            for view in ['list', 'form']:
                if view in res['fields_views'].keys():
                    if 'toolbar' in res['fields_views'][view].keys():
                        if 'print' in res['fields_views'][view]['toolbar'].keys():
                            prints = res['fields_views'][view]['toolbar']['print'][:]
                            for pri in prints:
                                if pri['id'] in actions_and_prints:
                                    res['fields_views'][view]['toolbar']['print'].remove(pri)
                        if 'print' in res['fields_views'][view]['toolbar'].keys():
                            action = res['fields_views'][view]['toolbar']['action'][:]
                            for act in action:
                                if act['id'] in actions_and_prints:
                                    res['fields_views'][view]['toolbar']['action'].remove(act)
        return res

    @api.model
    def _get_view(self, view_id=None, view_type='form', **options):
        # 权限查询只解析模型 ID，避免普通用户关联搜索 ir.model 时触发技术模型 ACL。
        arch, view = super()._get_view(view_id, view_type, **options)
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

            restrict_export = access_management_obj.search([('company_ids', 'in', self.env.company.id),
                                                            ('active', '=', True),
                                                            ('user_ids', 'in', self.env.user.id),
                                                            ('hide_export', '=', True)], limit=1).id

            if access_model_recs.filtered(lambda x: x.restrict_export) or restrict_export:
                doc = arch
                doc.attrib.update({'export_xlsx': 'false'})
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

    # @api.model
    # def fields_view_get(self, view_id=None, view_type='form', toolbar=False, submenu=False):
    #     res = super().fields_view_get(view_id, view_type, toolbar, submenu)
    #     access_management_obj = self.env['access.management']
    #     cids = request.httprequest.cookies.get('cids') and request.httprequest.cookies.get('cids').split(',')[0] or request.env.company.id
    #     readonly_access_id = access_management_obj.search([('company_ids','in',int(cids)),('active','=',True),('user_ids','in',self.env.user.id),('readonly','=',True)])

    #     access_recs = self.env['access.domain.ah'].search([('access_management_id.company_ids','in',self.env.company.id),('access_management_id.user_ids','in',self.env.user.id),('access_management_id.active','=',True),('model_id.model','=',res['model'])])
    #     access_model_recs = self.env['remove.action'].search([('access_management_id.company_ids','in',self.env.company.id),('access_management_id.user_ids','in',self.env.user.id),('access_management_id.active','=',True),('model_id.model','=',res['model'])])

    #     if view_type == 'form':
    #         # access_fields_recs = self.env['hide.field'].search([('access_management_id.company_ids','in',self.env.company.id),('access_management_id.user_ids','in',self.env.user.id),('access_management_id.active','=',True),('model_id.model','=',res['model']),('external_link','=',True)])
    #         # if access_fields_recs:
    #         #     doc = etree.XML(res['arch'])
    #         #     for field in access_fields_recs.mapped('field_id'):
    #         #         if field.ttype in ['many2many','many2one']:
    #         #             for field_ele in doc.xpath("//field[@name='" + field.name + "']"):
    #         #                 options = 'options' in field_ele.attrib.keys() and field_ele.attrib['options'] or "{}"
    #         #                 options = ast.literal_eval(options)
    #         #                 options.update({'no_create': True,'no_create_edit':True,'no_open':True})
    #         #                 field_ele.attrib.update({'options':str(options)})
    #         #     res['arch'] = etree.tostring(doc, encoding='unicode')        
    #         if access_management_obj.search([('company_ids','in',self.env.company.id),('active','=',True),('user_ids','in',self.env.user.id),('hide_chatter','=',True)],limit=1).id  or self.env['remove.action'].search([('access_management_id.company_ids','in',self.env.company.id),('access_management_id.active','=',True),('access_management_id.user_ids','in',self.env.user.id),('model_id.model','=',res['model']),('restrict_chatter','=',True)],limit=1):
    #             doc = etree.XML(res['arch'])
    #             for div in doc.xpath("//div[@class='oe_chatter']"):
    #                     div.getparent().remove(div)
    #             res['arch'] = etree.tostring(doc, encoding='unicode')

    #     if readonly_access_id:
    #         if view_type == 'form':
    #             doc = etree.XML(res['arch'])
    #             doc.attrib.update({'create':'false', 'delete':'false','edit':'false'})

    #             res['arch'] = etree.tostring(doc, encoding='unicode')
    #         if view_type == 'tree':
    #             doc = etree.XML(res['arch'])
    #             doc.attrib.update({'create':'false', 'delete':'false','edit':'false'})

    #             res['arch'] = etree.tostring(doc, encoding='unicode')

    #         if view_type == 'kanban':
    #             doc = etree.XML(res['arch'])
    #             doc.attrib.update({'create':'false', 'delete':'false','edit':'false'})

    #             res['arch'] = etree.tostring(doc, encoding='unicode').replace('&amp;quot;','&quot;')

    #     else:

    #         if access_model_recs:
    #             delete = 'true'
    #             edit = 'true'
    #             create = 'true'
    #             for access_model in access_model_recs:
    #                 if access_model.restrict_create:
    #                     create = 'false'
    #                 if access_model.restrict_edit:
    #                     edit = 'false'
    #                 if access_model.restrict_delete:
    #                     delete = 'false'

    #             if view_type == 'form':
    #                 doc = etree.XML(res['arch'])
    #                 doc.attrib.update({'create':create, 'delete':delete,'edit':edit})

    #                 res['arch'] = etree.tostring(doc, encoding='unicode')
    #             if view_type == 'tree':
    #                 doc = etree.XML(res['arch'])
    #                 doc.attrib.update({'create':create, 'delete':delete,'edit':edit})

    #                 res['arch'] = etree.tostring(doc, encoding='unicode')

    #             if view_type == 'kanban':
    #                 doc = etree.XML(res['arch'])
    #                 doc.attrib.update({'create':create, 'delete':delete,'edit':edit})

    #                 res['arch'] = etree.tostring(doc, encoding='unicode')

    #         if access_recs:
    #             delete = 'false'
    #             edit = 'false'
    #             create = 'false'
    #             for access_rec in access_recs:
    #                 if access_rec.create_right:
    #                     create = 'true'
    #                 if access_rec.write_right:
    #                     edit = 'true'
    #                 if access_rec.delete_right:
    #                     delete = 'true'

    #             if view_type == 'form':
    #                 doc = etree.XML(res['arch'])
    #                 doc.attrib.update({'create':create, 'delete':delete,'edit':edit})

    #                 res['arch'] = etree.tostring(doc, encoding='unicode')
    #             if view_type == 'tree':
    #                 doc = etree.XML(res['arch'])
    #                 doc.attrib.update({'create':create, 'delete':delete,'edit':edit})

    #                 res['arch'] = etree.tostring(doc, encoding='unicode')

    #             if view_type == 'kanban':
    #                 doc = etree.XML(res['arch'])
    #                 doc.attrib.update({'create':create, 'delete':delete,'edit':edit})

    #                 res['arch'] = etree.tostring(doc, encoding='unicode').replace('&amp;quot;','&quot;')
    #     return res

    def _check_security_configuration_write(self, values=None):
        """保护配置模型及反向关联入口；普通用户不能修改本人权限分配。"""
        from .ir_rule import SECURITY_MODELS
        protected_fields = {
            'res.users': {'access_management_ids'},
            'pos.config': {'pos_access_ids'},
        }
        protected = self._name in SECURITY_MODELS or bool(
            set(values or {}) & protected_fields.get(self._name, set()))
        if protected and not self.env.su and not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only system administrators may change access configuration.'))

    @api.model_create_multi
    def create(self, vals_list):
        """创建配置先检查管理员权限；成功后清除权限和菜单缓存。"""
        for vals in vals_list:
            self._check_security_configuration_write(vals)
        records = super().create(vals_list)
        self._clear_access_security_cache()
        return records

    def write(self, vals):
        """保护配置及关联字段写入，确保撤权后不沿用旧授权缓存。"""
        self._check_security_configuration_write(vals)
        result = super().write(vals)
        self._clear_access_security_cache()
        return result

    def unlink(self):
        """删除规则前校验管理员权限，删除成功后清除缓存。"""
        self._check_security_configuration_write()
        result = super().unlink()
        self._clear_access_security_cache()
        return result

    def _clear_access_security_cache(self):
        """规则或身份变更同时失效权限和视图模板，并沿用原生跨进程失效通知。"""
        from .ir_rule import SECURITY_MODELS
        if self._name in SECURITY_MODELS or self._name in {'res.users', 'res.groups', 'pos.config'}:
            self.env.registry.clear_cache('default', 'templates')
