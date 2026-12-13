from lxml import etree
from psycopg2 import IntegrityError

from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger


@tagged('post_install', '-at_install')
class TestStockNames(TransactionCase):

    @classmethod
    def setUpClass(cls):
        # 仅创建事务内测试记录；覆盖多语言路径、搜索及仓库标识保护。
        super().setUpClass()
        for lang in ('zh_CN', 'pt_PT', 'pt_AO'):
            cls.env['res.lang']._activate_lang(lang)
        cls.Location = cls.env['stock.location']
        cls.root = cls.Location.create({'name': 'Root', 'usage': 'view'})
        cls.child = cls.Location.create({
            'name': 'Stock', 'usage': 'internal', 'location_id': cls.root.id,
            'barcode': 'PZ-LANG-LOCATION',
        })

    def test_location_translations_and_parent_changes(self):
        # 翻译、父位置改名及移动均应更新显示路径，源路径和条码保持稳定。
        self.root.update_field_translations('name', {
            'en_US': 'Root', 'zh_CN': '根位置', 'pt_PT': 'Raiz', 'pt_AO': 'Raiz',
        })
        self.child.update_field_translations('name', {
            'en_US': 'Stock', 'zh_CN': '库存', 'pt_PT': 'Stock', 'pt_AO': 'Stock',
        })
        for lang, expected in [('en_US', 'Root/Stock'), ('zh_CN', '根位置/库存'),
                               ('pt_PT', 'Raiz/Stock'), ('pt_AO', 'Raiz/Stock')]:
            self.assertEqual(self.child.with_context(lang=lang).display_name, expected)
            self.assertEqual(self.child.with_context(lang=lang).complete_name, 'Root/Stock')
        self.assertIn(self.child.id, dict(self.Location.with_context(lang='zh_CN').name_search('库存')))
        self.assertIn(self.child.id, dict(self.Location.name_search('PZ-LANG-LOCATION')))
        self.assertIn(self.child.id, dict(self.Location.name_search('Root/Stock')))
        self.root.with_context(lang='zh_CN').name = '新根位置'
        self.assertEqual(self.child.with_context(lang='zh_CN').display_name, '新根位置/库存')
        self.assertEqual(self.child.complete_name, 'Root/Stock')
        self.child.location_id = False
        self.assertEqual(self.child.with_context(lang='zh_CN').display_name, '库存')
        self.assertEqual(self.child.barcode, 'PZ-LANG-LOCATION')
        self.child.location_id = self.root
        self.child.usage = 'view'
        self.assertEqual(self.child.with_context(lang='zh_CN').display_name, '库存')

    def test_location_views(self):
        # 列表显示翻译路径，搜索同时接受译名和兼容的源路径。
        arch = self.Location.get_view(self.env.ref('stock.view_location_tree2').id, 'tree')['arch']
        self.assertTrue(etree.fromstring(arch).xpath('//field[@name="display_name"]'))
        arch = self.Location.get_view(self.env.ref('stock.view_location_search').id, 'search')['arch']
        node = etree.fromstring(arch).xpath('//field[@name="complete_name"]')[0]
        self.assertIn("('name', 'ilike', self)", node.get('filter_domain'))

    def test_warehouse_translations_preserve_identifiers(self):
        # 翻译入口不得改变仓库简称、位置、条码或单据序列前缀。
        warehouse = self.env['stock.warehouse'].create({'name': 'Language Warehouse', 'code': 'PZLG'})
        picking_types = self.env['stock.picking.type'].with_context(active_test=False).search([
            ('warehouse_id', '=', warehouse.id),
        ])
        before = [(p.id, p.barcode, p.sequence_id.prefix) for p in picking_types]
        location = warehouse.lot_stock_id
        warehouse.update_field_translations('name', {
            'en_US': 'Language Warehouse', 'zh_CN': '语言仓库',
            'pt_PT': 'Armazém de idiomas', 'pt_AO': 'Armazém de idiomas',
        })
        for lang, name in [('en_US', 'Language Warehouse'), ('zh_CN', '语言仓库'),
                           ('pt_PT', 'Armazém de idiomas'), ('pt_AO', 'Armazém de idiomas')]:
            self.assertEqual(warehouse.with_context(lang=lang).display_name, name)
            self.assertIn(warehouse.id, dict(warehouse.with_context(lang=lang).name_search(name)))
        self.assertEqual(warehouse.code, 'PZLG')
        self.assertEqual(warehouse.lot_stock_id, location)
        self.assertEqual([(p.id, p.barcode, p.sequence_id.prefix) for p in picking_types], before)
        other = self.env['stock.warehouse'].create({'name': 'Other Language Warehouse', 'code': 'PZL2'})
        with self.assertRaises(IntegrityError), self.cr.savepoint(), mute_logger('odoo.sql_db'):
            other.update_field_translations('name', {'en_US': 'Language Warehouse', 'zh_CN': '不同译名'})
            self.env.flush_all()
