# Part of Odoo. See LICENSE file for full copyright and licensing details.
import csv

from odoo import models, Command, fields, api, _
from odoo.addons.account.models.chart_template import template
from odoo.exceptions import UserError
from odoo.tools import file_open


# 商品转售的库存资产、入库暂记及出库成本过渡科目。
AO_STOCK_ACCOUNTS = {
    'property_stock_valuation_account_id': ('ao_2611', 'asset_current'),
    'property_stock_account_input_categ_id': ('ao_3281', 'liability_current'),
    'property_stock_account_output_categ_id': ('ao_2612', 'asset_current'),
}


# 日记账模板使用英文源名，并通过 Odoo 模板翻译列提供中葡显示。
AO_JOURNAL_NAMES = {
    'sale': ('Customer Invoices', '客户发票', 'Faturas de Cliente'),
    'invoice_receipt': ('Sales Invoice/Receipt', '销售发票及收据', 'Fatura/Recibo'),
    'purchase': ('Supplier Invoices', '供应商账单', 'Faturas de Fornecedor'),
    'bank': ('Bank', '银行', 'Banco'),
    'cash': ('Cash', '现金', 'Numerário'),
    'general': ('General', '普通日记账', 'Operações Diversas'),
    'sale_debit': ('Customer Debit Notes', '客户借项通知单', 'Notas de Débito de Clientes'),
    'purchase_debit': ('Supplier Debit Notes', '供应商借项通知单', 'Notas de Débito de Fornecedores'),
    'autoinvoice': ('Self-Billing', '自开票', 'Autofacturação'),
    'exch': ('Exchange Difference', '汇兑差额', 'Diferenças Cambiais'),
    'caba': ('Cash Basis Taxes', '收付实现制税项', 'Impostos em Regime de Caixa'),
    'withholding_tax': ('Withholding Tax', '预扣税', 'Retenção na Fonte'),
    'opening_journal': ('Opening Entries', '期初余额', 'Abertura'),
    'regularizacoes_journal': ('Adjustments', '期末调整', 'Regularizações'),
    'apuramentos_journal': ('Closing Entries', '期末结转', 'Apuramentos'),
    'resultados_journal': ('Profit and Loss', '损益结转', 'Resultados'),
    'hr_payroll_account_journal': ('Salaries', '工资', 'Salários'),
    'inventory_valuation': ('Inventory Valuation', '库存计价', 'Valorização de Inventário'),
}


