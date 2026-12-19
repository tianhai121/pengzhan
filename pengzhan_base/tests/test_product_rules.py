from lxml import etree
from psycopg2 import IntegrityError

from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger


@tagged('post_install', '-at_install')
class TestProductRules(TransactionCase):

    @classmethod
    def setUpClass(cls):
        # 使用事务内末级类别，测试产品不会保留到业务数据库。
        super().setUpClass()
        cls.category = cls.env['product.category'].create({'name': 'Product Rule Leaf'})

    def _product(self, code, **extra):
        # 显式提供页面要求的业务字段，便于针对唯一性及归档行为构造样本。
        return self.env['product.product'].create({
            'name': code or 'Uncoded Test Product', 'default_code': code,
            'detailed_type': 'product', 'categ_id': self.category.id, **extra,
        })

    def test_creation_defaults_and_form_requirements(self):
        # 新建可留空编码，保存后的表单仍必填；保留类型、类别和 POS 默认规则。
        parent = self.env['product.category'].create({'name': 'Product Rule Parent'})
        self.category.parent_id = parent
        for model, view in [('product.template', 'product.product_template_only_form_view'),
                            ('product.product', 'product.product_normal_form_view')]:
            Product = self.env[model]
            values = Product.with_context(default_categ_id=parent.id).default_get(
                ['detailed_type', 'categ_id', 'available_in_pos'])
            self.assertEqual(values['detailed_type'], 'product')
            self.assertEqual(Product.with_context(default_detailed_type='product').default_get(
                ['detailed_type'])['detailed_type'], 'product')
            self.assertEqual(Product.with_context(default_detailed_type='service').default_get(
                ['detailed_type'])['detailed_type'], 'service')
            self.assertFalse(values['categ_id'])
            self.assertTrue(values['available_in_pos'])
            self.assertEqual(Product.with_context(default_categ_id=self.category.id).default_get(['categ_id'])['categ_id'], self.category.id)
            arch = etree.fromstring(Product.get_view(self.env.ref(view).id, 'form')['arch'])
            for field in ('detailed_type', 'categ_id'):
                self.assertTrue(all(n.get('required') == '1' for n in arch.xpath('//field[@name="%s"]' % field)))
            reference = arch.xpath('//field[@name="default_code"]')
            self.assertTrue(reference)
            expected = 'id and product_variant_count <= 1' if model == 'product.template' else 'id != False'
            self.assertTrue(all(n.get('required') == expected for n in reference))
        explicit = self._product('PZ-RULE-EXPLICIT', detailed_type='service', available_in_pos=False)
        self.assertEqual(explicit.detailed_type, 'service')
        self.assertFalse(explicit.available_in_pos)

    def test_reference_unique_including_archived_and_write(self):
        # 保留唯一性约束；复制时生成新号，不沿用原编号。
        first = self._product('PZ-RULE-UNIQUE')
        second = self._product('PZ-RULE-SECOND')
        for operation in (
            lambda: self._product(first.default_code),
            lambda: second.write({'default_code': first.default_code}),
            lambda: second.product_tmpl_id.write({'default_code': first.default_code}),
        ):
            with self.assertRaises(IntegrityError), self.cr.savepoint(), mute_logger('odoo.sql_db'):
                operation()
                self.env.flush_all()
        first.action_archive()
        with self.assertRaises(IntegrityError), self.cr.savepoint(), mute_logger('odoo.sql_db'):
            self._product(first.default_code)
            self.env.flush_all()
        # 原生直接新建变体的返回上下文禁止生成模板变体，正常页面重新读取后复制则应补号。
        self.assertFalse(second.copy().default_code)
        self.assertRegex(self.env['product.product'].browse(second.id).copy().default_code, r'^P\d{6}$')

    def test_archive_collision_restore_and_template(self):
        # 模板归档联动编号；自动编号与手填编号沿用相同的归档规则。
        product = self._product('PZ-RULE-ARCHIVE')
        self._product('PZ-RULE-ARCHIVE-deactivated', active=False)
        product.product_tmpl_id.action_archive()
        self.assertEqual(product.default_code, 'PZ-RULE-ARCHIVE-deactivated-2')
        product.write({'active': False})
        self.assertEqual(product.default_code, 'PZ-RULE-ARCHIVE-deactivated-2')
        replacement = self._product('PZ-RULE-ARCHIVE')
        product.action_unarchive()
        self.assertEqual(product.default_code, 'PZ-RULE-ARCHIVE-deactivated-2')
        self.assertEqual(replacement.default_code, 'PZ-RULE-ARCHIVE')
        generated = self._product(False)
        code = generated.default_code
        self.assertRegex(code, r'^P\d{6}$')
        generated.action_archive()
        self.assertEqual(generated.default_code, code + '-deactivated')

    def test_bilingual_template_import(self):
        # 按外部 ID 建档再更新，切换导入语言后仍只维护同一个模板及其指定译名。
        for lang in ('zh_CN', 'pt_PT', 'pt_AO'):
            self.env['res.lang']._activate_lang(lang)
        model = self.env['product.template'].with_context(import_file=True, lang='pt_AO')
        columns = ['id', 'default_code', 'categ_id/.id', 'import_name_zh', 'import_name_pt']
        row = ['__import__.pz_rule_lang', 'PZ-RULE-LANG', str(self.category.id), '变压器', 'Transformador']
        result = model.load(columns, [row])
        self.assertTrue(result['ids'], result['messages'])
        product = model.browse(result['ids'])
        self.assertEqual(product.with_context(lang='zh_CN').name, row[3])
        self.assertEqual(product.name, row[4])
        product.with_context(lang='en_US').write({'name': 'Transformer'})
        row[3:] = ['变压器 A', 'Transformador A']
        updated = model.with_context(lang='zh_CN').load(columns, [row])
        self.assertEqual(updated['ids'], product.ids, updated['messages'])
        for lang in ('pt_AO', 'pt_PT'):
            self.assertEqual(product.with_context(lang=lang).name, row[4])
        self.assertEqual(product.with_context(lang='zh_CN').name, row[3])
        self.assertEqual(product.with_context(lang='en_US').name, 'Transformer')
        self.assertFalse(model.load(columns, [row[:-1] + ['']])['ids'])
        self.assertFalse(model.load(columns + ['name'], [row + ['Conflict']])['ids'])
        self.assertEqual(product.name, row[4])
        regular = model.load(['id', 'name'], [[row[0], 'Original']])
        self.assertEqual(regular['ids'], product.ids)
        self.assertEqual(product.name, 'Original')
