import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# 按仓库字段定位，包含单步收发货模式下已停用的标准区域。
_AREAS = {
    'lot_stock_id': ('Stock', '库存', 'Stock'),
    'wh_input_stock_loc_id': ('Input', '进货', 'Entrada'),
    'wh_qc_stock_loc_id': ('Quality Control', '质量管理', 'Controlo de qualidade'),
    'wh_output_stock_loc_id': ('Output', '出货', 'Saída'),
    'wh_pack_stock_loc_id': ('Packing Zone', '包装区域', 'Zona de embalagem'),
}
_ISSUES = {
    'MD': ('Shop Material Issues', '门店领用', 'Requisições de material da loja'),
    'GC': ('Factory Material Issues', '工厂领用', 'Requisições de material da fábrica'),
}


def _virtual_location(wh, key):
    # 盘盈从虚拟库位入库，盘亏及领用出库至虚拟库位，防止按同名匹配到其他业务。
    op = wh.env['stock.picking.type'].search([
        ('warehouse_id', '=', wh.id), ('sequence_code', '=', key),
    ])
    if len(op) != 1 or not op.active or op.code != 'internal' or op.company_id != wh.company_id:
        raise ValueError(f'Invalid operation for {wh.code}/{key}')
    src, dst = op.default_location_src_id, op.default_location_dest_id
    virtual, stock = (src, dst) if key == 'PY' else (dst, src)
    if (stock != wh.lot_stock_id or virtual.usage != 'inventory' or virtual.scrap_location
            or virtual.company_id != wh.company_id or not virtual.active):
        raise ValueError(f'Invalid virtual location for {wh.code}/{key}')
    return virtual


def _locations(env):
    # 根库位以编码为准，门店原英文名 WH 同步为 MD，不改仓库档案和条码。
    warehouses = env['stock.warehouse'].search([('code', 'in', list(_ISSUES))])
    if (sorted(warehouses.mapped('code')) != sorted(_ISSUES)
            or len(warehouses.company_id) != 1 or not all(warehouses.mapped('active'))):
        raise ValueError('Expected one active MD and GC warehouse in the same company')
    transit = warehouses.company_id.internal_transit_location_id
    if not transit.active or transit.usage != 'transit' or transit.company_id != warehouses.company_id:
        raise ValueError('Invalid company transit location')
    yield transit, ('Inter-warehouse Transit', '仓库间中转', 'Trânsito entre armazéns')

    for wh in warehouses:
        root = wh.view_location_id
        if root.usage != 'view' or root.company_id != wh.company_id:
            raise ValueError(f'Invalid root location for {wh.code}')
        yield root, (wh.code, wh.code, wh.code)
        for field, names in _AREAS.items():
            area = wh[field]
            if area.location_id != root or area.usage != 'internal' or area.company_id != wh.company_id:
                raise ValueError(f'Invalid {field} for {wh.code}')
            yield area, names
        yield _virtual_location(wh, 'LY'), _ISSUES[wh.code]

    # 两仓共享的盘盈、盘亏库位各更新一次，不改全局虚拟位置父节点。
    for key, names in [('PY', ('Inventory Gains', '盘盈', 'Ganhos de inventário')),
                       ('PK', ('Inventory Losses', '盘亏', 'Perdas de inventário'))]:
        first, second = (_virtual_location(wh, key) for wh in warehouses)
        if first != second:
            raise ValueError(f'Expected a shared {key} location for MD and GC')
        yield first, names


def migrate(cr, version):
    # 先核对全部关联，再一次写入各语言，确保同名编码也显式保存译文。
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False, 'lang': 'en_US'})
    plan = list(_locations(env))
    if len({loc.id for loc, names in plan}) != len(plan):
        raise ValueError('Different location roles refer to the same location')
    for loc, (en, zh, pt) in plan:
        translations = {'en_US': en, 'zh_CN': zh, 'pt_AO': pt, 'pt_PT': pt}
        if not loc.update_field_translations('name', translations):
            raise ValueError('Translated stock location names require pengzhan_base')
    _logger.info('pz_stock: localized %s stock locations', len(plan))
