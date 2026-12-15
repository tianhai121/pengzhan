{
    'name': 'Electronic Invoicing',
    'version': '17.0.1.2.0',
    'summary': 'AGT configuration, authorized series and FT/FR/NC invoice upload',
    'category': 'Accounting',
    'license': 'LGPL-3',
    'depends': ['pengzhan_base', 'pengzhan_account', 'queue_job'],
    'external_dependencies': {'python': ['cryptography', 'requests', 'truststore']},
    'data': [
        'security/security.xml', 'security/ir.model.access.csv',
        'data/queue_job.xml', 'data/ir_cron.xml',
        'views/agt_config_views.xml', 'views/agt_submission_views.xml',
        'views/agt_series_views.xml', 'views/account_journal_views.xml',
        'views/account_move_views.xml', 'views/pos_config_views.xml',
        'views/product_views.xml', 'views/tax_views.xml', 'views/menu_views.xml',
    ],
    'installable': True,
    'application': True,
}
