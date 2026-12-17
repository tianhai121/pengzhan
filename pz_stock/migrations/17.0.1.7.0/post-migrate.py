import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# 普通作业由原有业务配置提供，升级只改名称。两种葡语共用本批译名。
_COMMON = {
    'IN': ('Receipts', '接收', 'Recebimentos'),
    'OUT': ('Deliveries', '交货', 'Entregas'),
    'INT': ('Internal Transfers', '内部调拨', 'Transferências internas'),
    'POS': ('POS Orders', 'POS订单', 'Pedidos do POS'),
    'PY': ('Inventory Gains', '盘盈', 'Ganhos de inventário'),
    'PK': ('Inventory Losses', '盘亏', 'Perdas de inventário'),
    'LY': ('Material Issues', '领用', 'Requisições de material'),
    'DBIN': ('Transfer Receipt', '调拨接收', 'Receção de transferência'),
}


def _names(code):
    # 以仓库和作业编码为键，发出单按方向命名，接收单按所属仓库命名。
    en, zh, pt = ('Shop', '门店', 'loja') if code == 'MD' else ('Factory', '工厂', 'fábrica')
    names = {key: (f'{en} {a}', zh + b, f'{c} da {pt}') for key, (a, b, c) in _COMMON.items()}
    if code == 'MD':
        names['TOGC'] = ('Shop to Factory', '门店调工厂', 'Loja para fábrica')
    else:
        names['TOMD'] = ('Factory to Shop', '工厂调门店', 'Fábrica para loja')
    return names


def _warehouse(env, code):
    # 跨公司同码或停用的仓库不能作为默认目标。
    wh = env['stock.warehouse'].search([('code', '=', code)])
    if len(wh) != 1 or not wh.active:
        raise ValueError(f'Expected one active warehouse for {code}')
    stock = wh.lot_stock_id
    if not stock.active or stock.usage != 'internal' or stock.company_id != wh.company_id:
        raise ValueError(f'Invalid stock location for {code}')
    return wh


def _check_route(wh, key, op, src, dst):
    # 已有路线或编号有冲突时停止升级，不重设序列，也不修改正在使用的路线。
    prefix = f'{wh.code}/{key}/'
    seq = wh.env['ir.sequence'].search([
        ('company_id', 'in', [False, wh.company_id.id]), ('prefix', '=', prefix),
    ])
    if not op:
        if seq:
            raise ValueError(f'Sequence prefix already in use: {prefix}')
        return
    if (op.code != 'internal' or op.default_location_src_id != src
            or op.default_location_dest_id != dst):
        raise ValueError(f'Unexpected transfer route for {prefix}')
    if len(seq) != 1 or seq != op.sequence_id or not seq.active:
        raise ValueError(f'Unexpected sequence for {prefix}')


def _plan(wh, other, transit):
    # 包含停用记录检查重复，避免另建同码作业。发出单草稿的目的地仍为最终仓。
    names = _names(wh.code)
    operations = wh.env['stock.picking.type'].search([
        ('warehouse_id', '=', wh.id), ('sequence_code', 'in', list(names)),
    ])
    for key, labels in names.items():
        op = operations.filtered(lambda t: t.sequence_code == key)
        if len(op) > 1 or (op and (not op.active or op.company_id != wh.company_id)):
            raise ValueError(f'Ambiguous or inactive operation: {wh.code}/{key}')
        if key not in ('TOGC', 'TOMD', 'DBIN'):
            if not op:
                raise ValueError(f'Missing operation: {wh.code}/{key}')
            if key in ('IN', 'OUT', 'INT') and op != wh[key.lower() + '_type_id']:
                raise ValueError(f'Unexpected warehouse operation: {wh.code}/{key}')
            yield op, labels, None
            continue

        receipt = key == 'DBIN'
        src, dst = (transit, wh.lot_stock_id) if receipt else (wh.lot_stock_id, other.lot_stock_id)
        _check_route(wh, key, op, src, dst)
        yield op, labels, {
            'warehouse_id': wh.id, 'company_id': wh.company_id.id, 'name': labels[0],
            'code': 'internal', 'sequence_code': key,
            'default_location_src_id': src.id, 'default_location_dest_id': dst.id,
            'sequence': wh.int_type_id.sequence + (2 if receipt else 1),
            'reservation_method': 'manual' if receipt else 'at_confirm',
            'create_backorder': 'never',
        }


def migrate(cr, version):
    # 先完整验证两仓，再在模块升级事务中补建缺失的跨仓作业并按语言更新名称。
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False, 'lang': 'en_US'})
    md, gc = _warehouse(env, 'MD'), _warehouse(env, 'GC')
    transit = md.company_id.internal_transit_location_id
    if (md.company_id != gc.company_id or not transit.active or transit.usage != 'transit'
            or transit.company_id != md.company_id):
        raise ValueError('MD and GC require a shared company and an active company transit location')
    plan = [*_plan(md, gc, transit), *_plan(gc, md, transit)]
    created = 0
    for op, (en, zh, pt), values in plan:
        if not op:
            # 由 Odoo 创建独立编号序列，保留已有单据和库管配置。
            op = env['stock.picking.type'].with_company(md.company_id).create(values)
            created += 1
        for lang, name in [('en_US', en), ('zh_CN', zh), ('pt_AO', pt), ('pt_PT', pt)]:
            translated = op.with_context(lang=lang)
            if translated.name != name:
                translated.write({'name': name})
    _logger.info('pz_stock: checked %s warehouse operations, created %s', len(plan), created)
