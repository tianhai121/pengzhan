"""验证本次移植的查票匹配，不依赖被排除的 MDC 提醒及重试扩展。"""
from types import SimpleNamespace
from unittest import TestCase
from odoo.addons.agt_fe_integration.models.agt_submission import AgtSubmission
from odoo.addons.agt_fe_integration.services.agt_response import meaningful_agt_errors


class QueryResultTests(TestCase):
    def test_unique_invoice_match(self):
        # 混合结果只返回当前发票，不能把其他票的成功回执当作本票。
        task = SimpleNamespace(move_id=SimpleNamespace(name='FT PZ/1'))
        original = {'documentNo': 'FT PZ/1'}
        result = AgtSubmission._document_query_result(task, {
            'documents': [{'documentNo': 'FT OTHER/1'}, original], 'validationStatus': 'V',
        })
        self.assertEqual(result, (original, 'FT PZ/1', 'V'))

    def test_duplicate_matches_are_not_trusted(self):
        # 同号多条回执无法确认唯一来源时，保持未确认状态。
        task = SimpleNamespace(move_id=SimpleNamespace(name='FR PZ/1'))
        document, number, status = AgtSubmission._document_query_result(task, {
            'documents': [{'documentNo': 'FR PZ/1'}, {'documentNo': 'FR PZ/1'}],
        })
        self.assertIsNone(document)
        self.assertFalse(number)

    def test_empty_placeholders_are_not_errors(self):
        # AGT 的空占位不能覆盖真实成功；有效拒绝原因必须保留。
        error = {'idError': 'E11', 'descriptionError': 'Invalid customer'}
        self.assertEqual(meaningful_agt_errors([{}, '', None, {'idError': ''}, error]), [error])
