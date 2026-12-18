{
    'name': 'Pengzhan Inventory',
    'version': '17.0.1.11.0',
    'category': 'Inventory/Inventory',
    'license': 'LGPL-3',
    'depends': ['purchase_stock', 'stock_account', 'pengzhan_base'],
    'data': ['security/ir.model.access.csv', 'security/project.xml',
             'views/valuation.xml', 'views/project.xml', 'views/material_report.xml',
             'views/transfer_approval.xml', 'views/container.xml', 'views/storage.xml'],
    'assets': {'web.assets_backend': ['pz_stock/static/src/transfer_product.js']},
    'installable': True,
    'application': False,
}
