{
    'name': 'Pengzhan Accounting',
    'version': '17.0.1.1.2',
    'license': 'LGPL-3',
    'category': 'Accounting/Accounting',
    'depends': ['l10n_cn', 'stock_account', 'account_reports'],
    'data': ['data/res_country_data.xml', 'views/account_move_views.xml'],
    'assets': {
        'web.assets_backend': ['pengzhan_account/static/src/xml/analytic_groupby.xml'],
    },
}
