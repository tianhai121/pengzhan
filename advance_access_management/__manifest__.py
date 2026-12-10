# -*- coding: utf-8 -*-

{
    'name': 'Advance Access Management',
    'version': '17.0.1.0.1',
    'summary': """ Advance Access Management. """,
    'author': 'Yewhing',
    'license': 'OPL-1',
    'website': 'https://www.yewhing.com',
    'description': """ Advance Access Management. """,
    'category': 'Yewhing Group',
    'depends': ['simplify_access_management'],
    'data': [
        'security/ir.model.access.csv',
        'security/access_security_rules.xml',
        # 'views/access_domain_ah.xml',
        'views/access_management_view.xml',
    ],
    'assets': {
        'web.assets_backend': [
            '/advance_access_management/static/src/search_menu_patch/search_menu_patch.js',
            '/advance_access_management/static/src/search_menu_patch/search_menu_patch.xml',
            '/advance_access_management/static/src/search_menu_patch/pivot_grp_by_menu.js',
        ],

    },
    'sequence': 1,
    'application': False,
    'installable': True,
    'auto_install': False,
}
