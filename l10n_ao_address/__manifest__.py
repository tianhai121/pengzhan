{
    'name': 'Angola Partner Address',
    'summary': 'Country, province, municipality and commune selection with Angola reference data',
    'version': '17.0.1.1.0',
    'category': 'Localization',
    'license': 'LGPL-3',
    'depends': ['base_address_extended'],
    'data': [
        'security/ir.model.access.csv',
        'data/res_country_state_data.xml',
        'data/res_city_data.xml',
        'data/res_city_commune_data.xml',
        'views/res_partner_views.xml',
    ],
    'installable': True,
    'application': False,
}
