# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.
{
    'name': 'Angola - Accounting',
    'countries': ['ao'],
    'version': '17.0.1.4.2',
    'author': 'Paulo Matos',
    'website': 'https://github.com/batalhadematos',
    'category': 'Accounting/Localizations/Account Charts',
    'description': """
This is the module to manage the accounting chart for Angola in Odoo 17.
========================================================================

""",
    'images': ['static/description/module_image.png'],
    'depends': [
        'pengzhan_account',
    ],
    
    'data': [
        'views/account_account_view.xml',
    ],
    
    'demo': [],
    
    'auto_install': False,
    'module_type': 'official',
    'license': 'LGPL-3',
}
