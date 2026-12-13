from odoo import api, models


# 按模型及技术方法名定位，避免误伤短信、单独打印和名称包含 send 的其他业务。
EMAIL_BUTTONS = {
    'purchase.order': {'action_rfq_send', 'send_reminder_preview'},
    'sale.order': {'action_quotation_send'},
    'sale.order.cancel': {'action_send_mail_and_cancel'},
    'account.move': {'action_invoice_sent'},
    'account.move.send': {'action_send_and_print'},
    'account.journal': {'action_send_reminder'},
    'mail.mail': {'send'},
    'mail.resend.message': {'resend_mail_action'},
    'mail.resend.partner': {'action_resend'},
    'mail.message.schedule': {'force_send'},
    'portal.share': {'action_send_mail'},
    'portal.wizard': {'action_grant_access', 'action_invite_again'},
    'portal.wizard.user': {'action_grant_access', 'action_invite_again'},
    'res.users': {'action_reset_password', 'action_totp_invite'},
    'digest.digest': {'action_send_manual'},
    'base.module.install.request': {'action_send_request'},
}

EMAIL_ACTIONS = (
    'mail.action_email_compose_message_wizard',
    'mail.action_partner_mass_mail',
    'stock.action_lead_mass_mail',
    'account.account_send_payment_receipt_by_email_action',
    'account.account_send_payment_receipt_by_email_action_multi',
    'account.invoice_send',
    'purchase.action_purchase_send_reminder',
    'auth_signup.action_send_password_reset_instructions',
    'auth_totp_mail.action_invite_totp',
    'account_followup.action_account_reports_customer_statements_do_followup',
)


class Base(models.AbstractModel):
    _inherit = 'base'

    @api.model
    def _get_view(self, view_id=None, view_type='form', **options):
        """在合并视图上隐藏已核对的邮件入口，兼容可选模块且不改变发送方法和权限。"""
        arch, view = super()._get_view(view_id, view_type, **options)
        names = EMAIL_BUTTONS.get(self._name, set())
        for node in arch.xpath('.//button[@type="object"] | .//widget[@button_name]'):
            if (node.get('button_name') or node.get('name')) in names:
                node.set('invisible', '1')
        if self._name == 'mail.compose.message':
            # 展开编辑器后的记录备注仍使用同一方法，仅隐藏实际邮件发送按钮。
            for node in arch.xpath('.//button[@name="action_send_mail"]'):
                if node.get('invisible') != 'not subtype_is_log':
                    node.set('invisible', '1')
        elif self._name == 'account_followup.manual_reminder':
            # 同一按钮兼容邮件、短信和打印；邮件选中时不提供执行入口。
            for node in arch.xpath('.//button[@name="process_followup"]'):
                node.set('invisible', '(%s) or email' % node.get('invisible', 'False'))
        elif self._name == 'res.config.settings':
            for node in arch.xpath('.//widget[@name="res_config_invite_users"]'):
                node.set('invisible', '1')
        elif self._name == 'mail.mail':
            action = self.env.ref('mail.action_email_compose_message_wizard')
            for node in arch.xpath('.//button[@type="action"]'):
                if node.get('name') == str(action.id):
                    node.set('invisible', '1')
        return arch, view


class IrActionsActions(models.Model):
    _inherit = 'ir.actions.actions'

    @api.model
    def get_bindings(self, model_name):
        """过滤操作菜单内的邮件动作，保留原权限筛选、打印动作和可复制的分享链接。"""
        bindings = super().get_bindings(model_name)
        hidden_ids = {
            action.id for xmlid in EMAIL_ACTIONS
            if (action := self.env.ref(xmlid, raise_if_not_found=False))
        }
        return {
            kind: [action for action in actions if action['id'] not in hidden_ids]
            for kind, actions in bindings.items()
        }
