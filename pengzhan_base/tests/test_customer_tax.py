from lxml import etree
from psycopg2 import IntegrityError

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger
from odoo.tools.safe_eval import safe_eval


@tagged('post_install', '-at_install')
class TestCustomerTax(TransactionCase):

    def test_customer_language_defaults_and_explicit_choices(self):
        # 客户默认葡语，显式语言及供应商/系统联系人默认行为保持不变。
        Partner = self.env['res.partner'].with_context(lang='en_US')
        self.assertEqual(Partner.default_get(['lang'])['lang'], 'pt_AO')
        self.assertEqual(Partner.with_context(default_partner_type='customer_supplier').default_get(['lang'])['lang'], 'pt_AO')
        self.assertEqual(Partner.with_context(default_partner_type='supplier').default_get(['lang'])['lang'], 'en_US')
        self.assertEqual(Partner.with_context(default_lang='zh_CN').default_get(['lang'])['lang'], 'zh_CN')
        customer = Partner.create({'name': 'Portuguese Default Test', 'vat': '5000000301'})
        self.assertEqual(customer.lang, 'pt_AO')
        both = Partner.create({'name': 'Portuguese Both Test', 'partner_type': 'customer_supplier', 'vat': '5000000302'})
        self.assertEqual(both.lang, 'pt_AO')
        explicit = Partner.create({'name': 'Explicit Language Test', 'vat': '5000000303', 'lang': 'en_US'})
        self.assertEqual(explicit.lang, 'en_US')
        customer.write({'lang': 'zh_CN'})
        self.assertEqual(customer.lang, 'zh_CN')

    def test_default_customer_data(self):
        # 安装及升级后的默认客户为公司，保留用户确认的名称、地址与税号。
        partner = self.env.ref('pengzhan_base.partner_client_final')
        self.assertEqual(partner.name, 'Client Final')
        self.assertTrue(partner.is_company)
        self.assertEqual(partner.vat, '999999999')
        self.assertEqual(partner.partner_type, 'customer')
        self.assertEqual(partner.country_id.code, 'AO')
        self.assertEqual(partner.street, 'Luanda')
        self.assertEqual(partner.zip, '0000')
        self.assertTrue(partner.partner_code)

    def test_required_tax_and_legacy_edit(self):
        # 新客户必填；历史缺税号客户可保留，但编辑及交易校验均要求补齐。
        Partner = self.env['res.partner']
        for kind in ('customer', 'customer_supplier'):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                Partner.create({'name': 'Missing Tax Test', 'partner_type': kind, 'vat': '   '})
        legacy = Partner.create({'name': 'Legacy Tax Test', 'partner_type': 'other'})
        legacy.flush_recordset()
        self.cr.execute("UPDATE res_partner SET partner_type = 'customer' WHERE id = %s", [legacy.id])
        legacy.invalidate_recordset(['partner_type'])
        with self.assertRaises(ValidationError), self.cr.savepoint():
            legacy.write({'name': 'Edited Legacy Tax Test'})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['sale.order'].create({'partner_id': legacy.id})
        with self.assertRaises(ValidationError):
            self.env['pos.order'].new({'partner_id': legacy.id})._check_partner_tax_id()
        legacy.write({'vat': '5000000201'})
        self.assertEqual(legacy.vat_unique_key, '5000000201')

    def test_tax_unique_normalization_archive_company_and_child(self):
        # 税号忽略首尾空格及大小写，归档、其他公司和子联系人都不能占用同一税号。
        Partner = self.env['res.partner']
        first = Partner.create({'name': 'Unique Tax Test', 'partner_type': 'other',
                                'country_id': False, 'vat': ' AbC123 ', 'active': False})
        self.assertEqual(first.vat_unique_key, 'ABC123')
        first.write({'vat_unique_key': False})
        self.assertEqual(first.vat_unique_key, 'ABC123')
        company = self.env['res.company'].create({'name': 'Tax Test Company'})
        with self.assertRaises(IntegrityError), self.cr.savepoint(), mute_logger('odoo.sql_db'):
            Partner.create({'name': 'Duplicate Tax Test', 'partner_type': 'supplier',
                            'country_id': False, 'vat': 'abc123', 'company_id': company.id,
                            'vat_unique_key': 'BYPASS'})
            self.env.flush_all()
        parent = Partner.create({'name': 'Parent Tax Test', 'is_company': True,
                                 'partner_type': 'customer', 'vat': '5000000202'})
        with self.assertRaises(IntegrityError), self.cr.savepoint(), mute_logger('odoo.sql_db'):
            Partner.create({'name': 'Child Tax Test', 'partner_type': 'other', 'parent_id': parent.id})
            self.env.flush_all()

    def test_customer_selection_and_pos_creation(self):
        # 销售和 POS 可选客户及双重身份；采购可选供应商及双重身份。
        Partner = self.env['res.partner']
        customer = Partner.create({'name': 'Selectable Customer', 'vat': '5000000203'})
        both = Partner.create({'name': 'Selectable Both', 'partner_type': 'customer_supplier', 'vat': '5000000204'})
        supplier = Partner.create({'name': 'Unselectable Supplier', 'partner_type': 'supplier'})
        other = Partner.create({'name': 'Unselectable Other', 'partner_type': 'other'})
        records = customer | both | supplier | other
        session = self.env['pos.session'].new({})
        result = session.get_pos_customers_by_params({'domain': [('id', 'in', records.ids)], 'fields': ['id']})
        self.assertEqual({row['id'] for row in result}, set((customer | both).ids))
        historical = session.get_pos_ui_res_partner_by_params({'domain': [('id', '=', supplier.id)], 'fields': ['id']})
        self.assertEqual([row['id'] for row in historical], supplier.ids)
        for model, view_id, expected in (
            ('sale.order', 'sale.view_order_form', customer | both),
            ('purchase.order', 'purchase.purchase_order_form', supplier | both),
        ):
            arch = etree.fromstring(self.env[model].get_view(self.env.ref(view_id).id, 'form')['arch'])
            domain = safe_eval(arch.xpath('//field[@name="partner_id"]')[0].get('domain'),
                               {'company_id': self.env.company.id})
            self.assertEqual(set(Partner.search(domain + [('id', 'in', records.ids)]).ids), set(expected.ids))
        with self.assertRaises(ValidationError), self.cr.savepoint():
            Partner.create_from_ui({'name': 'POS Missing Tax'})
        partner_id = Partner.create_from_ui({'name': 'POS With Tax', 'vat': '5000000205'})
        self.assertEqual(Partner.browse(partner_id).partner_type, 'customer')

    def test_automatic_system_contacts(self):
        # 新建系统用户和公司不要求客户税号，其自动联系人默认其他。
        user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'System Contact Test', 'login': 'test_system_contact_tax',
        })
        self.assertEqual(user.partner_id.partner_type, 'other')
        company = self.env['res.company'].create({'name': 'System Company Contact Test'})
        self.assertEqual(company.partner_id.partner_type, 'other')
