from psycopg2 import sql

from odoo.tools import column_exists


def migrate(cr, version):
    # 旧版本无货柜流程时跳过。保留原始到货、批次与分摊关联，防止旧字段注销时删除历史列。
    if not column_exists(cr, 'stock_location', 'pz_hold'):
        return
    # 同一主视图的其他扩展在加载时会提前校验，先停用即将由 Odoo 注销的货柜视图。
    cr.execute("""
        UPDATE ir_ui_view v SET active = false FROM ir_model_data d
        WHERE d.module = 'pz_stock' AND d.model = 'ir.ui.view' AND d.res_id = v.id
          AND d.name IN ('container_bill', 'container_picking', 'container_cost', 'container_search',
                         'pz_bin_split', 'pz_stock_physical', 'pz_pending_tree', 'pz_pending_search',
                         'pz_bin_move', 'purchase_container_allocation', 'import_charges_form',
                         'purchase_cost_summary_form', 'purchase_cost_summary_table')
    """)
    cr.execute("""
        SELECT p.id, w.lot_stock_id, p.name, p.company_id, w.company_id, t.code,
               EXISTS (SELECT 1 FROM stock_move m
                       JOIN purchase_order_line pol ON pol.id = m.purchase_line_id
                       JOIN purchase_order po ON po.id = pol.order_id
                       JOIN account_move bill ON bill.pz_batch_id = po.pz_batch_id
                       WHERE m.picking_id = p.id AND bill.state != 'cancel')
          FROM stock_picking p JOIN stock_location l ON l.id = p.location_dest_id
          JOIN stock_picking_type t ON t.id = p.picking_type_id
          LEFT JOIN stock_warehouse w ON w.id = t.warehouse_id
         WHERE l.pz_hold AND p.state NOT IN ('done','cancel') FOR UPDATE OF p
    """)
    for picking, root, name, company, warehouse_company, code, billed in cr.fetchall():
        # 仅还原未入库的普通采购收货目的地，不验证、不改数量，不自动处置有关联费用的单据。
        if billed or code != 'incoming' or not root or company != warehouse_company:
            raise RuntimeError(f'Check pending receipt {name} before retiring the container workflow.')
        cr.execute("""
            SELECT 1 FROM stock_move_line ml
            JOIN stock_location dest ON dest.id = COALESCE(ml.pz_storage_id, %s)
            JOIN stock_location root ON root.id = %s
            WHERE ml.picking_id = %s AND ml.state NOT IN ('done','cancel')
              AND (NOT dest.active OR dest.usage != 'internal' OR dest.company_id IS DISTINCT FROM %s
                   OR NOT starts_with(dest.parent_path, root.parent_path))
        """, (root, root, picking, company))
        if cr.fetchone():
            raise RuntimeError(f'Invalid destination on {name}.')
        cr.execute("""UPDATE stock_move_line SET location_dest_id = COALESCE(pz_storage_id, %s)
                      WHERE picking_id = %s AND state NOT IN ('done','cancel')""", (root, picking))
        cr.execute("""UPDATE stock_move SET location_dest_id = %s
                      WHERE picking_id = %s AND state NOT IN ('done','cancel')""", (root, picking))
        cr.execute("UPDATE stock_picking SET location_dest_id = %s WHERE id = %s", (root, picking))

    # 仅停用原专用空库位；现存库存、未完成移动或下级货位均需先核对。
    cr.execute("""
        SELECT l.id FROM stock_location l WHERE l.pz_hold AND (
            EXISTS (SELECT 1 FROM stock_quant q WHERE q.location_id = l.id
                    AND (q.quantity != 0 OR q.reserved_quantity != 0))
            OR EXISTS (SELECT 1 FROM stock_location child WHERE child.location_id = l.id)
            OR EXISTS (SELECT 1 FROM stock_move m WHERE l.id IN (m.location_id, m.location_dest_id)
                       AND m.state NOT IN ('done','cancel'))
            OR EXISTS (SELECT 1 FROM stock_move_line ml WHERE l.id IN (ml.location_id, ml.location_dest_id)
                       AND ml.state NOT IN ('done','cancel')))
    """)
    if cr.fetchone():
        raise RuntimeError('An allocation location is still in use.')
    cr.execute("UPDATE stock_location SET active = false WHERE pz_hold AND active")

    # 只重命名原有历史数据，不复制业务表。保留原外键、批次号及放行时间。
    cr.execute("ALTER TABLE pz_container_batch RENAME TO legacy_pz_container_batch")
    for table, columns in {
        'purchase_order': ['pz_batch_id'],
        'account_move': ['pz_batch_id', 'pz_expense_container'],
        'stock_picking': ['pz_arrival_at', 'pz_arrival_by', 'pz_release_id'],
        'stock_move_line': ['pz_storage_id', 'pz_received_at', 'pz_container', 'pz_bin_warehouse_id'],
        'stock_landed_cost': ['pz_confirmed'],
        'stock_location': ['pz_hold'],
    }.items():
        for column in columns:
            if column_exists(cr, table, column):
                cr.execute(sql.SQL('ALTER TABLE {} RENAME COLUMN {} TO {}').format(
                    sql.Identifier(table), sql.Identifier(column), sql.Identifier('legacy_' + column)))
