from lxml import etree
from psycopg2 import IntegrityError

from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger


@tagged('post_install', '-at_install')
class TestProductCategory(TransactionCase):

    @classmethod
    def setUpClass(cls):
        # 构造事务内分类树，测试结束后由框架回滚，不留下业务数据。
        super().setUpClass()
        cls.Category = cls.env['product.category']
        cls.root = cls.Category.create({'name': 'Test Root'})
        cls.child = cls.Category.create({'name': 'Test Child', 'parent_id': cls.root.id})
        cls.leaf = cls.Category.create({'name': 'Test Leaf', 'parent_id': cls.child.id})

    def test_level_reparent_and_group(self):
        # 验证移动父节点会重算后代层级，存储字段可在数据库中分组。
        self.assertEqual((self.root.category_level, self.child.category_level,
                          self.leaf.category_level), (1, 2, 3))
        parent = self.Category.create({'name': 'New Root'})
        self.root.parent_id = parent
        self.assertEqual((self.root.category_level, self.child.category_level,
                          self.leaf.category_level), (2, 3, 4))
        groups = self.Category.read_group(
            [('id', 'in', (self.root | self.child | self.leaf).ids)],
            ['category_level'], ['category_level'],
        )
        self.assertEqual({g['category_level'] for g in groups}, {2, 3, 4})

    def test_optional_unique_code(self):
        # 空编码可重复，非空编码唯一，复制分类不能复制唯一编码。
        self.root.code = 'PZ-TEST-UNIQUE'
        self.assertFalse(self.root.copy().code)
        with self.assertRaises(IntegrityError), self.cr.savepoint(), mute_logger('odoo.sql_db'):
            self.child.code = self.root.code
            self.env.flush_all()
        self.assertIn(self.root.id, dict(self.Category.name_search('PZ-TEST-UNIQUE')))

    def test_translated_path_and_search(self):
        # 名称翻译、父级改名及非层级显示均应按当前语言生效。
        for lang, names in [('zh_CN', ('根类别', '子类别', '末级')),
                            ('pt_PT', ('Raiz', 'Filho', 'Folha'))]:
            self.env['res.lang']._activate_lang(lang)
            for record, name in zip((self.root, self.child, self.leaf), names):
                record.with_context(lang=lang).name = name
            self.assertEqual(self.leaf.with_context(lang=lang).display_name, ' / '.join(names))
            self.assertEqual(self.leaf.with_context(lang=lang, hierarchical_naming=False).display_name, names[2])
            self.assertIn(self.leaf.id, dict(self.Category.with_context(lang=lang).name_search(names[2])))
        self.root.with_context(lang='zh_CN').name = '新根类别'
        self.assertEqual(self.leaf.with_context(lang='zh_CN').display_name, '新根类别 / 子类别 / 末级')
        self.assertEqual(self.leaf.with_context(lang='en_US').display_name, 'Test Root / Test Child / Test Leaf')

    def test_leaf_domain_without_orm_restriction(self):
        # 页面仅能选择叶节点；接口显式指定类型后仍能写入父类别，搜索行为不变。
        for model, view in [('product.template', 'product.product_template_only_form_view'),
                            ('product.product', 'product.product_normal_form_view')]:
            arch = self.env[model].get_view(self.env.ref(view).id, 'form')['arch']
            nodes = etree.fromstring(arch).xpath('//field[@name="categ_id"]')
            self.assertTrue(nodes)
            self.assertTrue(all(n.get('domain') == "[('child_id', '=', False)]" for n in nodes))
        self.assertNotIn(self.root, self.Category.search([('child_id', '=', False)]))
        self.assertIn(self.leaf, self.Category.search([('child_id', '=', False)]))
        product = self.env['product.template'].create({
            'name': 'Parent Category Allowed', 'categ_id': self.root.id,
            'detailed_type': 'consu',
        })
        self.assertEqual(product.categ_id, self.root)

    def test_pos_root_membership(self):
        # 同名手工类别不得被接管；改名、子树移动、商品改类和重复回填后仍保留。
        pos = self.env['pos.category']
        manual = pos.create({'name': self.root.name})
        product = self.env['product.template'].create({
            'name': 'POS Root Test', 'categ_id': self.leaf.id, 'available_in_pos': True,
            'pos_categ_ids': [(4, manual.id)],
        })
        auto = pos.search([('pz_root_id', '=', self.root.id)])
        self.assertEqual(len(auto), 1)
        self.assertEqual(product.pos_categ_ids, auto | manual)
        self.root.name = 'Renamed POS Root'
        self.assertEqual(auto.name, self.root.name)
        extra = self.Category.create({'name': 'Extra Manual Root'})
        manual |= pos.search([('pz_root_id', '=', extra.id)])
        product.write({'pos_categ_ids': [(4, cid) for cid in manual.ids]})
        other = self.Category.create({'name': 'New POS Root'})
        self.child.parent_id = other
        self.Category._sync_pos_catalog()
        self.Category._sync_pos_catalog()
        self.assertEqual(product.pos_categ_ids, manual | pos.search([('pz_root_id', '=', other.id)]))
        product.categ_id = self.env.ref('product.cat_expense')
        self.assertEqual(product.pos_categ_ids, manual)
        product.categ_id = self.root
        self.assertEqual(product.pos_categ_ids, auto | manual)
        product.available_in_pos = False
        self.assertEqual(product.pos_categ_ids, manual)
