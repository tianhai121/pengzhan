from odoo import models, SUPERUSER_ID, _
from odoo.tools.translate import _
import ast
from odoo.addons.simplify_access_management.models.ir_ui_view import ir_ui_view
from odoo.tools.safe_eval import safe_eval
from odoo.osv import expression
from odoo.exceptions import UserError, ValidationError
from lxml import etree

def prepare_attrs_string(self,node,field_attrs, model):
    field_attrs = ast.literal_eval(field_attrs)
    final_attrs = ""
    attrs_operator = False
    if not isinstance(field_attrs[0], tuple):
        if field_attrs[0] == '&':
                attrs_operator = 'and'
        elif field_attrs[0] == '|':
            attrs_operator = 'or'

    for attrs_tuple in field_attrs:
        if isinstance(attrs_tuple, tuple) or isinstance(attrs_tuple, list):
            field_x_path=("//field[@name='{field}']").format(field=attrs_tuple[0])
            has_field=node.xpath(field_x_path)
            if not has_field:
                elem = etree.Element(
                        "field",
                        {
                            "name": attrs_tuple[0],
                            "invisible": '1',
                        },
                    )
                node.xpath("//field[1]")[0].addnext(elem)
            set_env_user_and_company(self,attrs_tuple,model)
            if attrs_tuple[1] == '=':
                list_attrs = list(attrs_tuple)
                list_attrs[1] = '=='
                attrs_tuple = tuple(list_attrs)

            # if isinstance(attrs_tuple[2], list) or isinstance(attrs_tuple[2], int) or isinstance(attrs_tuple[2], str):
            # if not attrs_tuple[2] == False or attrs_tuple[2] == True:
                # attrs_list = list(attrs_tuple)
                # characters_to_replace = ["(", ")","[","]", "'",","]
                # value = attrs_list.pop()
                # attrs_list = str(attrs_list)
                # for char in characters_to_replace:
                #     if char == ',':
                #         attrs_list = attrs_list.replace(char, ' ')
                #     else :
                #         attrs_list = attrs_list.replace(char, '')

                # attrs = ("%s %s" %(attrs_list,value))
            if isinstance(attrs_tuple[2], str):
                attrs="{first_value} {operator} '{value}'".format(first_value=attrs_tuple[0],operator=attrs_tuple[1],value=attrs_tuple[2])
                if final_attrs:
                    if attrs_operator:
                        final_attrs += ' ' + attrs_operator + ' ' + attrs
                else : 
                    final_attrs += attrs

            elif isinstance(attrs_tuple[2], list) or isinstance(attrs_tuple[2], int):
                attrs="{first_value} {operator} {value}".format(first_value=attrs_tuple[0],operator=attrs_tuple[1],value=attrs_tuple[2])
                if final_attrs:
                    if attrs_operator:
                        final_attrs += ' ' + attrs_operator + ' ' + attrs
                else : 
                    final_attrs += attrs

            elif attrs_tuple[2] == False:
                attrs = ("not %s"%(attrs_tuple[0]))
                if final_attrs:
                    if attrs_operator:
                        final_attrs += ' ' + attrs_operator + ' ' + attrs
                else : 
                    final_attrs += attrs
            
            elif attrs_tuple[2] == True:
                attrs = ("%s"%(attrs_tuple[0]))
                if final_attrs:
                    if attrs_operator:
                        final_attrs += ' ' + attrs_operator + ' ' + attrs
                else : 
                    final_attrs += attrs
        
    return final_attrs

def set_env_user_and_company(self,domain_tuple,model):

    if isinstance(domain_tuple, tuple):
        list_attrs = list(domain_tuple)
        field_value = list_attrs[0]
        operator_value = list_attrs[1]
        value = list_attrs[2]
        left_value_split_list = field_value.split('.')
        model_string = model
        left_user = False
        left_company = False
        for field in left_value_split_list:
            left_user = False
            left_company = False
            model_obj = self.env[model_string]
            field_type = model_obj.fields_get()[field]['type']
            if field_type in ['many2one', 'many2many', 'one2many']:
                field_relation = model_obj.fields_get()[field]['relation']
                model_string = field_relation
                if model_string == 'res.users':
                    left_user = True
                if model_string == 'res.company':
                        left_company = True

        if left_user:
            if operator_value in ['in', 'not in']:
                if isinstance(value, list) and 0 in value:
                    zero_index = value.index(0)
                    value[zero_index] = self.env.user.id
        if left_company:
            if operator_value in ['in', 'not in']:
                if isinstance(value, list) and 0 in value:
                    zero_index = value.index(0)
                    value[zero_index] = self.env.company.id

