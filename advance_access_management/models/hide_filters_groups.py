from odoo import fields,models,api,_
from lxml import etree

class hide_filters_groups(models.Model):
    _inherit = 'hide.filters.groups'

    restrict_custom_filter = fields.Boolean()
    restrict_custom_group = fields.Boolean()