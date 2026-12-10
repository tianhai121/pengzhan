from odoo import fields, models, api, _
from odoo.exceptions import UserError
from odoo.http import request


class access_management(models.Model):
    _inherit = "access.management"

    apply_by_group = fields.Boolean('Apply By Group')
    access_group_ids = fields.Many2many('access.group', 'access_group_access_management_rel_bits',
                                        'access_management_id', 'access_group_id', string='Access Groups')

    @api.onchange('apply_by_group')
    def _onchange_apply_by_group(self):
        for record in self:
            record.access_group_ids = False

    @api.onchange('access_group_ids')
    def onchange_access_group_ids(self):
        """从当前权限组重新计算成员，撤销关联时不保留旧用户。"""
        for rec in self:
            rec.user_ids = rec.access_group_ids.mapped('user_ids')

    def write(self, vals):
        """通过 ORM 修改权限组时也同步用户，不能依赖浏览器 onchange 才撤权。"""
        result = super().write(vals)
        if 'access_group_ids' in vals:
            self.onchange_access_group_ids()
        return result

    @api.model_create_multi
    def create(self, vals_list):
        """接口创建时同步已指定的权限组，避免仅页面 onchange 分配用户。"""
        records = super().create(vals_list)
        for record, values in zip(records, vals_list):
            if 'access_group_ids' in values:
                record.onchange_access_group_ids()
        return records
