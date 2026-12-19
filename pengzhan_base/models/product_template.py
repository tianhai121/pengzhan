from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .product_product import _TEMPLATE_CREATE


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    # 新建默认可库存并开启 POS；用户显式选择其他类型或关闭 POS 时不覆盖。
    detailed_type = fields.Selection(default='product')
    available_in_pos = fields.Boolean(default=True)
    list_price = fields.Float(tracking=True, digits=(16, 0))
    default_code = fields.Char(tracking=True)
    standard_price = fields.Float(
        tracking=True, digits=(16, 2), groups='pengzhan_base.group_product_cost_reader')

    # 导入列仅传递译名，产品档案仍以原生 name 为唯一数据源。
    import_name_zh = fields.Char('Chinese Product Name', store=False, copy=False, exportable=False)
    import_name_pt = fields.Char('Portuguese Product Name', store=False, copy=False, exportable=False)

    @api.model_create_multi
    def create(self, vals_list):
        # 只处理本次模板新建的变体；直接建变体时由变体自身负责分配。
        if not self.env.context.get('create_product_product', True):
            return super().create(vals_list)
        creator = self.with_context(_pz_template_create=_TEMPLATE_CREATE)
        templates = super(ProductTemplate, creator).create(vals_list).with_env(self.env)
        templates.with_context(active_test=False).product_variant_ids._assign_missing_codes()
        return templates

    @api.model
    def _prepare_import_names(self, values):
        # 复制原始行，避免批量失败后 Odoo 逐行重试时丢失译名。
        vals = dict(values)
        zh = (vals.pop('import_name_zh', False) or '').strip()
        pt = (vals.pop('import_name_pt', False) or '').strip()
        if not zh or not pt or 'name' in vals:
            raise ValidationError(_(
                "Provide both Chinese and Portuguese product names without mapping the standard Name column."
            ))
        return vals, {'zh_CN': zh, 'pt_AO': pt, 'pt_PT': pt}

    @api.model
    def _load_records_create(self, values):
        # 新建时先提供必填名称，再在同一导入事务内写入各语言，图片沿用原生处理。
        if not self.env.context.get('import_file') or not any(
            'import_name_zh' in row or 'import_name_pt' in row for row in values
        ):
            return super()._load_records_create(values)
        rows = [self._prepare_import_names(row) for row in values]
        records = super()._load_records_create([
            dict(vals, name=names['zh_CN']) for vals, names in rows
        ])
        for record, (_, names) in zip(records, rows):
            record.update_field_translations('name', names)
        return records

    def _load_records_write(self, values):
        # 外部 ID 匹配后仅更新指定译名，保留已有英文名和其他语言。
        if not self.env.context.get('import_file') or not (
            'import_name_zh' in values or 'import_name_pt' in values
        ):
            return super()._load_records_write(values)
        vals, names = self._prepare_import_names(values)
        result = super()._load_records_write(vals)
        self.update_field_translations('name', names)
        return result

    @api.model
    def default_get(self, fields_list):
        # 保留框架的产品类型默认值，仅清除不符合末级选择要求的默认类别。
        values = super().default_get(fields_list)
        return self._prepare_creation_defaults(values, fields_list)

    @api.model
    def _prepare_creation_defaults(self, values, fields_list):
        # 模板和变体共享末级类别默认值规则，不覆盖用户显式指定的产品类型。
        if 'categ_id' in fields_list and values.get('categ_id'):
            category = self.env['product.category'].browse(values['categ_id'])
            if category.with_context(active_test=False).child_id:
                values['categ_id'] = False
        return values
