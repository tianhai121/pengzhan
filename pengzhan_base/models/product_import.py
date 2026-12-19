import base64
import math
import re
from collections import Counter, defaultdict
from io import BytesIO

from openpyxl import load_workbook

from odoo import _, models
from odoo.exceptions import UserError, ValidationError


# 只识别约定的业务表头；技术字段表和旧的外部 ID 导入仍走原生流程。
COLUMNS = {
    '产品图片': 'image_1920', '产品编码': 'default_code',
    '中文名称': 'import_name_zh', '葡语名称': 'import_name_pt',
    '产品类别': 'categ_id', '销售价格': 'list_price',
    '成本': 'standard_price', '单位': 'uom_id',
}


class ProductImport(models.TransientModel):
    _inherit = 'base_import.import'

    def _is_product_sheet(self, headers):
        # 固定八列可换序，不接受重复标题或附带的隐藏技术列。
        return (self.res_model == 'product.template' and headers and len(headers) == len(COLUMNS)
                and set(headers) == set(COLUMNS) and (self.file_name or '').lower().endswith('.xlsx'))

    def _get_mapping_suggestions(self, headers, header_types, fields_tree):
        # 仅映射当前账号有权使用的字段，避免暴露受限成本。
        if not self._is_product_sheet(headers):
            return super()._get_mapping_suggestions(headers, header_types, fields_tree)
        available = {field['name'] for field in fields_tree}
        return {(i, key): {'field_path': [COLUMNS[key]], 'distance': 0}
                for i, key in enumerate(headers) if COLUMNS[key] in available}

    def _read_file(self, options):
        # 从原始行号读取浮动图片，避免空白行过滤后图片错位。
        size, rows = super()._read_file(options)
        if self.res_model != 'product.template' or not rows or not self._is_product_sheet(rows[0]):
            return size, rows
        book = load_workbook(BytesIO(self.file), data_only=True, keep_links=False)
        sheet = book[options.get('sheet') or book.sheetnames[0]]
        headers = rows[0]
        pictures = {}
        for picture in sheet._images:
            anchor = getattr(picture.anchor, '_from', None)
            if not anchor or anchor.col != headers.index('产品图片') or not anchor.row or anchor.row in pictures:
                raise ValidationError(_("Anchor one picture per product row in the picture column."))
            pictures[anchor.row] = base64.b64encode(picture._data()).decode('ascii')
        result = [headers]
        for index, cells in enumerate(sheet.iter_rows(min_row=2, values_only=True), 1):
            values = ['' if v is None else str(v).strip() for v in cells]
            if pictures.get(index):
                values[headers.index('产品图片')] = pictures.pop(index)
            result.append(values)
        if pictures:
            raise ValidationError(_("Anchor one picture per product row in the picture column."))
        return len(result), result

    def execute_import(self, fields, columns, options, dryrun=False):
        # 按编码导入，先排除未映射或无权写入的成本；失败和预检均回滚当前批次。
        if not self._is_product_sheet(columns):
            return super().execute_import(fields, columns, options, dryrun=dryrun)
        try:
            with self.env.cr.savepoint() as sp:
                rows = self._read_file(options)[1]
                if not options.get('has_headers') or rows[0] != list(columns):
                    raise ValidationError(_("Use the original eight product column headings."))
                data = [dict(zip(columns, row)) for row in rows[1:]]
                for key, target in zip(columns, fields):
                    if key == '成本' and (not target or target == COLUMNS[key]):
                        # 即使客户端提交了成本映射，也必须按当前用户的字段权限判断。
                        if not target or target not in self.env['product.template'].check_field_access_rights('write', None):
                            for row in data:
                                row[key] = ''
                        continue
                    if target != COLUMNS[key]:
                        raise ValidationError(_("Check the field mapping and access rights for %s.", key))
                if len(fields) != len(columns):
                    raise ValidationError(_("Use the original eight product column headings."))
                codes = Counter(row['产品编码'] for row in data if row['产品编码'])
                repeated = next((key for key, count in codes.items() if count > 1), None)
                if repeated:
                    raise ValidationError(_("Duplicate product code in the file: %s", repeated))
                start = int(options.get('skip') or 0)
                stop = start + int(options.get('limit') or len(data))
                ids = self.env['product.template']._import_product_rows(data[start:stop], start)
                self.env.flush_all()
                if dryrun:
                    sp.rollback()
            return {'ids': ids, 'messages': [], 'name': [], 'nextrow': stop if stop < len(data) else 0}
        except UserError as error:
            return {'ids': False, 'messages': [
                {'type': 'error', 'not_matching_error': True, 'message': str(error)}
            ]}


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    def _product_import_lookups(self):
        # 从中文层级实时建立所有末级路径后缀，保留同名候选以拒绝歧义。
        categories = defaultdict(list)
        units = defaultdict(list)
        for category in self.env['product.category'].with_context(lang='zh_CN').search([]):
            if category.child_id:
                continue
            path = []
            node = category
            while node:
                path.insert(0, node.name.strip())
                categories['/'.join(path)].append(category.id)
                node = node.parent_id
        for unit in self.env['uom.uom'].with_context(lang='zh_CN').search([]):
            units[unit.name.strip()].append(unit.id)
        return categories, units

    def _import_product_rows(self, rows, start):
        # 同批显式编码先入库，自动编号避让；保留行号供用户修正。
        categories, units = self._product_import_lookups()
        result = {}
        for number, row in sorted(enumerate(rows, start + 2), key=lambda pair: not pair[1]['产品编码']):
            if not any(row.values()):
                continue
            try:
                result[number] = self._import_product_row(row, categories, units).id
            except UserError as error:
                raise ValidationError(_("Row %(row)s: %(error)s", row=number, error=str(error))) from error
        return [result[n] for n in sorted(result)]

    def _import_product_row(self, row, categories, units):
        # 仅更新唯一且未归档的单变体模板，不通过名称猜测更新对象。
        code = row['产品编码']
        zh, pt = row['中文名称'], row['葡语名称']
        variants = self.env['product.product'].with_context(active_test=False)
        variant = variants.search([('default_code', '=', code)]) if code else variants
        product = variant.product_tmpl_id
        if variant and (not variant.active or not product.active or len(product.product_variant_ids) != 1):
            raise ValidationError(_("Archived or multi-variant product: %s", code))
        if code and not variant:
            archived = variants.search([('active', '=', False), ('default_code', '=like', code + '-deactivated%')])
            if any(re.fullmatch(re.escape(code) + r'-deactivated(?:-\d+)?', p.default_code) for p in archived):
                raise ValidationError(_("Archived or multi-variant product: %s", code))
        if not code:
            for lang, name in [('zh_CN', zh), ('pt_AO', pt), ('pt_PT', pt)]:
                if name and self.with_context(lang=lang, active_test=False).search_count([('name', '=', name)], limit=1):
                    raise ValidationError(_("Name already exists. Provide the product code: %s", name))
        if not product and not (zh and pt and row['产品类别'] and row['单位']):
            raise ValidationError(_("New products require both names, a category and a unit."))
        vals = {}
        if row['产品类别']:
            path = '/'.join(part.strip() for part in row['产品类别'].split('/'))
            if len(categories[path]) != 1:
                raise ValidationError(_("Specify a unique leaf category path: %s", path))
            vals['categ_id'] = categories[path][0]
        if row['单位']:
            matches = units[row['单位']]
            if len(matches) != 1:
                raise ValidationError(_("Specify a unique active unit: %s", row['单位']))
            if not product:
                vals.update(uom_id=matches[0], uom_po_id=matches[0])
            elif product.uom_id.id != matches[0]:
                raise ValidationError(_("The unit differs from the existing product."))
        if row['产品图片']:
            vals['image_1920'] = row['产品图片']
        for column, field in [('销售价格', 'list_price'), ('成本', 'standard_price')]:
            if not row[column]:
                continue
            self.check_field_access_rights('write', [field])
            if product and field == 'standard_price':
                continue
            try:
                amount = float(row[column])
                if not math.isfinite(amount) or amount < 0:
                    raise ValueError
            except ValueError:
                raise ValidationError(_("Enter a non-negative number for %s.", column))
            vals[field] = amount
        if not product:
            product = self.create(dict(vals, name=zh, default_code=code or False))
        elif vals:
            product.write(vals)
        names = {lang: value for lang, value in [('zh_CN', zh), ('pt_AO', pt), ('pt_PT', pt)] if value}
        if names:
            product.update_field_translations('name', names)
        return product
