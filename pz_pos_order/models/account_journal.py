from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class AccountJournal(models.Model):
    _inherit = 'account.journal'

    pos_cash_counterpart_id = fields.Many2one(
        'account.account', string='POS Cash Transfer Account',
        help='Used for POS cash deposits and withdrawals only. Leave empty to use the suspense account.',
        check_company=True, copy=False, ondelete='restrict',
        domain="[('company_id', '=', company_id), ('account_type', '=', 'asset_cash'), "
               "('deprecated', '=', False), ('id', '!=', default_account_id)]",
    )

    @api.constrains('pos_cash_counterpart_id', 'default_account_id', 'company_id', 'type', 'currency_id')
    def _check_pos_cash_counterpart(self):
        # 配置与记账前都检查，防止科目停用或币种改变后仍然划转。
        for journal in self:
            account = journal.pos_cash_counterpart_id
            if not account:
                continue
            if (journal.type != 'cash' or account == journal.default_account_id
                    or account.deprecated or account.account_type != 'asset_cash'
                    or account.company_id != journal.company_id):
                raise ValidationError(_(
                    "Select a different active bank or cash account of the same company for POS cash transfers."
                ))
            if account.currency_id and account.currency_id != (journal.currency_id or journal.company_id.currency_id):
                raise ValidationError(_("The POS cash transfer account must use the cash journal currency."))
