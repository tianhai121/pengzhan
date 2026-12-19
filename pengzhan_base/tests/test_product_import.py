from io import BytesIO

from openpyxl import Workbook
from openpyxl.drawing.image import Image
from PIL import Image as Pillow

from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user
from ..models.product_import import COLUMNS


@tagged('post_install', '-at_install')
class TestProductImport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        # 使用事务内同名末级分类，验证必须通过上级路径消歧。
        super().setUpClass()
        for lang in ('zh_CN', 'pt_PT', 'pt_AO'):
            cls.env['res.lang']._activate_lang(lang)
        category = cls.env['product.category'].with_context(lang='zh_CN')
        for name in ['Test Oil', 'Test Dry']:
            parent = category.create({'name': name})
            category.create({'name': 'Test Voltage', 'parent_id': parent.id})
        cls.unit = cls.env.ref('uom.product_uom_unit').with_context(lang='zh_CN')
        cls.row = ['', '', '测试变压器', 'Teste PZ', 'Test Oil / Test Voltage', 100, 80, cls.unit.name]

    def _run_sheet(self, rows, dryrun=False, picture=False, user=None, cost_mapping=None):
        # 用真实工作簿模拟自动匹配、手动修改成本映射和空行后的图片定位。
        book = Workbook()
        sheet = book.active
        sheet.append(list(COLUMNS))
        sheet.append([''] * 8)
        for row in rows:
            sheet.append(row)
        if picture:
            stream = BytesIO()
            Pillow.new('RGB', (32, 32), 'blue').save(stream, 'PNG')
            sheet.add_image(Image(stream), 'A3')
        data = BytesIO()
        book.save(data)
        importer = self.env['base_import.import'].with_user(user or self.env.user).create({
            'res_model': 'product.template', 'file_name': 'products.xlsx', 'file': data.getvalue(),
        })
        options = {'has_headers': True}
        preview = importer.parse_preview(options)
        self.assertNotIn('error', preview, preview.get('error'))
        fields = [preview['matches'].get(i, [False])[0] for i in range(8)]
        if cost_mapping is not None:
            fields[list(COLUMNS).index('成本')] = cost_mapping
        return importer.execute_import(fields, list(COLUMNS), options, dryrun=dryrun)

    def test_create_update_and_rollback(self):
        # 预检不耗号，手工和导入共用序列，二次导入不清图片或修改成本。
        model = self.env['product.template']
        manual = model.create({'name': 'Manual PZ', 'categ_id': self.env.ref('product.product_category_all').id})
        self.assertRegex(manual.default_code, r'^P\d{6}$')
        self.assertTrue(self._run_sheet([self.row], dryrun=True, picture=True)['ids'])
        result = self._run_sheet([self.row], picture=True)
        self.assertTrue(result['ids'], result['messages'])
        product = model.browse(result['ids'])
        self.assertEqual(int(product.default_code[1:]), int(manual.default_code[1:]) + 1)
        self.assertEqual(product.standard_price, 80)
        self.assertTrue(product.image_1920)
        self.assertEqual(product.with_context(lang='pt_AO').name, 'Teste PZ')
        self.assertFalse(self._run_sheet([self.row])['ids'])
        update = ['', product.default_code, '', 'Update PZ', '', 120, 90, '']
        self.assertEqual(self._run_sheet([update])['ids'], product.ids)
        self.assertEqual(product.list_price, 120)
        self.assertEqual(product.standard_price, 80)
        self.assertEqual(product.with_context(lang='pt_PT').name, 'Update PZ')
        self.assertEqual(product.with_context(lang='zh_CN').name, self.row[2])
        self.assertTrue(product.image_1920)

    def test_rejected_rows(self):
        # 重复编码、非唯一路径及错误单位均不得写入。
        row = self.row.copy()
        row[1] = 'PZ-IMPORT-TEST'
        self.assertFalse(self._run_sheet([row, row])['ids'])
        for index, value in [(4, 'Test Voltage'), (4, 'Test Oil'), (7, 'Missing Unit')]:
            invalid = row.copy()
            invalid[index] = value
            self.assertFalse(self._run_sheet([invalid])['ids'])
        self.assertFalse(self.env['product.product'].search([('default_code', '=', row[1])]))

    def test_cost_rights(self):
        # 普通用户即使显式提交成本映射，也只能导入其他字段。
        user = new_test_user(self.env, login='pz_import_no_cost', groups='stock.group_stock_manager')
        for mapping in (None, 'standard_price'):
            row = self.row.copy()
            row[1] = 'QA-COST-%s' % mapping
            result = self._run_sheet([row], user=user, cost_mapping=mapping)
            self.assertTrue(result['ids'], result['messages'])
            product = self.env['product.template'].browse(result['ids'])
            self.assertEqual(product.standard_price, 0)
            self.assertEqual(product.list_price, 100)

    def test_unmapped_cost(self):
        # 有权限但主动取消映射时，忽略成本原值，重复导入也不覆盖已有成本。
        row = self.row.copy()
        row[1] = 'QA-COST-SKIP'
        result = self._run_sheet([row], cost_mapping=False)
        self.assertTrue(result['ids'], result['messages'])
        product = self.env['product.template'].browse(result['ids'])
        self.assertEqual(product.standard_price, 0)
        product.standard_price = 23
        self.assertEqual(self._run_sheet([row], cost_mapping=False)['ids'], product.ids)
        self.assertEqual(product.standard_price, 23)
