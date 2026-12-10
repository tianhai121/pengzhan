from odoo import models, fields, api
from odoo.exceptions import AccessError
from odoo import _


class pos_config(models.Model):
    _inherit = 'pos.config'

    pos_access_ids = fields.Many2many('pos.access', 'pos_access_config_rel', 'pos_config_id', 'pos_access_id',
                                      string='POS Access')

    # def read(self, fields, load='_classic_read'):
    #     result = super().read(fields=fields, load=load)
    #     res = self.pos_access_ids.mapped("id")
    #     if res and len(res) < 0:
    #         return result
    #     arr = self.pos_access_ids.search([('id', 'in', res), ('active', '=', True), ('pos_config_ids', 'in', [self.id]), ('user', '=', self.env.user.id), ('restrict_pos', '=', True)]).mapped('pos_config_ids.id')
    #     filtered_pos_config = [pos_config for pos_config in result if pos_config['id'] and pos_config['id'] not in arr]
    #     return filtered_pos_config

    @api.model
    def get_unified_valid_user(self, config_id, user_id, fields):
        """按调用者和可访问门店查询布尔限制，拒绝任意字段及用户探测。"""
        self._check_pos_access_request(config_id, user_id)
        allowed = self.env['pos.access']._fields
        if not isinstance(fields, list) or any(
            name not in allowed or allowed[name].type != 'boolean' or name == 'active'
            for name in fields
        ):
            raise AccessError(_('Invalid access configuration request.'))
        return_data = {}
        res = self.browse(config_id).pos_access_ids.mapped("id")
        for field in fields:
            if res and len(res) < 0:
                return_data[field] = True
                continue
            users_in_domain = self.browse(config_id).pos_access_ids.search(
                [(field, '=', True), ('active', '=', True), ('pos_config_ids', 'in', [config_id])]).mapped('user.id')
            return_data[field] = user_id not in users_in_domain
        return return_data

    @api.model
    def get_matched_category(self, config_id, user_id):
        """分类限制仅向当前调用者返回，并校验门店公司的访问权限。"""
        self._check_pos_access_request(config_id, user_id)
        res = self.browse(config_id).pos_access_ids.mapped("id")
        if res and len(res) < 0:
            return []
        arr = self.pos_access_ids.search(
            [('id', 'in', res), ('active', '=', True), ('pos_config_ids', 'in', [config_id]),
             ('user', '=', user_id)]).mapped('pos_category_ids.id')
        for i in arr:
            self.env['pos.category'].get_all_child_nodes(i, arr)
        return arr

    def get_matched_payment_method(self, user_id):
        """支付限制仅查询本人可访问门店，禁止指定其他用户读取。"""
        self.ensure_one()
        self._check_pos_access_request(self.id, user_id)
        res = self.pos_access_ids.mapped("id")
        if res and len(res) < 0:
            return []
        arr = self.pos_access_ids.search([('id', 'in', res), ('active', '=', True), ('user', '=', user_id)]).mapped(
            'pos_payment_method_ids.id')
        return arr

    def _check_pos_access_request(self, config_id, user_id):
        """验证身份、门店记录规则与公司范围，不使用 sudo 绕过限制。"""
        if user_id != self.env.uid:
            raise AccessError(_('Invalid access configuration request.'))
        config = self.browse(config_id).exists()
        config.ensure_one()
        config.check_access_rights('read')
        config.check_access_rule('read')
        if config.company_id not in self.env.companies:
            raise AccessError(_('Invalid access configuration request.'))
        return config

    @api.model_create_multi
    def create(self, vals_list):
        """保护门店反向关联入口，独立安装 POS 模块也不能由普通用户分配权限。"""
        for values in vals_list:
            self._check_pos_access_configuration(values)
        return super().create(vals_list)

    def write(self, values):
        """门店权限关联仅允许系统管理员修改。"""
        self._check_pos_access_configuration(values)
        return super().write(values)

    def _check_pos_access_configuration(self, values):
        """在 ORM 写入前拦截普通用户修改 pos_access_ids。"""
        if 'pos_access_ids' in values and not self.env.su and not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only system administrators may change access configuration.'))
