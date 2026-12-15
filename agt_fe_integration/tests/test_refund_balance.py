"""纯报文验证，不建数据库、不调用 AGT。"""
import importlib.util
from copy import deepcopy
from pathlib import Path
from unittest import TestCase, main

spec = importlib.util.spec_from_file_location('refund_balance', Path(__file__).parents[1] / 'services/refund_balance.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class TestRefundBalance(TestCase):
    def setUp(self):
        """建立已分摊折扣后的原票，以及两次可完整冲回的退款。"""
        row = {'lineNumber': 1, 'productCode': 'P1', 'unitOfMeasure': 'UN',
               'quantity': 2, 'creditAmount': 100,
               'taxes': [{'taxType': 'IVA', 'taxCode': 'NOR', 'taxPercentage': 14, 'taxContribution': 14}]}
        self.original = {'documentNo': 'FR TEST/1', 'lines': [row]}
        refund = deepcopy(row)
        refund.update(quantity=1, debitAmount=50, creditAmount=0,
                      referenceInfo={'reference': 'FR TEST/1', 'referenceItemLineNo': 1})
        refund['taxes'][0]['taxContribution'] = 7
        self.refund = {'lines': [refund]}

    def test_multiple_returns(self):
        """前次已接受或冻结退款占用额度，允许第二次，禁止第三次。"""
        module.check_refund_balance(self.original, self.refund, [self.refund])
        with self.assertRaises(module.UserError):
            module.check_refund_balance(self.original, self.refund, [self.refund, self.refund])

    def test_each_balance_limit(self):
        """数量、金额和税额分别限制，不能使用 100 Kz 容差超退。"""
        for field, value in [('quantity', 3), ('debitAmount', 100.01), ('tax', 14.01)]:
            refund = deepcopy(self.refund)
            if field == 'tax':
                refund['lines'][0]['taxes'][0]['taxContribution'] = value
            else:
                refund['lines'][0][field] = value
            with self.assertRaises(module.UserError):
                module.check_refund_balance(self.original, refund, [])

    def test_cumulative_discount_limit(self):
        # 两次分笔各自满足舍入上限，合计不能超过原票折后金额。
        self.original['lines'][0].update(creditAmount=99.99, settlementAmount=10)
        module.check_refund_balance(self.original, self.refund, [])
        with self.assertRaises(module.UserError):
            module.check_refund_balance(self.original, self.refund, [self.refund])

    def test_reference_tax_and_product(self):
        """错票、错商品、错税组及折扣行引用必须拒绝。"""
        for kind in ('reference', 'product', 'tax', 'line'):
            refund = deepcopy(self.refund)
            row = refund['lines'][0]
            if kind == 'reference': row['referenceInfo']['reference'] = 'OTHER'
            if kind == 'product': row['productCode'] = 'OTHER'
            if kind == 'tax': row['taxes'][0]['taxPercentage'] = 0
            if kind == 'line': row['referenceInfo']['referenceItemLineNo'] = 0
            with self.assertRaises(module.UserError):
                module.check_refund_balance(self.original, refund, [])


if __name__ == '__main__':
    main()
