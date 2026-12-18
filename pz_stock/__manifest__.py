{
    'name': 'Pengzhan Inventory',
    'version': '17.0.1.16.0',
    'category': 'Inventory/Inventory',
    'license': 'LGPL-3',
    'depends': ['purchase_stock', 'stock_account', 'pengzhan_base'],
    'data': ['security/ir.model.access.csv', 'security/project.xml',
             'views/storage.xml', 'views/valuation.xml', 'views/project.xml',
             'views/material_report.xml', 'views/transfer_approval.xml', 'data/import_charges.xml'],
    'assets': {'web.assets_backend': ['pz_stock/static/src/transfer_product.js']},
    'installable': True,
    'application': False,
}