def _postprocess_tag_field(self, node, name_manager, node_info):
    # 权限查询只解析模型 ID，避免普通用户关联搜索 ir.model 时触发技术模型 ACL。
    super(ir_ui_view,self)._postprocess_tag_field(node, name_manager, node_info)
    try:
        hide_field_obj = self.env['hide.field'].sudo()
        field_conditional_obj = self.env['field.conditional.access'].sudo()

        if node.tag == 'field' or node.tag == 'label':
            
            for hide_field in hide_field_obj.search(
                    [('access_management_id.company_ids', 'in', self.env.company.id),
                        ('model_id', '=', self.env['ir.model']._get_id(name_manager.model._name) or 0), ('access_management_id.active', '=', True),
                        ('access_management_id.user_ids', 'in', self._uid)]):
                for field_id in hide_field.field_id:
                    if (node.tag == 'field' and node.get('name') == field_id.name) or (
                            node.tag == 'label' and 'for' in node.attrib.keys() and node.attrib[
                        'for'] == field_id.name):
                        if hide_field.external_link:
                            options_dict = {}
                            if 'widget' in node.attrib.keys():
                                if node.attrib['widget'] == 'product_configurator' or node.attrib['widget'] == 'many2one_avatar_user':
                                    del node.attrib['widget']

                            if 'options' in node.attrib.keys():
                                options_dict = ast.literal_eval(node.attrib['options'])
                                options_dict.update({"no_open": True})
                                node.attrib['options'] = str(options_dict)
                            else:
                                node.attrib['options'] = str({"no_open": True})
                            # node.attrib.update({'can_create': 'false', 'can_write': 'false','no_open':'true'})
                                
                        if hide_field.create_option:
                            options_dict = {}
                            if 'options' in node.attrib.keys():
                                options_dict = ast.literal_eval(node.attrib['options'])
                                options_dict.update({"no_create": True})
                                node.attrib['options'] = str(options_dict)
                            else:
                                node.attrib['options'] = str({"no_create": True})

                        if hide_field.edit_option:
                            options_dict = {}
                            if 'options' in node.attrib.keys():
                                options_dict = ast.literal_eval(node.attrib['options'])
                                options_dict.update({"no_edit": True})
                                node.attrib['options'] = str(options_dict)
                            else:
                                node.attrib['options'] = str({"no_edit": True})

                        if hide_field.invisible:
                            node_info['column_invisible'] = True
                            node.set('column_invisible', 'True')
                            node_info['invisible'] = True
                            node.set('invisible', '1')
                        if hide_field.readonly:
                            node_info['readonly'] = True
                            node.set('readonly', '1')
                            node.set('force_save', '1')
                        if hide_field.required:
                            node_info['required'] = True
                            node.set('required', '1')
            
            for field_conditional in field_conditional_obj.search([('access_management_id.company_ids','in',self.env.company.id),('model_id', '=', self.env['ir.model']._get_id(name_manager.model._name) or 0),('access_management_id.active','=',True),('access_management_id.user_ids','in',self._uid)]):
                
                if (node.tag == 'field' and node.get('name') == field_conditional.attrs_field_id.name and node_info.get('view_type') != 'search'):
                        
                    if field_conditional.apply_attrs and field_conditional.field_attrs:
                        final_attrs = prepare_attrs_string(self,node,field_conditional.field_attrs, name_manager.model._name)

                        if field_conditional.attrs_type == 'invisible':
                            if 'invisible' in node.attrib.keys():
                                default_field_attrs = node.attrib['invisible']
                                if not default_field_attrs == '1':
                                    node.attrib['invisible'] = default_field_attrs + ' ' +'or' + ' ' + final_attrs
                                else :
                                    node.attrib['invisible'] = final_attrs
                            else :
                                node.attrib['invisible'] = final_attrs

                        if field_conditional.attrs_type == 'readonly':
                            if 'readonly' in node.attrib.keys():
                                default_field_attrs = node.attrib['readonly']
                                if not default_field_attrs == '1':
                                    node.attrib['readonly'] = default_field_attrs + 'or' + ' ' + final_attrs
                                else :
                                    node.attrib['readonly'] = final_attrs
                            else :
                                node.attrib['readonly'] = final_attrs

                        if field_conditional.attrs_type == 'required':
                            if 'required' in node.attrib.keys():
                                default_field_attrs = node.attrib['required']
                                if not default_field_attrs == '1':
                                    node.attrib['required'] = default_field_attrs + 'or' + ' ' + final_attrs
                                else:
                                    node.attrib['required'] = final_attrs
                            else :
                                node.attrib['required'] = final_attrs

                        pass
                if (node.tag == 'field' and node.get('name') == field_conditional.domain_field_id.name and node_info.get('view_type') != 'search'):

                    if field_conditional.apply_field_domain and field_conditional.field_domain:
                        domain = ast.literal_eval(field_conditional.field_domain.strip())
                        field_domain = []
                        model_obj = self.env[name_manager.model._name]
                        domain_field_type = model_obj.fields_get()[field_conditional.domain_field_id.name]['type']
                        domain_field_type_relation =  model_obj.fields_get()[field_conditional.domain_field_id.name]['relation']
                        domain_field_type_relation_obj = self.env[domain_field_type_relation]
                        for dom in domain:
                            if isinstance(dom, tuple):
                                field_type = domain_field_type_relation_obj.fields_get()[dom[0]]['type']
                                if field_type in ['many2one', 'many2many', 'one2many']:
                                    dom_list = list(dom)
                                    operator_value = dom_list[1]
                                    value = dom_list[2]
                                    field_relation = domain_field_type_relation_obj.fields_get()[dom_list[0]]['relation']
                                    model_string = field_relation
                                    if model_string == 'res.users':
                                        if operator_value in ['in', 'not in']:
                                            if isinstance(value, list) and 0 in value:
                                                zero_index = value.index(0)
                                                value[zero_index] = self.env.user.id
                                    if model_string == 'res.company':
                                        if operator_value in ['in', 'not in']:
                                            if isinstance(value, list) and 0 in value:
                                                zero_index = value.index(0)
                                                value[zero_index] = self.env.company.id

                                field_domain.append(dom)
                            else :
                                field_domain.append(dom)
                        if field_domain:
                            if 'domain' not in node.attrib.keys():
                                node.attrib['domain']=str(field_domain)
                            else :
                                default_domain = ast.literal_eval(node.attrib['domain'].strip())
                                default_domain += field_domain
                                node.attrib['domain'] = str(default_domain)

    except Exception:
        pass

