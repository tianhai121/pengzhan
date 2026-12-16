from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install')
class TestCashMove(TransactionCase):

    def test_direct_cash_transfer(self):
        # 同一班次检查原生回退、配置校验和双向分录，客户端不得指定对方科目。
        journal, finance = self.env['account.journal'].create([
            {'name': 'POS drawer', 'code': 'PZDRW', 'type': 'cash'},
            {'name': 'Finance cash', 'code': 'PZFIN', 'type': 'cash'},
        ])
        method = self.env['pos.payment.method'].create({'name': 'Drawer', 'journal_id': journal.id})
        config = self.env['pos.config'].create({
            'name': 'POS cash transfer', 'payment_method_ids': [Command.set(method.ids)],
        })
        session = self.env['pos.session'].create({'config_id': config.id})
        session.set_cashbox_pos(0, '')
        drawer = journal.default_account_id
        target = finance.default_account_id
        extras = {'translatedType': 'Cash', 'counterpart_account_id': journal.suspense_account_id.id}
        session.try_cash_in_out('in', 5, 'fallback', extras)
        previous = session.statement_line_ids
        self.assertIn(journal.suspense_account_id, previous.move_id.line_ids.account_id)
        for invalid in (drawer, journal.suspense_account_id):
            with self.assertRaises(ValidationError):
                journal.pos_cash_counterpart_id = invalid
        journal.pos_cash_counterpart_id = target
        for direction, amount, signed in [('in', 100, 100), ('out', 40, -40)]:
            before = session.statement_line_ids
            session.try_cash_in_out(direction, amount, direction, extras)
            line = session.statement_line_ids - before
            self.assertEqual(len(line), 1)
            self.assertEqual(line.amount, signed)
            self.assertEqual(line.move_id.state, 'posted')
            self.assertEqual(len(line.move_id.line_ids), 2)
            self.assertEqual({item.account_id: item.balance for item in line.move_id.line_ids},
                             {drawer: signed, target: -signed})
        self.assertIn(journal.suspense_account_id, previous.move_id.line_ids.account_id)
        self.assertEqual(session.get_closing_control_data()['default_cash_details']['amount'], 65)
        with self.assertRaises(UserError):
            session.try_cash_in_out('out', 66, '', extras)

    def test_session_logs_without_email(self):
        # 无邮箱收银员可记开班、收支和交班日志，普通留言仍走原生邮箱校验。
        # 现金收支会写入凭证，测试用户沿用本地 demo 已有的开票组，保留原生权限检查。
        cashier = new_test_user(self.env, login='pz_cashier_no_email',
                                groups='base.group_user,point_of_sale.group_pos_user,account.group_account_invoice')
        cashier.partner_id.email = False
        journal = self.env['account.journal'].create({
            'name': 'Cash Log Test', 'code': 'PZLOG', 'type': 'cash',
        })
        method = self.env['pos.payment.method'].create({
            'name': 'Cash Log Test', 'journal_id': journal.id,
        })
        config = self.env['pos.config'].create({
            'name': 'Cash Log Test', 'payment_method_ids': [Command.set(method.ids)],
        })
        # 原生 create 返回提权记录，后续操作恢复真实 RPC 的收银员环境。
        session = self.env['pos.session'].with_user(cashier).create({'config_id': config.id}).with_user(cashier)
        self.assertFalse(session.env.su)
        self.assertFalse(session.env.user.partner_id.email)
        session.set_cashbox_pos(0, 'Opening <test>')
        for direction, amount in [('in', 100), ('out', 40)]:
            session.try_cash_in_out(direction, amount, 'test', {'translatedType': direction})
            session.log_partner_message(cashier.partner_id.id, direction, 'CASH_DRAWER_ACTION')
        self.assertTrue(session.post_closing_cash_details(60)['successful'])
        session.update_closing_control_state_session('Closing note')
        self.assertTrue(session.close_session_from_ui()['successful'])
        self.assertEqual(session.state, 'closed')
        self.assertEqual(session.cash_register_balance_end_real, 60)
        logs = session.message_ids.filtered(lambda m: m.author_id == cashier.partner_id)
        for text in ('Opening &lt;test&gt;', 'opened (in)', 'opened (out)', 'Closing note',
                     'Point of Sale Session ended'):
            log = logs.filtered(lambda m: text in m.body)
            self.assertEqual(len(log), 1, text)
            self.assertTrue(log.is_internal)
            self.assertFalse(log.notification_ids)
        with self.assertRaises(UserError):
            session.with_context(_pz_session_log=True).message_post(body='Ordinary message')

    def test_cash_move_amount(self):
        # 回滚事务内验证反向记账、超额支出、全额取出及余额用尽后的重复支出。
        journal = self.env['account.journal'].create({
            'name': 'Cash Move Test', 'code': 'PZCMT', 'type': 'cash',
        })
        method = self.env['pos.payment.method'].create({
            'name': 'Cash Move Test', 'journal_id': journal.id,
        })
        config = self.env['pos.config'].create({
            'name': 'Cash Move Test', 'payment_method_ids': [Command.link(method.id)],
        })
        session = self.env['pos.session'].create({'config_id': config.id}).with_context(lang='en_US')
        extras = {'translatedType': 'Cash'}
        for direction, amount in [('out', -1), ('out', 0), ('in', -1), ('out', 0.001)]:
            with self.subTest(direction=direction, amount=amount), self.assertRaises(UserError):
                session.try_cash_in_out(direction, amount, '', extras)
        self.assertFalse(session.statement_line_ids)
        session.try_cash_in_out('in', 100, '', extras)
        with self.assertRaisesRegex(UserError, 'cannot exceed'):
            session.try_cash_in_out('out', 100.01, '', extras)
        session.try_cash_in_out('out', 100, '', extras)
        with self.assertRaisesRegex(UserError, 'cannot exceed'):
            session.try_cash_in_out('out', 0.01, '', extras)
        self.assertEqual(sorted(session.statement_line_ids.mapped('amount')), [-100, 100])
