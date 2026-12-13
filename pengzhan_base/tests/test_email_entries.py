from lxml import etree

from odoo.tests import TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval


@tagged('post_install', '-at_install')
class TestEmailEntries(TransactionCase):

    def test_document_buttons_and_print(self):
        # 合并后的单据视图覆盖所有状态，打印和确认等正常业务入口继续保留。
        for model, xmlid, method in (
            ('purchase.order', 'purchase.purchase_order_form', 'action_rfq_send'),
            ('sale.order', 'sale.view_order_form', 'action_quotation_send'),
            ('account.move', 'account.view_move_form', 'action_invoice_sent'),
        ):
            if model not in self.env:
                continue
            arch = etree.fromstring(self.env[model].get_view(self.env.ref(xmlid).id)['arch'])
            buttons = arch.xpath('.//button[@name="%s"]' % method)
            self.assertTrue(buttons, model)
            self.assertTrue(all(safe_eval(b.get('invisible')) for b in buttons), model)
        purchase = self.env['purchase.order'].get_view(self.env.ref('purchase.purchase_order_form').id)
        arch = etree.fromstring(purchase['arch'])
        self.assertTrue(arch.xpath('.//button[@name="button_confirm"]'))
        self.assertTrue(arch.xpath('.//button[@name="print_quotation"]'))

    def test_log_notes_and_sms_preserved(self):
        # 邮件编辑器中的记录备注仍可操作，短信发送不被同名 send 方法误伤。
        arch = etree.fromstring(self.env['mail.compose.message'].get_view()['arch'])
        buttons = arch.xpath('.//button[@name="action_send_mail"]')
        self.assertEqual(len(buttons), 2)
        self.assertEqual(sum(not safe_eval(b.get('invisible'), {'subtype_is_log': True})
                             for b in buttons), 1)
        self.assertTrue(all(safe_eval(b.get('invisible'), {'subtype_is_log': False})
                            for b in buttons))
        sms = etree.fromstring(self.env['sms.sms'].get_view()['arch'])
        send = sms.xpath('.//button[@name="send"]')[0]
        self.assertFalse(safe_eval(send.get('invisible'), {'state': 'outgoing', 'to_delete': False}))

    def test_bound_actions_preserve_reports(self):
        # 管理员也不能从批量操作绕回邮件入口；打印报告及短信动作继续显示。
        actions = self.env['ir.actions.actions']
        for model, xmlid in (
            ('res.partner', 'mail.action_partner_mass_mail'),
            ('stock.picking', 'stock.action_lead_mass_mail'),
            ('account.payment', 'account.account_send_payment_receipt_by_email_action_multi'),
            ('account.move', 'account.invoice_send'),
        ):
            binding = actions.get_bindings(model)
            self.assertNotIn(self.env.ref(xmlid).id,
                             [a['id'] for group in binding.values() for a in group])
        binding = actions.get_bindings('account.payment')
        self.assertIn(self.env.ref('account.action_report_payment_receipt').id,
                      [a['id'] for a in binding.get('report', [])])
        binding = actions.get_bindings('res.partner')
        self.assertIn(self.env.ref('sms.res_partner_act_window_sms_composer_multi').id,
                      [a['id'] for a in binding.get('action', [])])

    def test_followup_email_condition(self):
        # 催款邮件选中时不能发送；关闭邮件后的纯打印或短信流程沿用原条件。
        if 'account_followup.manual_reminder' not in self.env:
            self.skipTest('Optional follow-up module is not installed')
        view = self.env['account_followup.manual_reminder'].get_view()
        buttons = etree.fromstring(view['arch']).xpath('.//button[@name="process_followup"]')
        self.assertEqual(len(buttons), 3)
        for email, sms, printing, visible in ((True, False, True, 0),
                                            (False, False, True, 1),
                                            (False, True, False, 1)):
            self.assertEqual(sum(not safe_eval(b.get('invisible'),
                                              {'email': email, 'sms': sms, 'print': printing})
                                 for b in buttons), visible)
