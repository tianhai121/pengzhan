from lxml import etree
from psycopg2 import IntegrityError

from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger
from odoo.tools.safe_eval import safe_eval


@tagged('post_install', '-at_install')
class TestPartnerIdentity(TransactionCase):

    def test_sequence_defaults_copy_and_archive(self):
        # 批量创建、复制和子联系人均生成独立编号；客户使用不同税号，类型修改与归档不改编号。
        Partner = self.env['res.partner']
        partners = Partner.create([{'name': 'Identity Customer', 'vat': '5000000101'},
                                   {'name': 'Identity Supplier', 'partner_type': 'supplier'}])
        self.assertEqual(partners[0].partner_type, 'customer')
        self.assertEqual(partners[1].partner_type, 'supplier')
        for partner in partners:
            self.assertRegex(partner.partner_code, r'^P\d{6,}$')
        child = Partner.create({'name': 'Identity Child', 'parent_id': partners[1].id, 'partner_type': 'other'})
        duplicate = partners[0].copy({'vat': '5000000102'})
        self.assertEqual(len(set((partners | child | duplicate).mapped('partner_code'))), 4)
        code = partners[0].partner_code
        partners[0].write({'partner_type': 'other', 'active': False})
        partners[0].action_unarchive()
        self.assertEqual(partners[0].partner_code, code)

    def test_unique_archived_and_backfill(self):
        # 归档仍占用编码；历史补齐包含归档记录，且重复补齐不改变已有分类和编号。
        Partner = self.env['res.partner']
        archived = Partner.create({'name': 'Identity Archived', 'active': False, 'vat': '5000000103'})
        with self.assertRaises(IntegrityError), self.cr.savepoint(), mute_logger('odoo.sql_db'):
            Partner.create({'name': 'Identity Collision', 'partner_code': archived.partner_code, 'partner_type': 'other'})
            self.env.flush_all()
        archived.flush_recordset()
        self.cr.execute('UPDATE res_partner SET partner_code = NULL WHERE id = %s', [archived.id])
        archived.invalidate_recordset(['partner_code'])
        Partner._backfill_partner_identity()
        self.assertEqual(archived.partner_type, 'other')
        code = archived.partner_code
        self.assertTrue(code)
        archived.partner_type = 'supplier'
        Partner._backfill_partner_identity()
        self.assertEqual(archived.partner_code, code)
        self.assertEqual(archived.partner_type, 'supplier')

    def test_purchase_domain_and_ui_only(self):
        # 采购页面同时限制供应商类型与公司范围，ORM 仍允许其他类型，保留已确认的页面限定。
        Partner = self.env['res.partner']
        customer = Partner.create({'name': 'Identity Non Supplier', 'vat': '5000000104'})
        supplier = Partner.create({'name': 'Identity Vendor', 'partner_type': 'supplier'})
        order = self.env['purchase.order'].create({'partner_id': customer.id})
        self.assertEqual(order.partner_id, customer)
        view = self.env['purchase.order'].get_view(self.env.ref('purchase.purchase_order_form').id, 'form')
        arch = etree.fromstring(view['arch'])
        field = arch.xpath('//field[@name="partner_id"]')[0]
        domain = safe_eval(field.get('domain'), {'company_id': self.env.company.id})
        self.assertIn(('company_id', '=', self.env.company.id), domain)
        selected = Partner.search(domain + [('id', 'in', (customer | supplier).ids)])
        self.assertEqual(selected, supplier)
        form = etree.fromstring(Partner.get_view(self.env.ref('base.view_partner_form').id, 'form')['arch'])
        self.assertTrue(form.xpath('//field[@name="partner_type"]'))
        self.assertEqual(form.xpath('//field[@name="partner_code"]')[0].get('readonly'), '1')
