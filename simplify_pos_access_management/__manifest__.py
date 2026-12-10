# -*- coding: utf-8 -*-

{
    "name": "Simplify Pos Access Management | POS access rights | POS user access setup",
    "version": "17.0.2.0.1",
    "author": "Yewhing",
    "license": "OPL-1",
    'category': 'Yewhing Group',
    "website": "https://www.yewhing.com",
    "description": """
        All In One POS Access Management App.
    """,
    "summary": """All In One POS Access Management App.""",
    "depends": ["point_of_sale", "pos_sale"],
    "data": [
        "security/res_groups.xml",
        "security/ir.model.access.csv",
        'security/access_security_rules.xml',
        "views/point_of_sale_access_view.xml",
    ],
    "assets": {
        "point_of_sale._assets_pos": [
            "simplify_pos_access_management/static/src/js/ActionPadWidgetAccessPatch.js",
            "simplify_pos_access_management/static/src/js/DebugWidgetAccessPatch.js",
            "simplify_pos_access_management/static/src/js/PartnerListScreenAccessPatch.js",
            "simplify_pos_access_management/static/src/js/PartnerDetailsEdit.js",
            "simplify_pos_access_management/static/src/js/TicketScreenAccessPatch.js",
            "simplify_pos_access_management/static/src/js/NumpadWidgetAccessPatch.js",
            "simplify_pos_access_management/static/src/js/NavbarAccessPatch.js",
            "simplify_pos_access_management/static/src/js/ProductAccessPatch.js",
            "simplify_pos_access_management/static/src/js/PaymentScreenAccessPatch.js",
            "simplify_pos_access_management/static/src/js/PosActionButtonAccessPatch.js",
            "simplify_pos_access_management/static/src/js/ProductWidgetAccessPatch.js",
            "simplify_pos_access_management/static/src/xml/DebugWidgetAccessPatch.xml",
            "simplify_pos_access_management/static/src/xml/NavbarAccessPatch.xml",
            "simplify_pos_access_management/static/src/xml/ActionPadWidgetAccessPatch.xml",
            "simplify_pos_access_management/static/src/xml/PartnerListScreenAccessPatch.xml",
            "simplify_pos_access_management/static/src/xml/ProductAccessPatch.xml",
            "simplify_pos_access_management/static/src/xml/NumpadWidgetAccessPatch.xml",
            "simplify_pos_access_management/static/src/xml/PaymentScreenAccessPatch.xml",
            "simplify_pos_access_management/static/src/xml/PaymentValidateAccessPatch.xml",
            "simplify_pos_access_management/static/src/xml/PosActionButtonAccessPatch.xml",
            "simplify_pos_access_management/static/src/xml/TicketScreen.xml"
        ]
    },
    "sequence": 1,
    "installable": True,
    "application": False,
}
