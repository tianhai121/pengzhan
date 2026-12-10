from odoo import api, models
from odoo.osv import expression
from odoo.tools.safe_eval import safe_eval
from odoo.addons.advanced_web_domain_widget.models.domain_prepare import prepare_domain_v2


# 配置模型依靠独立 ACL 和本人记录规则保护，不能被动态规则授权。
SECURITY_MODELS = frozenset({
    'access.management', 'access.domain.ah', 'access.group', 'pos.access',
    'remove.action', 'hide.field', 'hide.view.nodes', 'hide.filters.groups',
    'hide.chatter', 'field.conditional.access', 'action.data', 'view.data',
    'store.model.nodes', 'store.filters.groups', 'menu.item',
})


class ir_rule(models.Model):
    _inherit = 'ir.rule'

    @api.model
    def _access_security_enabled(self, model):
        """模块已安装才校验业务权限；配置和系统模型保留原生授权链。"""
        if self.env.su or model in SECURITY_MODELS or model in {
            'ir.rule', 'ir.model', 'ir.model.fields', 'ir.model.access',
            'ir.module.module', 'ir.module.module.dependency', 'ir.config_parameter',
            'res.users', 'res.groups', 'res.company', 'res.lang',
        }:
            return False
        self._cr.execute("SELECT state FROM ir_module_module WHERE name = %s",
                         ['simplify_access_management'])
        state = self._cr.fetchone()
        return bool(state and state[0] == 'installed')

    @api.model
    def _access_security_readonly(self):
        """只读限制绑定已校验的当前公司和用户，不使用浏览器 cookie。"""
        self._cr.execute("""
            SELECT 1 FROM access_management am
            JOIN access_management_users_rel_ah au ON au.access_management_id = am.id
            JOIN access_management_comapnay_rel ac ON ac.access_management_id = am.id
            WHERE am.active AND am.readonly AND au.user_id = %s AND ac.company_id = %s
            LIMIT 1
        """, [self.env.uid, self.env.company.id])
        return bool(self._cr.fetchone())

    @api.model
    def _access_security_entries(self, model):
        """参数化查询本人当前公司启用规则，避免权限查询递归及 SQL 注入。"""
        self._cr.execute("""
            SELECT DISTINCT dm.id FROM access_domain_ah dm
            JOIN ir_model m ON m.id = dm.model_id
            JOIN access_management am ON am.id = dm.access_management_id
            JOIN access_management_users_rel_ah au ON au.access_management_id = am.id
            JOIN access_management_comapnay_rel ac ON ac.access_management_id = am.id
            WHERE m.model = %s AND am.active AND au.user_id = %s AND ac.company_id = %s
            ORDER BY dm.id
        """, [model, self.env.uid, self.env.company.id])
        return self.env['access.domain.ah'].browse([row[0] for row in self._cr.fetchall()])

    @api.model
    def _access_security_domain(self, entry, model):
        """保留日期及用户/公司零值占位符；无效规则报错，不静默放行。"""
        if not entry.apply_domain or not entry.domain:
            return []
        domain = expression.normalize_domain(safe_eval(entry.domain, self._eval_context()))
        result = []
        for leaf in domain:
            if not isinstance(leaf, (list, tuple)):
                result.append(leaf)
                continue
            name, operator, value = leaf
            relation = model
            if isinstance(name, str):
                for part in name.split('.'):
                    field = self.env[relation]._fields.get(part) if relation else None
                    relation = getattr(field, 'comodel_name', None)
            if operator in ('in', 'not in') and isinstance(value, list):
                replacement = {'res.users': self.env.uid, 'res.company': self.env.company.id}.get(relation)
                if replacement:
                    value = [replacement if item == 0 else item for item in value]
            leaf = (name, operator, value)
            result.extend(prepare_domain_v2(leaf) if operator == 'date_filter' else [leaf])
        return result

    @api.model
    def _compute_domain(self, model_name, mode='read'):
        """动态操作权限与原生记录规则取交集；不缓存以保证撤权即时生效。"""
        native = super()._compute_domain(model_name, mode)
        if not self._access_security_enabled(model_name):
            return native
        if mode != 'read' and self._access_security_readonly():
            return expression.AND([native or [], expression.FALSE_DOMAIN])
        entries = self._access_security_entries(model_name)
        if not entries:
            return native
        permission = {'read': 'read_right', 'create': 'create_right',
                      'write': 'write_right', 'unlink': 'delete_right'}[mode]
        domains = []
        for entry in entries:
            if entry[permission]:
                soft = 'soft_restrict' in entry._fields and entry.soft_restrict
                domains.append([] if mode == 'read' and soft else self._access_security_domain(entry, model_name))
        # OR 会忽略空列表；显式正规化为真域，保留未设置过滤条件的规则语义。
        dynamic = expression.OR([expression.normalize_domain(domain) for domain in domains]) if domains else expression.FALSE_DOMAIN
        return expression.AND([native or [], dynamic])
