# Part of Odoo. See LICENSE file for full copyright and licensing details.
import csv

from odoo import models, Command, fields, api, _
from odoo.addons.account.models.chart_template import template
from odoo.exceptions import UserError
from odoo.tools import file_open


# 商品转售的库存资产、入库暂记及出库成本过渡科目；不改变费用科目。
AO_STOCK_ACCOUNTS = {
    'property_stock_valuation_account_id': ('ao_2611', 'asset_current'),
    'property_stock_account_input_categ_id': ('ao_3281', 'liability_current'),
    'property_stock_account_output_categ_id': ('ao_2612', 'asset_current'),
}


class AccountChartTemplate(models.AbstractModel):
    _inherit = 'account.chart.template'
    
    @template('ao')
    def _get_ao_template_data(self):
        """为新初始化的安哥拉公司提供科目默认值，包括商品库存的三个科目。"""
        return {
            'code_digits': '1',
            'property_account_receivable_id': 'ao_31121001',
            'property_account_payable_id': 'ao_32121001',
            'property_account_expense_categ_id': 'ao_212111',
            'property_account_income_categ_id': 'ao_6111',
            **{field: values[0] for field, values in AO_STOCK_ACCOUNTS.items()},
        }

    @api.model
    def _fill_ao_stock_account_defaults(self):
        """升级时仅补齐安哥拉公司的空默认值，保留类别覆盖及已配置科目。"""
        for company in self.env['res.company'].search([('chart_template', '=', 'ao')]):
            properties = self.env['ir.property'].with_company(company)
            current = {
                field: properties._get(field, 'product.category')
                for field in AO_STOCK_ACCOUNTS
            }
            missing = {}
            for field, (xmlid, account_type) in AO_STOCK_ACCOUNTS.items():
                if current[field]:
                    continue
                # 使用公司独立的外部 ID，不按名称猜测，不借用其他公司的科目。
                account = self.env.ref('account.%s_%s' % (company.id, xmlid),
                                       raise_if_not_found=False)
                if (not account or account._name != 'account.account'
                        or account.company_id != company or account.deprecated
                        or account.account_type != account_type):
                    raise UserError(_(
                        'Cannot fill inventory defaults for %(company)s: account %(account)s is missing or invalid.',
                        company=company.display_name, account=xmlid,
                    ))
                missing[field] = account
            if not missing:
                continue
            resolved = {**current, **missing}
            valuation = resolved['property_stock_valuation_account_id']
            if valuation in (
                resolved['property_stock_account_input_categ_id'],
                resolved['property_stock_account_output_categ_id'],
            ):
                raise UserError(_(
                    'Cannot fill inventory defaults for %(company)s: valuation and input/output accounts must differ.',
                    company=company.display_name,
                ))
            for field, account in missing.items():
                properties._set_default(field, 'product.category', account.id, company=company)

    @api.model
    def _fill_ao_account_name_translations(self):
        """包含汇总科目补齐现有科目及分组译名，仅替换原始名称或缺失译文。"""
        languages = [code for code, _name in self.env['res.lang'].get_installed()
                     if code == 'zh_CN' or code.startswith('pt_')]
        if not languages:
            return
        companies = self.env['res.company'].search([('chart_template', '=', 'ao')])
        for model in ('account.account', 'account.group'):
            path = 'l10n_ao_account/data/template/%s-ao.csv' % model
            with file_open(path, 'r') as stream:
                for row in csv.DictReader(stream):
                    for company in companies:
                        record = self.env.ref('account.%s_%s' % (company.id, row['id']),
                                              raise_if_not_found=False)
                        if not record or record._name != model:
                            continue
                        # Odoo 17 读取字段也经过 _search；翻译须包含汇总科目，避免被业务过滤排除。
                        record = record.with_context(show_view_accounts=True)
                        if record.company_id != company:
                            continue
                        stored = record._fields['name']._get_stored_translations(record)
                        # 用户改过科目原名时不套用模板译文，避免把自定义名称翻译成旧含义。
                        if not stored or stored.get('en_US') != row['name']:
                            continue
                        values = {}
                        for lang in languages:
                            translated = row.get('name@zh_CN' if lang == 'zh_CN' else 'name@pt')
                            if (translated and stored.get(lang) in (None, row['name'])
                                    and stored.get(lang) != translated):
                                values[lang] = translated
                        if values:
                            record.update_field_translations('name', values)
    
    
    @template('ao', 'account.journal')
    def _get_ao_account_journal(self):
        return {
            'sale': {'refund_sequence': False},
            'purchase': {'refund_sequence': False},
            'bank': {'payment_sequence': False},
            'cash': {'payment_sequence': False},
        }
    
    
    @template('ao', 'res.company')
    def _get_ao_res_company(self):
        return {
            self.env.company.id: {
                'account_fiscal_country_id': 'base.ao',
                'anglo_saxon_accounting': True,
                'cash_account_code_prefix': '4510', 
                'bank_account_code_prefix': '4311', 
                'transfer_account_code_prefix': '471', 
                'income_currency_exchange_account_id': 'ao_6621', 
                'expense_currency_exchange_account_id': 'ao_7621', 
                'account_journal_early_pay_discount_loss_account_id': 'ao_7631', 
                'account_journal_early_pay_discount_gain_account_id': 'ao_6631',
                'account_default_pos_receivable_account_id': 'ao_31121001', 
                'default_cash_difference_income_account_id': 'ao_6382',
                'default_cash_difference_expense_account_id': 'ao_7582',
                'account_sale_tax_id': 'iva_bens_sales',
                'account_purchase_tax_id': 'iva_bens_purchase',
            },
        }

    
    @api.model
    def _get_country_codes(self):
        """ Load for Angolan COmpanies """
        return ["AO"]
    
    
    @template(model='account.journal')
    def _get_account_journal(self, template_code):
        """保留安哥拉日记账配置，其他国家沿用 Odoo 17 标准模板。"""
        if self.env.company.country_id.code in self._get_country_codes():
            return {
                "sale": {
                    'name': _('Customer Invoices'),
                    'type': 'sale',
                    'code': _('INV'),
                    'show_on_dashboard': True,
                    'color': 11,
                    'sequence': 1,
                    'restrict_mode_hash_table': False,
                    'saft_invoice_type': 'FT',
                    'default_account_id': 'ao_6111',
                },
                "invoice_receipt": {
                    'name': _('Sales Invoice/Receipt'),
                    'type': 'sale',
                    'code': _('FR'),
                    'show_on_dashboard': True,
                    'color': 11,
                    'sequence': 6,
                    'restrict_mode_hash_table': False,
                    'saft_invoice_type': 'FR',
                    'default_account_id': 'ao_6111',
                },
                "purchase": {
                    'name': _('Supplier Invoices'),
                    'type': 'purchase',
                    'code': _('BILL'),
                    'show_on_dashboard': True,
                    'color': 11,
                    'sequence': 7,
                    'restrict_mode_hash_table': False,
                    'saft_invoice_type': 'FT',
                    'default_account_id': 'ao_212111',
                },
                "bank": {
                    'name': _('Bank'),
                    'type': 'bank',
                    'show_on_dashboard': True,
                    'sequence': 8,
                    'restrict_mode_hash_table': False,
                    'saft_receipt_type': 'RC',
                },
                "cash": {
                    'name': _('Cash'),
                    'type': 'cash',
                    'show_on_dashboard': True,
                    'sequence': 9,
                    'restrict_mode_hash_table': False,
                    'saft_receipt_type': 'RC',
                },
                "general": {
                    'name': _('General'),
                    'type': 'general',
                    'code': _('MISC'),
                    'show_on_dashboard': True,
                    'sequence': 10,
                    'restrict_mode_hash_table': False,
                },
                "sale_debit": {
                    'name': _('Customer Debit Notes'),
                    'type': 'sale',
                    'code': _('NDV'),
                    'show_on_dashboard': True,
                    'color': 11,
                    'sequence': 11,
                    'restrict_mode_hash_table': False,
                    'saft_invoice_type': 'ND',
                    'default_account_id': 'ao_6111',
                },
                "purchase_debit": {
                    'name': _('Supplier Debit Notes'),
                    'type': 'purchase',
                    'code': _('NDF'),
                    'show_on_dashboard': True,
                    'color': 11,
                    'sequence': 12,
                    'restrict_mode_hash_table': False,
                    'saft_invoice_type': 'ND',
                    'default_account_id': 'ao_212111',
                },
                "autoinvoice": {
                    'name': _('Autofacturação'),
                    'type': 'purchase',
                    'code': _('AF'),
                    'show_on_dashboard': True,
                    'color': 11,
                    'sequence': 13,
                    'restrict_mode_hash_table': False,
                    'saft_invoice_type': 'AF',
                    'default_account_id': 'ao_212111',
                },
                "exch": {
                    'name': _('Exchange Difference'),
                    'type': 'general',
                    'code': _('EXCH'),
                    'show_on_dashboard': False,
                    'sequence': 14,
                    'restrict_mode_hash_table': False,
                },
                "caba": {
                    'name': _('Impostos de Fundo de Caixa'),
                    'type': 'general',
                    'code': _('CABA'),
                    'show_on_dashboard': False,
                    'sequence': 15,
                    'restrict_mode_hash_table': False,
                },
                "withholding_tax": {
                    'name': _('Withholding Tax'),
                    'type': 'general',
                    'code': _('RET'),
                    'show_on_dashboard': False,
                    'sequence': 20,
                    'saft_transaction_type': 'N',
                    'restrict_mode_hash_table': False,
                },
                "opening_journal": {
                    'name': _('Abertura'),
                    'type': 'general',
                    'code': _('ABT'),
                    'show_on_dashboard': False,
                    'sequence': 30,
                    'restrict_mode_hash_table': False,
                    'payment_debit_account_id': 'ao_911',
                    'payment_credit_account_id': 'ao_922',
                },
                "regularizacoes_journal": {
                    'name': _('Regularizações'),
                    'type': 'general',
                    'code': _('REG'),
                    'show_on_dashboard': False,
                    'sequence': 31,
                    'restrict_mode_hash_table': False,
                    'saft_transaction_type': 'R',
                },
                "apuramentos_journal": {
                    'name': _('Apuramentos'),
                    'type': 'general',
                    'code': _('APR'),
                    'show_on_dashboard': False,
                    'sequence': 32,
                    'restrict_mode_hash_table': False,
                    'saft_transaction_type': 'A',
                },
                "resultados_journal": {
                    'name': _('Resultados'),
                    'type': 'general',
                    'code': _('RST'),
                    'show_on_dashboard': False,
                    'sequence': 33,
                    'restrict_mode_hash_table': False,
                    'saft_transaction_type': 'J',
                },
            }
        return super()._get_account_journal(template_code)
