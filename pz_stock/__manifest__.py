{
    'name': 'Pengzhan Inventory',
    'version': '17.0.1.3.0',
    'category': 'Inventory/Inventory',
    'license': 'LGPL-3',
    'depends': ['purchase_stock', 'stock_account', 'pengzhan_base'],
    'data': ['security/ir.model.access.csv', 'security/project.xml',
             'data/project_types.xml', 'views/valuation.xml', 'views/project.xml', 'views/material_report.xml'],
    'installable': True,
    'application': False,
}
