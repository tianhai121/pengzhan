from types import SimpleNamespace
from unittest import TestCase

from odoo import Command

from ..models.valuation import _PickingEntries


class TestPickingEntries(TestCase):
    def test_move_boundaries(self):
        # 同单同条件只追加原分录，跨调拨、公司、日记账、日期和红冲条件必须拆分。
        batch = _PickingEntries(range(1, 10))

        def prepare(index, picking=1, company=1, **changes):
            # 模拟标准库存模块生成的凭证字典与关系命令。
            move = SimpleNamespace(id=index, picking_id=SimpleNamespace(id=picking, name='WH/IN'),
                                   company_id=SimpleNamespace(id=company))
            vals = dict(journal_id=1, date='2026-12-16', partner_id=1, move_type='entry',
                        stock_move_id=index, stock_valuation_layer_ids=[Command.set([index])],
                        line_ids=[Command.create({'product_id': index, 'balance': amount})
                                  for amount in (10, -10)])
            vals.update(changes)
            return batch.collect(move, [vals])

        first, = prepare(1)
        self.assertEqual(prepare(2), [])
        self.assertEqual(first['stock_valuation_layer_ids'], [Command.set([1, 2])])
        self.assertEqual([c[2]['pz_stock_move_id'] for c in first['line_ids']], [1, 1, 2, 2])
        for index, change in enumerate([dict(picking=2), dict(company=2), dict(journal_id=2),
                                        dict(date='2026-12-17'), dict(is_storno=True),
                                        dict(partner_id=2), dict(currency_id=2)], 3):
            self.assertEqual(len(prepare(index, **change)), 1)
