from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class PosConfig(models.Model):
    _inherit = 'pos.config'

    agt_upload_enabled = fields.Boolean(
        string='Upload Invoices to AGT', default=False,
        help='Queue posted invoices and credit notes from this point of sale for AGT upload.',
    )

    @api.constrains('agt_upload_enabled', 'invoice_journal_id', 'company_id')
    def _check_agt_upload_configuration(self):
        # 开启前检查同公司配置和主票、退款系列，避免收银付款后才发现无法编号。
        for config in self.filtered('agt_upload_enabled'):
            config.company_id._agt_upload_config(required=True)
            journal = config.invoice_journal_id
            if not journal or journal.company_id != config.company_id:
                raise ValidationError(_('Select an invoice journal belonging to this POS company.'))
            journal._agt_validate_selected_sequence(journal.agt_sequence_id, 'invoice', required=True)
            journal._agt_validate_selected_sequence(journal.agt_refund_sequence_id, 'refund', required=True)
