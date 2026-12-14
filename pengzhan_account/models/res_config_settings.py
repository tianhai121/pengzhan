from lxml import etree

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    pz_defer_pos_defaults = fields.Boolean(
        string='Validate POS defaults after chart installation',
        compute='_compute_pz_defer_pos_defaults',
    )

    @api.depends(lambda self: ['company_id', 'company_id.chart_template', 'chart_template',
                              'has_accounting_entries'] + (['pos_config_id'] if 'pos.config' in self.env else []))
    def _compute_pz_defer_pos_defaults(self):
        """仅对切换前已缺少默认配置的本公司普通门店延期校验，完整门店仍按原规则保存。"""
        for settings in self:
            company = settings.company_id
            pos = settings.pos_config_id if 'pos.config' in self.env else None
            settings.pz_defer_pos_defaults = bool(
                pos and company == self.env.company and pos.company_id == company
                and company.country_id.code == 'AO' and company.chart_template == 'ao'
                and settings.chart_template == 'cn_large_bis' and not settings.has_accounting_entries
                and not company.parent_id and not pos.module_pos_restaurant and not pos.has_active_session
                and not (pos.payment_method_ids and pos.journal_id and pos.invoice_journal_id)
            )

    @api.model
    def _get_view(self, view_id=None, view_type='form', **options):
        """POS 是可选模块。只修改合并视图中三个原生必填条件，缓存中不保存公司状态。"""
        arch, view = super()._get_view(view_id, view_type, **options)
        if view_type == 'form' and 'pos.config' in self.env:
            for marker in arch.xpath("//field[@name='pos_company_has_template']"):
                marker.addnext(etree.Element('field', name='pz_defer_pos_defaults', invisible='1'))
            for node in arch.xpath("//field[@required='pos_company_has_template']"):
                if node.get('name') in ('pos_payment_method_ids', 'pos_journal_id', 'pos_invoice_journal_id'):
                    node.set('required', 'pos_company_has_template and not pz_defer_pos_defaults')
        return arch, view

    def set_values(self):
        """原生模板加载会重建付款方式和日记账，未补齐时阻止本次设置事务提交。"""
        pos = self.pos_config_id if self.pz_defer_pos_defaults else None
        result = super().set_values()
        if pos and not (pos.payment_method_ids and pos.journal_id and pos.invoice_journal_id):
            raise UserError(_('POS payment methods and journals could not be initialized.'))
        return result
