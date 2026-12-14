import logging

from odoo import api, Command, models

_logger = logging.getLogger(__name__)

# 仅列出最终方案确认的科目编码。待确认项和非现金科目不参与写入。
AO_CASH_FLOW_CODES = {
    'account.account_tag_operating': """
        211111 211118 211121 211128 211211 211218 211221 211228 211311 211318 211321 211328 211411
        211418 211421 211428 211511 211518 211521 211528 212111 212118 212121 212128 214111 214118
        214121 214128 217111 217112 217121 217122 217131 217132 217141 217142 217151 217152 217211
        217212 217221 217222 218111 218112 218121 218122 218131 218132 218141 218142 218151 218152
        218211 218212 218241 218242 2191 2211 2221 2231 2241 2251 2291 2311 2411 2421 2491 2511 2521
        2611 2621 2691 2711 2712 2721 2722 2731 2732 2811 2812 2821 2822 3111001 3111002 31211 31212
        3161 3163 3181 3182 3191 3192 3193 32211 32212 32221 32222 3281 3292 3293 3411 3412 3413
        3415 3416 3417 3431 3432 34511 34521111 34521112 34521121 34521211 34521311 34521411
        345311111 345311112 345311211 345311212 345311311 345311312 345311411 345311412 345312111
        345312112 345313111 345313112 34531911 34532111 345411101 345411111 345411211 34542101
        34542111 34561 34562 34563 34571 34572 34573 34581 34582 34583 34584 34591 3471 3491 34921
        34922 36111 36121 36311 36321 3731 3732 3751 3753 6111 61121 61122 6121 61221 61222 6131
        61321 61322 6141 61421 61422 6151 6153 61711 61712 61713 61714 617211 617212 617213 617214
        617221 617222 617223 617224 61811 61812 61813 61814 618211 618212 618213 618214 618221
        618222 618223 618224 62111 62121 62122 6221 62221 62222 6281 62821 62822 6311 6312 6313 6314
        6321 6331 6381 6382 6383 66121 6631 68051 68102 7211 7213 7214 7215 7216 7217 7218 72211
        72213 72214 72215 72216 72217 72218 72221 72223 72224 72225 72226 72227 72228 7231 72321
        72322 7241 72421 72422 72511 72521 72522 7261 72621 72622 7271 72721 72722 72811 728211
        728212 728221 728222 7511 75121 75122 75211 75212 752131 752132 752133 752134 752141 752142
        752143 752144 752145 75215 75216 75217 75218 75220 752221 752222 752223 752224 75223 75224
        752261 752262 752263 752264 752265 75227 75228 75229 75230 752311 7523121 7523122 752321
        7523221 7523222 752331 752332 752341 752342 75235 752391 75311 75312 75318 75319 75322
        753291 753292 7541 7551 757011 757012 757013 757014 75702 75703 75704 75705 75706 75707
        75708 757101 757102 757901 757902 757903 757904 7581 7582 7583 76131 7631 7671 7672 7673
        78061 78062 78112
    """.split(),
    'account.account_tag_investing': """
        1111 1112 1113 11141 11142 11143 11211 11212 11213 11214 1122 1123 1131 1132 1133 1141 1142
        1151 1152 1153 1161 1162 1191 1211 1221 1231 1241 1291 1311 1312 1313 1321 1322 1323 1331
        1332 1333 1341 1351 1391 1392 1411 1421 1471 1481 1491 34512 34522111 34522112 34522121
        34542201 34542211 35211 35212 35213 35221 35222 35223 35231 35232 35233 35241 35242 35243
        371111 371112 371211 371212 371311 371312 372111 372112 372211 372212 372311 372312 3763
        4111 4112 4113 4121 4122 4123 4131 6341 66111 66113 66114 66119 66122 6614 6641 6651 6652
        6653 6711 6712 78113
    """.split(),
    'account.account_tag_financing': """
        33111 33112 33121 33122 33211 33221 3331 3391 35111 35112 35113 35121 35122 35123 35131
        35132 35133 35141 35142 35143 3741 3742 3761 3762 511 5211 5221 5231 531 541 76111 76112
        76113 76121
    """.split(),
}


class AccountChartTemplate(models.AbstractModel):
    _inherit = 'account.chart.template'

    def _post_load_data(self, template_code, company, template_data):
        """安哥拉科目表初始化或重载完成后补齐标签，分支沿用上级公司的科目。"""
        result = super()._post_load_data(template_code, company, template_data)
        company = company or self.env.company
        if template_code == 'ao' and not company.parent_id:
            self._fill_ao_cash_flow_tags(company)
        return result

    @api.model
    def _fill_ao_cash_flow_tags(self, companies):
        """按模板外部 ID 和实际编码双重校验，只追加缺失标签，保留已有分类。"""
        # 例如 3415 的模板 ID 为 ao_3414，不能直接用编码拼接外部 ID。
        template_rows = self._parse_csv('ao', 'account.account', module='l10n_ao_account')
        specs = {
            row['code']: (xmlid, row['account_type'])
            for xmlid, row in template_rows.items() if row['account_type'] != 'view'
        }
        tags = {key: self.env.ref(key) for key in AO_CASH_FLOW_CODES}
        flow_ids = {tag.id for tag in tags.values()}
        for company in companies:
            expected = {
                f'{company.id}_{specs[code][0]}': (code, specs[code][1], key)
                for key, codes in AO_CASH_FLOW_CODES.items() for code in codes
            }
            refs = self.env['ir.model.data'].search([
                ('module', '=', 'account'), ('model', '=', 'account.account'),
                ('name', 'in', list(expected)),
            ])
            by_id = {ref.res_id: expected[ref.name] for ref in refs}
            accounts = self.env['account.account'].with_company(company).search([
                ('company_id', '=', company.id), ('id', 'in', list(by_id)),
                ('deprecated', '=', False),
            ])
            pending = {key: [] for key in tags}
            skipped = {code for code, _, _ in expected.values()}
            for account in accounts:
                code, account_type, key = by_id[account.id]
                if account.code != code or account.account_type != account_type:
                    continue
                current = flow_ids.intersection(account.tag_ids.ids)
                if current and current != {tags[key].id}:
                    continue
                skipped.discard(code)
                if not current:
                    pending[key].append(account.id)
            for key, ids in pending.items():
                if ids:
                    accounts.browse(ids).write({'tag_ids': [Command.link(tags[key].id)]})
            if skipped:
                _logger.warning(
                    'AO cash flow: company %s skipped missing, incompatible or conflicting accounts: %s',
                    company.id, ', '.join(sorted(skipped)),
                )
