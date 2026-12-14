from odoo import fields, models


AGT_OPERATION_TYPES = [
    ("SE", "Education service"),
    ("SS", "Health service"),
    ("STP", "Passenger transport service"),
    ("SR", "Royalty service"),
    ("SIF", "Financial or insurance intermediation"),
    ("SHS", "Hotel and similar service"),
    ("ST", "Telecommunication service"),
    ("SG", "General service"),
    ("TB", "Goods transfer"),
    ("AS", "Lease or sublease"),
    ("QT", "Quota"),
    ("RD", "Expense recharge"),
]


class ProductProduct(models.Model):
    _inherit = "product.product"

    agt_operation_type = fields.Selection(
        AGT_OPERATION_TYPES,
        string="AGT Operation Type",
        help="Electronic-invoice operation classification sent for this product.",
    )

    agt_discount_allocation = fields.Boolean(
        string="Allocate Negative Discount", groups="base.group_system",
        help="Allocate negative points or sales discount lines to eligible goods with the same taxes for AGT only.",
    )
    agt_discount_product_ids = fields.Many2many(
        "product.product", "agt_discount_eligible_product_rel", "discount_id", "product_id",
        string="Eligible Discount Products", groups="base.group_system",
        help="Leave empty for all positive lines with the same taxes. Select products for a restricted promotion.",
    )
