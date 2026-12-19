from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


_TEMPLATE_CREATE = object()


class ProductProduct(models.Model):
    _inherit = 'product.product'

    default_code = fields.Char(copy=False, tracking=True)
    # 双语导入仅在模板入口处理，避免变体通过委托继承显示无法生效的映射列。
    import_name_zh = fields.Char(related='product_tmpl_id.import_name_zh', readonly=True, exportable=False)
    import_name_pt = fields.Char(related='product_tmpl_id.import_name_pt', readonly=True, exportable=False)
    lst_price = fields.Float(tracking=True, digits=(16, 0))
    standard_price = fields.Float(
        tracking=True, digits=(16, 2), groups='pengzhan_base.group_product_cost_reader')

    _sql_constraints = [
        ('default_code_unique', 'unique(default_code)',
         'The internal reference must be unique, including archived products.'),
    ]

    @api.model
    def default_get(self, fields_list):
        # 变体上下文默认值不会经过模板 default_get，显式复用同一创建规则。
        values = super().default_get(fields_list)
        return self.env['product.template']._prepare_creation_defaults(values, fields_list)

    @api.model_create_multi
    def create(self, vals_list):
        # 模板在变体生成后才回写手填编码，内部创建的变体由模板统一补号。
        products = super().create(vals_list)
        if self.env.context.get('_pz_template_create') is not _TEMPLATE_CREATE:
            products._assign_missing_codes()
        return products

    def _assign_missing_codes(self):
        # 使用事务序列，预检回滚不消耗编号；跳过所有公司及归档记录已占用的编码。
        missing = self.filtered(lambda p: not (p.default_code or '').strip())
        if not missing:
            return
        sequence = self.env.ref('pengzhan_base.sequence_product_code')
        self.flush_model(['default_code'])
        for product in missing:
            while True:
                code = sequence.next_by_id()
                if len(code) != 7:
                    raise ValidationError(_("The six-digit product sequence is exhausted."))
                self.env.cr.execute('SELECT 1 FROM product_product WHERE default_code = %s', (code,))
                if not self.env.cr.fetchone():
                    product.default_code = code
                    break

    def _archive_reference(self, reference):
        # 全库检查编号占用，仅读取是否存在，避免公司记录规则漏掉冲突编号。
        self.ensure_one()
        self.flush_model(['default_code'])
        base = '%s-deactivated' % reference
        candidate = base
        number = 2
        while True:
            self.env.cr.execute(
                'SELECT 1 FROM product_product WHERE default_code = %s AND id != %s LIMIT 1',
                (candidate, self.id),
            )
            if not self.env.cr.fetchone():
                return candidate
            candidate = '%s-%s' % (base, number)
            number += 1

    def write(self, values):
        # 单变体成本变化同步记入模板日志；归档继续释放原编号，恢复不改编号。
        if 'standard_price' in values and not (
            self.env.context.get('tracking_disable') or self.env.context.get('mail_notrack')
        ):
            templates = self.product_tmpl_id.filtered(
                lambda template: len(template.with_context(active_test=False).product_variant_ids) == 1)
            templates._track_prepare({'standard_price'})
        if 'active' not in values or values['active']:
            return super().write(values)
        for product in self:
            vals = dict(values)
            reference = vals.get('default_code', product.default_code)
            if product.active and reference:
                vals['default_code'] = product._archive_reference(reference)
            super(ProductProduct, product).write(vals)
            if vals.get('default_code') != values.get('default_code'):
                # 在同一事务立即创建替代产品前释放旧编号，避免待刷新值占用唯一键。
                product.flush_recordset(['default_code'])
        return True
