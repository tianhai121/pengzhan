from odoo import SUPERUSER_ID, api
from odoo.tools.translate import TranslationImporter


def migrate(cr, version):
    # 仅还原旧版覆盖的原生中文词条，其余模块及语言保持不变。
    env = api.Environment(cr, SUPERUSER_ID, {})
    if env.ref('pz_stock.purchase_container_allocation', raise_if_not_found=False) and env['res.lang']._lang_get('zh_CN'):
        importer = TranslationImporter(cr, verbose=False)
        importer.load_file('pz_stock/migrations/17.0.1.15.0/native_zh_CN.po', 'zh_CN')
        importer.save(overwrite=True, force_overwrite=True)
