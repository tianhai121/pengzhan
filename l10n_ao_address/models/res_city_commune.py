from odoo import fields, models


class ResCityCommune(models.Model):
    _name = 'res.city.commune'
    _description = 'Commune'
    _order = 'name, id'

    name = fields.Char(string='Name', required=True, translate=True)
    city_id = fields.Many2one('res.city', string='Municipality', required=True,
                              index=True, ondelete='restrict')
