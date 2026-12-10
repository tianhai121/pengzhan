# -*- coding: utf-8 -*-
{
    'name': "mdc_access",

    'summary': "Short (1 phrase/line) summary of the module's purpose",

    'description': """
Long description of module's purpose
    """,

    'author': "Yewhing",
    'website': "https://www.yewhing.com",

    # Categories can be used to filter modules in modules listing
    # Check https://github.com/odoo/odoo/blob/15.0/odoo/addons/base/data/ir_module_category_data.xml
    # for the full list
    'category': 'Yewhing Group',
    'version': '0.1',
    'license': 'LGPL-3',

    # any module necessary for this one to work correctly
    'depends': ['simplify_access_management', 'simplify_pos_access_management'],

    # always loaded
    'data': [
        # 'security/ir.model.access.csv',
        'views/access_management_views.xml',
        'views/templates.xml',
    ],
    # only loaded in demonstration mode
    'demo': [
        'demo/demo.xml',
    ],

    'sequence': 1,
    'application': False,
    'installable': True,
    'auto_install': False,
}

