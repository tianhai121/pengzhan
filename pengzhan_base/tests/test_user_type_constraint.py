from unittest.mock import patch

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestUserTypeConstraint(TransactionCase):

    def setUp(self):
        # 使用事务内用户验证约束，不修改现有业务用户及其权限。
        super().setUp()
        self.user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'User Type Constraint Test',
            'login': 'test_pengzhan_user_type_constraint',
            'groups_id': [Command.set(self.env.ref('base.group_user').ids)],
        })

    def test_normal_group_assignment_without_logging_error(self):
        # 正常授权、撤权及直接校验成功，且不再执行核心中错误的日志调用。
        group = self.env.ref('pengzhan_base.group_product_cost_reader')
        with patch('logging.error') as error:
            group.write({'users': [Command.link(self.user.id)]})
            self.assertIn(group, self.user.groups_id)
            self.user._check_one_user_type()
            group.write({'users': [Command.unlink(self.user.id)]})
            self.assertNotIn(group, self.user.groups_id)
        self.assertFalse(any(call.args and call.args[0] == 'user_types_category'
                             for call in error.call_args_list))

    def test_direct_user_type_conflicts_rejected(self):
        # 直接修改用户组时，内部用户与门户、公共用户的冲突均保持拒绝。
        for xmlid in ('base.group_portal', 'base.group_public'):
            with self.subTest(group=xmlid):
                with self.assertRaises(ValidationError), self.env.cr.savepoint():
                    self.user.write({'groups_id': [Command.link(self.env.ref(xmlid).id)]})

    def test_implied_type_conflict_from_group_rejected(self):
        # 从权限组侧授权时，隐含门户身份仍必须触发原生互斥检查。
        group = self.env['res.groups'].create({
            'name': 'User Type Conflict Test',
            'implied_ids': [Command.link(self.env.ref('base.group_portal').id)],
        })
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            group.write({'users': [Command.link(self.user.id)]})