class AccountChartTemplate(models.AbstractModel):
    _inherit = 'account.chart.template'

    @api.model
    def _fill_ao_journal_name_translations(self):
        """为模板日记账和默认销售点日记账补齐中葡译名，仅修改名称。"""
        legacy = {
            'autoinvoice': 'Autofacturação', 'caba': 'Impostos de Fundo de Caixa',
            'opening_journal': 'Abertura', 'regularizacoes_journal': 'Regularizações',
            'apuramentos_journal': 'Apuramentos', 'resultados_journal': 'Resultados',
        }
        languages = [code for code, _name in self.env['res.lang'].get_installed()]
        for company in self.env['res.company'].search([('chart_template', '=', 'ao')]):
            journals = []
            for xmlid, names in AO_JOURNAL_NAMES.items():
                journal = self.env.ref('account.%s_%s' % (company.id, xmlid), raise_if_not_found=False)
                if journal and journal._name == 'account.journal' and journal.company_id == company:
                    journals.append((journal, names, (names[0], legacy.get(xmlid))))
            # 销售点日记账由 POS 创建而无模板外部 ID，只处理标准默认名称。
            for journal in self.env['account.journal'].search([
                ('company_id', '=', company.id), ('type', '=', 'general'),
            ]):
                if journal.with_context(lang='en_US').name in ('Point of Sale', '销售点'):
                    journals.append((journal, ('Point of Sale', '销售点', 'Ponto de Venda'),
                                     ('Point of Sale', '销售点')))
            for journal, (english, chinese, portuguese), originals in journals:
                journal = journal.with_context(lang='en_US')
                if journal.name not in originals:
                    continue
                if journal.name != english:
                    journal.name = english
                translations = {'zh_CN': chinese} if 'zh_CN' in languages else {}
                translations.update({lang: portuguese for lang in languages if lang.startswith('pt_')})
                if translations:
                    journal.update_field_translations('name', translations)

    @api.model
    def _simplify_ao_chinese_account_names(self):
        """按新版模板删除中文地域限定；仅更新安哥拉模块科目的中文名称。"""
        companies = self.env['res.company'].search([('chart_template', '=', 'ao')])
        for model in ('account.account', 'account.group'):
            with file_open('l10n_ao_account/data/template/%s-ao.csv' % model, 'r') as stream:
                for row in csv.DictReader(stream):
                    translated = row.get('name@zh_CN')
                    if not translated or '国内' in translated:
                        continue
                    for company in companies:
                        record = self.env.ref('account.%s_%s' % (company.id, row['id']),
                                              raise_if_not_found=False)
                        if not record or record._name != model:
                            continue
                        record = record.with_context(show_view_accounts=True)
                        if record.company_id != company:
                            continue
                        stored = record._fields['name']._get_stored_translations(record)
                        if '国内' in (stored or {}).get('zh_CN', ''):
                            record.update_field_translations('name', {'zh_CN': translated})

    @api.model
    def _migrate_ao_trade_accounts(self):
        """修正原模板的贸易默认值和译名；保留自定义科目映射及历史分录。"""
        old_names = {
            'ao_2611': 'Mp-Existências',
            'ao_2612': 'Mp-Ap.Custo exist.vend.e cons.',
            'ao_3281': 'Facturas em recepção e conferência',
            'ao_6131': 'Mercado nacional',
            'ao_31121001': 'Clientes Gerais',
            'ao_32121001': 'Fornecedores Gerais',
            'ao_7161': None,
        }
        with file_open('l10n_ao_account/data/template/account.account-ao.csv', 'r') as stream:
            rows = {row['id']: row for row in csv.DictReader(stream) if row['id'] in old_names}
        languages = [code for code, _name in self.env['res.lang'].get_installed()]
        for company in self.env['res.company'].search([('chart_template', '=', 'ao')]):
            accounts = self.env['account.account'].with_company(company).with_context(
                lang='en_US', show_view_accounts=True)
            resolved = {}
            for xmlid, row in rows.items():
                external_id = 'account.%s_%s' % (company.id, xmlid)
                account = self.env.ref(external_id, raise_if_not_found=False)
                if not account and xmlid == 'ao_7161':
                    # 不按编号认领用户已有的科目，避免把独立配置误当成模块数据。
                    if accounts.search_count([('company_id', '=', company.id), ('code', '=', row['code'])]):
                        raise UserError(_('Account code 7161 already exists without the localization reference. Review it before upgrading.'))
                    account = accounts.create({
                        'code': row['code'], 'name': row['name'],
                        'account_type': row['account_type'], 'company_id': company.id,
                    })
                    self.env['ir.model.data'].create({
                        'module': 'account', 'name': '%s_%s' % (company.id, xmlid),
                        'model': 'account.account', 'res_id': account.id, 'noupdate': True,
                    })
                if (not account or account._name != 'account.account'
                        or account.company_id != company or account.deprecated
                        or account.account_type != row['account_type']):
                    raise UserError(_('The trading account is missing or incompatible: %s', external_id))
                account = account.with_context(lang='en_US', show_view_accounts=True)
                # 仅替换旧模板原名；已由用户重新命名的科目不覆盖。
                if account.name in (old_names[xmlid], row['name']):
                    account.name = row['name']
                    translations = {'zh_CN': row['name@zh_CN']} if 'zh_CN' in languages else {}
                    translations.update({lang: row['name@pt'] for lang in languages if lang.startswith('pt_')})
                    if translations:
                        account.update_field_translations('name', translations)
                if row['reconcile'] == 'True' and not account.reconcile:
                    account.reconcile = True
                resolved[xmlid] = account
            properties = self.env['ir.property'].with_company(company)
            for field, old_xmlid, new_xmlid in (
                ('property_account_expense_categ_id', 'ao_212111', 'ao_7161'),
                ('property_account_income_categ_id', 'ao_6111', 'ao_6131'),
            ):
                old = self.env.ref('account.%s_%s' % (company.id, old_xmlid), raise_if_not_found=False)
                current = properties._get(field, 'product.category')
                if not current or current == old:
                    properties._set_default(field, 'product.category', resolved[new_xmlid].id, company=company)
            for journal_xmlid, old_xmlid, new_xmlid in (
                ('sale', 'ao_6111', 'ao_6131'),
                ('invoice_receipt', 'ao_6111', 'ao_6131'),
                ('sale_debit', 'ao_6111', 'ao_6131'),
                ('purchase', 'ao_212111', 'ao_7161'),
                ('purchase_debit', 'ao_212111', 'ao_7161'),
                ('autoinvoice', 'ao_212111', 'ao_7161'),
            ):
                journal = self.env.ref('account.%s_%s' % (company.id, journal_xmlid), raise_if_not_found=False)
                old = self.env.ref('account.%s_%s' % (company.id, old_xmlid), raise_if_not_found=False)
                if journal and journal.company_id == company and journal.default_account_id == old:
                    journal.default_account_id = resolved[new_xmlid]

    def _pre_reload_data(self, company, template_data, data):
        """模板重载需读取汇总科目；仅调整此流程的展示过滤，保留原生权限检查。"""
        return super(AccountChartTemplate, self.with_context(
            show_view_accounts=True,
        ))._pre_reload_data(company, template_data, data)
    
    @template('ao')
    def _get_ao_template_data(self):
        """为新初始化的安哥拉公司提供科目默认值，包括商品库存的三个科目。"""
        return {
            'code_digits': '1',
            'property_account_receivable_id': 'ao_31121001',
            'property_account_payable_id': 'ao_32121001',
            'property_account_expense_categ_id': 'ao_7161',
            'property_account_income_categ_id': 'ao_6131',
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
        """初始化日记账中葡名称，保留原有序列配置及可选工资模块边界。"""
        journals = {
            'sale': {'refund_sequence': False},
            'purchase': {'refund_sequence': False},
            'bank': {'payment_sequence': False},
            'cash': {'payment_sequence': False},
        }
        for xmlid, (english, chinese, portuguese) in AO_JOURNAL_NAMES.items():
            if xmlid == 'hr_payroll_account_journal' and 'hr.payslip' not in self.env:
                continue
            journals.setdefault(xmlid, {}).update({
                'name': english, 'name@zh_CN': chinese, 'name@pt': portuguese,
            })
        return journals
    
    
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
                    'default_account_id': 'ao_6131',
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
                    'default_account_id': 'ao_6131',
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
                    'default_account_id': 'ao_7161',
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
                    'default_account_id': 'ao_6131',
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
                    'default_account_id': 'ao_7161',
                },
                "autoinvoice": {
                    'name': _('Self-Billing'),
                    'type': 'purchase',
                    'code': _('AF'),
                    'show_on_dashboard': True,
                    'color': 11,
                    'sequence': 13,
                    'restrict_mode_hash_table': False,
                    'saft_invoice_type': 'AF',
                    'default_account_id': 'ao_7161',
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
                    'name': _('Cash Basis Taxes'),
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
                    'name': _('Opening Entries'),
                    'type': 'general',
                    'code': _('ABT'),
                    'show_on_dashboard': False,
                    'sequence': 30,
                    'restrict_mode_hash_table': False,
                    'payment_debit_account_id': 'ao_911',
                    'payment_credit_account_id': 'ao_922',
                },
                "regularizacoes_journal": {
                    'name': _('Adjustments'),
                    'type': 'general',
                    'code': _('REG'),
                    'show_on_dashboard': False,
                    'sequence': 31,
                    'restrict_mode_hash_table': False,
                    'saft_transaction_type': 'R',
                },
                "apuramentos_journal": {
                    'name': _('Closing Entries'),
                    'type': 'general',
                    'code': _('APR'),
                    'show_on_dashboard': False,
                    'sequence': 32,
                    'restrict_mode_hash_table': False,
                    'saft_transaction_type': 'A',
                },
                "resultados_journal": {
                    'name': _('Profit and Loss'),
                    'type': 'general',
                    'code': _('RST'),
                    'show_on_dashboard': False,
                    'sequence': 33,
                    'restrict_mode_hash_table': False,
                    'saft_transaction_type': 'J',
                },
            }
        return super()._get_account_journal(template_code)
