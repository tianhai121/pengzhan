# -*- coding: utf-8 -*-
# from odoo import http


# class MdcAccess(http.Controller):
#     @http.route('/mdc_access/mdc_access', auth='public')
#     def index(self, **kw):
#         return "Hello, world"

#     @http.route('/mdc_access/mdc_access/objects', auth='public')
#     def list(self, **kw):
#         return http.request.render('mdc_access.listing', {
#             'root': '/mdc_access/mdc_access',
#             'objects': http.request.env['mdc_access.mdc_access'].search([]),
#         })

#     @http.route('/mdc_access/mdc_access/objects/<model("mdc_access.mdc_access"):obj>', auth='public')
#     def object(self, obj, **kw):
#         return http.request.render('mdc_access.object', {
#             'object': obj
#         })

