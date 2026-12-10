# -*- coding: utf-8 -*-

{
    'name': 'Simplify Group Access',
    'version': '17.0.1.0.1',
    'summary': """Create rules for specific groups of users.""",
    'author': 'Yewhing',
    'license': 'OPL-1',
    'category': 'Yewhing Group',
    'website': 'https://www.yewhing.com',
    'description': """
        Create rules for specific groups of users.
        """,
    'depends': ['simplify_access_management'],
    'data': [
        'security/ir.model.access.csv',
        'security/access_security_rules.xml',
        'views/access_groups_view.xml',
        'views/access_management_view.xml',

    ],

    'sequence': 1,
    'application': False,
    'installable': True,
    'auto_install': False,
}