def _postprocess_tag_label(self, node, name_manager, node_info):
    # 权限查询只解析模型 ID，避免普通用户关联搜索 ir.model 时触发技术模型 ACL。
    postprocessor = getattr(super(ir_ui_view, self), '_postprocess_tag_label', False)
    hide_field_obj = self.env['hide.field'].sudo()
    field_conditional_obj = self.env['field.conditional.access'].sudo()
    if postprocessor:
        super(ir_ui_view, self)._postprocess_tag_label(node, name_manager, node_info)
        if node.get('for'):
            for hide_field in hide_field_obj.search([('access_management_id.company_ids','in',self.env.company.id),('model_id', '=', self.env['ir.model']._get_id(name_manager.model._name) or 0),('access_management_id.active','=',True),('access_management_id.user_ids','in',self._uid)]):
                for field_id in hide_field.field_id:
                    if node.get('for') == field_id.name and node.get('string') == field_id.field_description:
                        node_info['modifiers']['invisible'] = True
                        node.set('invisible', '1')

            for field_conditional in field_conditional_obj.search([('access_management_id.company_ids','in',self.env.company.id),('model_id', '=', self.env['ir.model']._get_id(name_manager.model._name) or 0),('access_management_id.active','=',True),('access_management_id.user_ids','in',self._uid)]):
                
                if node.get('for') == field_conditional.attrs_field_id.name and node.get('string') == field_conditional.attrs_field_id.field_description:
                    if field_conditional.apply_attrs and field_conditional.field_attrs:
                        # pass
                        final_attrs = prepare_attrs_string(self,node,field_conditional.field_attrs, name_manager.model._name)

                        if 'invisible' in node.attrib.keys():
                            if field_conditional.attrs_type == 'invisible':
                                default_field_attrs = node.attrib['invisible']
                                if not default_field_attrs == '1':
                                    node.attrib['invisible'] = default_field_attrs + 'or' + ' ' + final_attrs
                                else :
                                    node.attrib['invisible'] = final_attrs
                        else :
                            node.attrib['invisible'] = final_attrs

ir_ui_view._postprocess_tag_field = _postprocess_tag_field
ir_ui_view._postprocess_tag_label = _postprocess_tag_label




    