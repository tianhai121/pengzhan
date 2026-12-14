"""税号转换只作用于上传值，不需要数据库或网络。"""
import importlib.util
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main

spec = importlib.util.spec_from_file_location('customer_payload', Path(__file__).parents[1] / 'services/payload_builder.py')
pb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pb)


class TestCustomerTaxPayload(TestCase):
    def test_slash_in_both_sources_and_document_types(self):
        """销售及退款、客户资料及快照的斜杠统一转换，原始资料保持不变。"""
        for kind in ('out_invoice', 'out_refund'):
            for country in ('AO', 'PT'):
                for snapshot in (False, True):
                    partner = SimpleNamespace(vat=' / ', name='Test', country_id=SimpleNamespace(code=country))
                    move = SimpleNamespace(move_type=kind, partner_id=partner)
                    move.sudo = lambda: move
                    if snapshot:
                        move.mdc_invoice_customer_snapshot = {'country': country, 'vat': ' / ', 'name': 'Snapshot'}
                        before = deepcopy(move.mdc_invoice_customer_snapshot)
                    result = pb._customer_values(move)
                    self.assertEqual(result[1], '999999999')
                    self.assertEqual(result[0], country)
                    self.assertEqual(partner.vat, ' / ')
                    if snapshot:
                        self.assertEqual(move.mdc_invoice_customer_snapshot, before)

    def test_customer_format_has_no_foreign_exemption(self):
        """上传同样使用客户格式；国家不再放行外国税号，空值维持匿名。"""
        partner = SimpleNamespace(vat='5000468770', name='Test', country_id=SimpleNamespace(code='PT'))
        move = SimpleNamespace(partner_id=partner)
        move.sudo = lambda: move
        self.assertEqual(pb._customer_values(move)[1], '5000468770')
        partner.vat = 'PT-12345'
        with self.assertRaises(pb.UserError):
            pb._customer_values(move)
        partner.vat = ''
        self.assertEqual(pb._customer_values(move)[1], '999999999')
        partner.country_id.code = 'AO'
        self.assertEqual(pb._customer_values(move)[1], '999999999')


if __name__ == '__main__':
    main()
