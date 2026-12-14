from odoo import Command, _, models
from odoo.exceptions import UserError

from .journals import AO_JOURNAL_NAMES

# 只为用途明确的明细指定活动。内部划拨、折旧、过渡和损益结转不作现金收付。
CASH_FLOW = {
    'operating': """
        112300 140100 140200 140300 140500 140800 141100 142100
        220300 221100 222100 500100 510100 520100 530100
        600100 605100 602100 603100 604100
        640200 640300 642100 651100 653100 654100 654200
        660100 660200 680100 999100 999200
    """.split(),
    'investing': """
        110100 150100 150300 151100 152100 160100 160400 160500 160600
        170100 171100 162100 162300 163100 601100 611100
    """.split(),
    'financing': '200100 200300 200400 250100 270100 641100'.split(),
}


class PengzhanChart(models.AbstractModel):
    _inherit = 'account.chart.template'

    def _load(self, template_code, company, install_demo):
        """仅允许无分录的安哥拉公司切换，避免混用两套科目或跳过旧汇总节点。"""
        if template_code != 'cn_large_bis' or company.country_id.code != 'AO':
            return super()._load(template_code, company, install_demo)
        switching = company.chart_template != template_code and not company.parent_id
        if switching and company.root_id._existing_accounting():
            raise UserError(_('Switching to Large Business requires a company without journal items.'))
        result = super(PengzhanChart, self.with_context(show_view_accounts=True))._load(
            template_code, company, install_demo,
        )
        if switching:
            # 不允许原生初始化额外生成折扣、转账、银行等辅助科目。
            accounts = self.env['account.account'].with_context(show_view_accounts=True).search([
                ('company_id', '=', company.id),
            ])
            source = self._parse_csv(template_code, 'account.account', module='l10n_cn')
            if len(accounts) != 146 or set(accounts.mapped('code')) != {r['code'] for r in source.values()}:
                raise UserError(_('The accounts do not match the 146 original Large Business codes.'))
        return result

    def _get_chart_template_data(self, template_code):
        """在原生模板合并后、解析外部 ID 前设置鹏展默认值，不替换中国本土公司的配置。"""
        data = super()._get_chart_template_data(template_code)
        company = self.env.company
        if template_code != 'cn_large_bis' or company.country_id.code != 'AO':
            return data

        accounts = data['account.account']
        refs = {values['code']: ref for ref, values in accounts.items()}
        for code in ('100201', '100202', '100203', '100300', '140100', '140700'):
            accounts[refs[code]].update(account_type='asset_current', reconcile=True)
        for activity, codes in CASH_FLOW.items():
            tag = self.env.ref('account.account_tag_' + activity)
            for code in codes:
                accounts[refs[code]]['tag_ids'] = [Command.link(tag.id)]

        data['template_data'].update({
            'anglo_saxon_accounting': True,
            'property_stock_valuation_account_id': refs['140500'],
            'property_stock_account_input_categ_id': refs['140100'],
            'property_stock_account_output_categ_id': refs['140700'],
        })
        data['res.company'][company.id].update({
            'account_fiscal_country_id': 'base.ao',
            'anglo_saxon_accounting': True,
            'transfer_account_id': refs['100300'],
            'account_journal_early_pay_discount_gain_account_id': refs['605100'],
            'account_journal_early_pay_discount_loss_account_id': refs['660300'],
            'account_sale_tax_id': 'pz_iva_sale',
            'account_purchase_tax_id': 'pz_iva_purchase',
        })
        data['account.tax.group'] = {
            'pz_iva': {'name': 'IVA 14%', 'country_id': 'base.ao', 'tax_group_type': 'iva'},
        }
        data['account.tax'] = {
            'pz_iva_' + usage: self._pz_iva_tax(usage, refs['222100'])
            for usage in ('sale', 'purchase')
        }
        self._pz_journals(data['account.journal'], refs)
        return data

    def _pz_iva_tax(self, usage, account):
        """销售和采购均为含税 14%，发票与退款的税额共用应交税费。"""
        return {
            'name': 'IVA 14%', 'invoice_label': '14%', 'type_tax_use': usage,
            'amount_type': 'percent', 'amount': 14.0, 'price_include': True,
            'country_id': 'base.ao', 'tax_group_id': 'pz_iva',
            'tax_type': 'iva', 'tax_country_region': 'AO', 'saft_tax_type': 'IVA',
            'saft_tax_code': 'NOR', 'is_saft_included': True, 'saft_tax_description': 'IVA 14%',
            'repartition_line_ids': [
                Command.create(dict(document_type=document, repartition_type=kind,
                                    account_id=account if kind == 'tax' else False))
                for document in ('invoice', 'refund') for kind in ('base', 'tax')
            ],
        }

    def _pz_journals(self, journals, refs):
        """沿用安哥拉发票类型和日记账译名，期初余额由原生机制处理。"""
        for key, code, kind, doc in (
            ('sale', 'INV', 'sale', 'FT'), ('invoice_receipt', 'FR', 'sale', 'FR'),
            ('sale_debit', 'NDV', 'sale', 'ND'), ('purchase', 'BILL', 'purchase', 'FT'),
            ('purchase_debit', 'NDF', 'purchase', 'ND'), ('autoinvoice', 'AF', 'purchase', 'AF'),
        ):
            journals.setdefault(key, {}).update(
                type=kind, code=code, saft_invoice_type=doc,
                default_account_id=refs['600100' if kind == 'sale' else '640100'],
            )
        for key, code, kind in (
            ('withholding_tax', 'RET', 'N'), ('opening_journal', 'ABT', 'N'),
            ('regularizacoes_journal', 'REG', 'R'), ('apuramentos_journal', 'APR', 'A'),
            ('resultados_journal', 'RST', 'J'),
        ):
            journals[key] = dict(type='general', code=code, saft_transaction_type=kind,
                                 show_on_dashboard=False)
        for key in ('bank', 'cash'):
            journals[key].update(payment_sequence=False, saft_receipt_type='RC')
        for key in ('sale', 'purchase'):
            journals[key]['refund_sequence'] = False
        for key, (english, chinese, portuguese) in AO_JOURNAL_NAMES.items():
            if key in journals:
                journals[key].update({'name': english, 'name@zh_CN': chinese, 'name@pt': portuguese})
