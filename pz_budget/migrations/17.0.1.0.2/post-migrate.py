from odoo.tools.translate import TranslationFileReader, TranslationImporter, get_po_paths


# 仅覆盖本次分析术语，保留预算金额等其他字段已有的本地翻译。
_TERMS = {
    'Analytic Account', 'Analytic Accounts', 'Chart of Analytic Accounts',
    'Analytic Distribution', 'Analytic Filter', 'Analytic Group By',
    '<span class="o_stat_text">Analytic Accounts</span>',
}


def _is_analytic_term(row):
    # 通用 Accounts 仅允许作用于方案中的分析账户，不替换总账等无关账户。
    if row['src'] == 'Accounts':
        return row.get('imd_name') == 'field_account_analytic_plan__account_ids'
    return row['src'] in _TERMS or (
        row.get('name') == 'ir.model.fields,help' and 'analytic distribution' in row['src']
    )


def migrate(cr, version):
    # 普通升级保留既有译文，按源词筛选后单独导入这次需要统一的中葡翻译。
    importer = TranslationImporter(cr)
    for lang in ('zh_CN', 'pt_AO', 'pt_PT'):
        if not importer.env['res.lang']._lang_get(lang):
            continue
        for path in get_po_paths('pz_budget', lang):
            with open(path, 'rb') as source:
                rows = TranslationFileReader(source, fileformat='po')
                importer._load(filter(_is_analytic_term, rows), lang)
    importer.save(overwrite=True)
