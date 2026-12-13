{
    'name': 'Pengzhan Base',
    'summary': 'Product category hierarchy and multilingual inventory names',
    'version': '17.0.1.6.0',
    'category': 'Inventory/Inventory',
    'license': 'LGPL-3',
    'depends': ['stock', 'point_of_sale', 'purchase_stock', 'sms', 'stock_landed_costs'],
    'data': ['security/product_cost_security.xml',
             'data/partner_sequence.xml',
             'data/landed_cost_products.xml',
             'views/product_category_views.xml', 'views/product_views.xml',
             'views/stock_location_views.xml', 'views/res_partner_views.xml',
             'views/purchase_order_views.xml', 'views/stock_picking_views.xml'],
    'post_init_hook': 'post_init_hook',
    'assets': {
        'web.assets_backend': [
            'pengzhan_base/static/src/xml/email_entries.xml',
            'pengzhan_base/static/src/js/email_entries.js',
            'pengzhan_base/static/src/scss/email_entries.scss',
        ],
        'point_of_sale._assets_pos': [
            'pengzhan_base/static/src/xml/pos_email_entries.xml',
            'pengzhan_base/static/src/js/product_cost_visibility.js',
        ],
    },
    'installable': True,
    'application': False,
}
