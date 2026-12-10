from odoo import fields, models, api, _
from odoo import Command


class access_group(models.Model):
    _name = 'access.group'
    _description = "Access Group"

    name = fields.Char('Name')
    user_ids = fields.Many2many('res.users', 'access_group_user_rel_bits', 'access_group_id', 'user_id', string='Users')
    access_management_ids = fields.Many2many('access.management', 'access_group_access_management_rel_bits',
                                             'access_group_id', 'access_management_id',
                                             string='Access Management Rules')


    def write(self, vals):
        """包含清空关联时同步用户分配，防止移除权限组后残留授权。"""
        obj = self.access_management_ids

        if 'access_management_ids' in vals:
            for rec in self.access_management_ids:
                rec.user_ids = False

        res = super(access_group, self).write(vals)
        obj += self.access_management_ids
        for rec in obj:
            rec.onchange_access_group_ids()
            # rec.user_ids = rec.access_group_ids.mapped('user_ids')
        return res
