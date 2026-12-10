# -*- coding: utf-8 -*-

# from odoo import models, fields, api


# class mdc_access(models.Model):
#     _name = 'mdc_access.mdc_access'
#     _description = 'mdc_access.mdc_access'

#     name = fields.Char()
#     value = fields.Integer()
#     value2 = fields.Float(compute="_value_pc", store=True)
#     description = fields.Text()
#
#     @api.depends('value')
#     def _value_pc(self):
#         for record in self:
#             record.value2 = float(record.value) / 100

