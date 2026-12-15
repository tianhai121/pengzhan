from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCashMove(TransactionCase):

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
