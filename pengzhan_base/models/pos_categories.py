from odoo import Command, api, fields, models


class PosCategory(models.Model):
    _inherit = 'pos.category'

    pz_root_id = fields.Many2one('product.category', string='Source Product Category',
                                 readonly=True, copy=False, ondelete='set null')
    _sql_constraints = [
        ('pz_root_unique', 'unique(pz_root_id)', 'A product category can only have one automatic POS category.'),
    ]


class ProductCategory(models.Model):
    _inherit = 'product.category'

    def _sync_pos_roots(self):
        # 产品分类维护者未必有 POS 设置权限。仅自动生成的分类可在此同步名称，不按名称接管手工分类。
        roots = self.filtered(lambda c: not c.parent_id) - self.env.ref('product.product_category_all')
        if not roots:
            return
        categories = self.env['pos.category'].sudo()
        linked = {c.pz_root_id.id: c for c in categories.search([('pz_root_id', 'in', roots.ids)])}
        languages = set(dict(self.env['res.lang'].get_installed())) | {'en_US'}
        for root in roots:
            names = root._fields['name']._get_stored_translations(root)
            target = linked.get(root.id)
            if not target:
                target = categories.with_context(lang='en_US').create({
                    'name': names['en_US'], 'pz_root_id': root.id,
                })
            stored = target._fields['name']._get_stored_translations(target)
            changes = {lang: names.get(lang, False) for lang in languages if names.get(lang) != stored.get(lang)}
            if changes:
                target.update_field_translations('name', changes)

    @api.model
    def _sync_pos_catalog(self):
        # 新装及升级复用同一批映射，系统 All 及其折扣商品不生成 POS 分类。
        self.search([('parent_id', '=', False)])._sync_pos_roots()
        self.env['product.template'].with_context(active_test=False).search([
            ('available_in_pos', '=', True),
        ])._sync_pos_membership()

    @api.model_create_multi
    def create(self, vals_list):
        # 创建业务一级类别时同时提供同名 POS 类别。
        categories = super().create(vals_list)
        categories._sync_pos_roots()
        return categories

    def write(self, vals):
        # 子树迁移后更新整棵子树里的 POS 商品，改名沿用原来的分类 ID。
        if 'parent_id' in vals:
            products = self.env['product.template'].with_context(active_test=False).search([
                ('categ_id', 'child_of', self.ids), ('available_in_pos', '=', True),
            ])
            previous = products._pos_product_roots()
        result = super().write(vals)
        if 'parent_id' in vals or 'name' in vals:
            self._sync_pos_roots()
        if 'parent_id' in vals:
            products._sync_pos_membership(previous)
        return result

    def _update_field_translations(self, field_name, translations, digest=None):
        # 翻译对话框直接写入译名，不经过普通 write。
        result = super()._update_field_translations(field_name, translations, digest=digest)
        if field_name == 'name':
            self._sync_pos_roots()
        return result


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    def _pos_product_roots(self):
        # 在改类之前记录原根节点，区分自动类别与手工附加的其他一级类别。
        return {p.id: int(p.categ_id.parent_path.split('/')[0]) for p in self
                if p.available_in_pos and p.categ_id.parent_path}

    def _sync_pos_membership(self, previous=None):
        # 只替换原来归属的一级类别，重复回填只补缺失关联。
        if not self:
            return
        previous = previous or {}
        roots = self._pos_product_roots()
        root_ids = set(roots.values()) | set(previous.values())
        if not root_ids:
            return
        auto = self.env['pos.category'].sudo().search([('pz_root_id', 'in', list(root_ids))])
        mapping = {c.pz_root_id.id: c.id for c in auto}
        batches = {}
        for product in self:
            old = mapping.get(previous.get(product.id))
            new = mapping.get(roots.get(product.id))
            current = product.pos_categ_ids.ids
            remove = old if old != new and old in current else None
            add = new if new not in current else None
            if remove or add:
                batches.setdefault((remove, add), []).append(product.id)
        for (remove, add), ids in batches.items():
            commands = [Command.unlink(remove)] if remove else []
            if add:
                commands.append(Command.link(add))
            super(ProductTemplate, self.browse(ids)).write({'pos_categ_ids': commands})

    @api.model_create_multi
    def create(self, vals_list):
        # 覆盖表单、导入及通过变体创建模板的路径。
        products = super().create(vals_list)
        products.filtered('available_in_pos')._sync_pos_membership()
        return products

    def write(self, vals):
        # 改类、切换销售点可用性以及调整手工分类时重新核对归属。
        if not {'categ_id', 'available_in_pos', 'pos_categ_ids'} & vals.keys():
            return super().write(vals)
        previous = self._pos_product_roots()
        result = super().write(vals)
        self._sync_pos_membership(previous)
        return result
