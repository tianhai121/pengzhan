"""无需数据库的明细折扣回归；真实签名与外部请求由独立 HML 验收覆盖。"""
import importlib.util
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase, main
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("discount_payload", Path(__file__).parents[1] / "services/payload_builder.py")
pb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pb)


class Records(list):
    def filtered(self, predicate):
        """模拟本测试所需的 recordset 筛选。"""
        return Records(item for item in self if predicate(item))

    def sorted(self, key):
        """保留 recordset 链式排序接口。"""
        return Records(sorted(self, key=key))

    @property
    def ids(self):
        """返回确定性的税项标识。"""
        return [item.id for item in self]


class Taxes(Records):
    def compute_all(self, price, quantity, **kwargs):
        """模拟不含税商品的原有行折扣后金额。"""
        return {"total_excluded": round(price * quantity, 2)}


def line(number, price, discount=0, tax_id=1):
    """构造独立销售行，不写入任何业务数据。"""
    product = NS(id=number, default_code=str(number), name="Item", detailed_type="product")
    return NS(id=number, sequence=number, display_type="product", product_id=product,
              price_unit=price, quantity=1, discount=discount, price_subtotal=round(price*(1-discount/100),2),
              tax_ids=Taxes([NS(id=tax_id, amount_type="percent", amount=14, saft_tax_type="IVA", saft_tax_code="NOR")]),
              product_uom_id=NS(name="UN"), name="Item")


def invoice(lines, original_net=None, original_tax=None, original_gross=None):
    """构造金额可独立扰动的凭证以验证凭证核对边界。"""
    net = sum(item.price_subtotal for item in lines)
    currency = NS(name="AOA", rounding=0.01)
    move = NS(invoice_line_ids=Records(lines), ensure_one=lambda: None, state="posted", move_type="out_invoice",
              currency_id=currency, company_currency_id=currency, amount_untaxed=net if original_net is None else original_net,
              amount_tax=round(net*.14,2) if original_tax is None else original_tax,
              amount_total=round(net*1.14,2) if original_gross is None else original_gross,
              partner_id=NS(vat="999999999",country_id=NS(code="AO"),name="Test"),
              name="FT TEST/1", invoice_date=date(2026,11,28), date=date(2026,11,28), create_date=False,
              rejected_document_no=False)
    move.sudo=lambda: move
    return move


class TestDiscountPayload(TestCase):
    def test_only_document_side_amount_is_sent(self):
        """销售和退款仅传对应借贷字段，覆盖零价、全额折扣及普通金额。"""
        for refund in (False, True):
            for price, discount in ((0, 0), (100, 100), (100, 0)):
                with self.subTest(refund=refund, price=price, discount=discount):
                    move = invoice([line(1, price, discount)])
                    if refund:
                        move.move_type = 'out_refund'
                        move.name = 'NC TEST/1'
                        move.reversed_entry_id = False
                        move.agt_original_document_no = 'FT TEST/1'
                        move.reason_cancel = 'Return'
                        move._context = {'agt_refund_reference_map': {1: 1}}
                        move.invoice_line_ids[0].agt_reference_item_line_no = 1
                    document, mapping = self.build(move)
                    sent = document['lines'][0]
                    amount_key, absent_key = ('debitAmount', 'creditAmount') if refund else ('creditAmount', 'debitAmount')
                    self.assertEqual(sent[amount_key], price * (1 - discount / 100))
                    self.assertNotIn(absent_key, sent)
                    self.assertEqual(document['documentTotals']['netTotal'], sent[amount_key])
                    self.assertEqual(mapping, {'1': 1})

    def test_signed_totals_include_currency_for_invoice_and_refund(self):
        """用真实 RSA 验签覆盖本币和外币销售/退款，确保签名后总额不再改变。"""
        import base64
        import json
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, rsa

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        config = NS(company_id=NS(vat="5000000001"), default_eac_code=False,
                    _document_private_key=lambda: key)
        for kind in ("out_invoice", "out_refund"):
            for currency in ("AOA", "USD"):
                with self.subTest(kind=kind, currency=currency):
                    move = invoice([line(1, 100)])
                    move.move_type = kind
                    if currency == "USD":
                        move.currency_id = NS(name="USD", rounding=.01)
                        move.amount_total_signed = -114000 if kind == "out_refund" else 114000
                    if kind == "out_refund":
                        move.name = "NC TEST/1"
                        move.reversed_entry_id = False
                        move.agt_original_document_no = "FT TEST/1"
                        move.reason_cancel = "Return"
                        move._context = {"agt_refund_reference_map": {1: 1}}
                        move.invoice_line_ids[0].agt_reference_item_line_no = 1
                    document = pb.build_document(move, config)
                    header, body, signature = document["jwsDocumentSignature"].split(".")
                    signed = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
                    key.public_key().verify(
                        base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)),
                        (header + "." + body).encode(), padding.PKCS1v15(), hashes.SHA256())
                    self.assertEqual(signed["documentTotals"], document["documentTotals"])
                    if currency == "USD":
                        self.assertEqual(signed["documentTotals"]["currency"], {
                            "currencyCode": "USD", "currencyAmount": 114.0, "exchangeRate": 1000.0})
                    else:
                        self.assertNotIn("currency", signed["documentTotals"])

    def test_refund_discount_reversal(self):
        """退款只冲回原行折扣，借方与折扣额分别核对。"""
        move = invoice([line(1, 1000, 10)])
        move.move_type = 'out_refund'
        move.name = 'NC TEST/1'
        move.reversed_entry_id = False
        move.agt_original_document_no = 'FT TEST/1'
        move.reason_cancel = 'Return'
        move._context = {'agt_refund_reference_map': {1: 1}}
        move.invoice_line_ids[0].agt_reference_item_line_no = 1
        result, mapping = self.build(move)
        self.assertEqual(result['documentTotals'], {'netTotal': 900, 'taxPayable': 126, 'grossTotal': 1026})
        self.assertEqual(result['lines'][0]['debitAmount'], 900)
        self.assertEqual(result['lines'][0]['settlementAmount'], 100)
        self.assertEqual(mapping, {'1': 1})

    def build(self, move):
        """跳过签名但使用真实报文构造和金额校验逻辑。"""
        config=NS(company_id=NS(vat="5000468770"), default_eac_code=False, _document_private_key=lambda: None)
        mapping={}
        with patch.object(pb, "jws_rs256", return_value="test"):
            result=pb.build_document(move, config, mapping)
        return result,mapping

    def test_refund_100_kz_boundary(self):
        """退款金额必须与凭证一致，原销售折扣的 100 Kz 容差不再适用。"""
        for key, base in [('original_net', 900), ('original_tax', 126), ('original_gross', 1026)]:
            for difference in (0.01, 100, 100.01):
                move = invoice([line(1, 1000, 10)],
                               **{key: base + difference})
                move.move_type = 'out_refund'
                move.name = 'NC TEST/1'
                move.reversed_entry_id = False
                move.agt_original_document_no = 'FT TEST/1'
                move.reason_cancel = 'Return'
                move._context = {'agt_refund_reference_map': {1: 1}}
                move.invoice_line_ids[0].agt_reference_item_line_no = 1
                with self.assertRaises(pb.UserError):
                    self.build(move)

    def test_partial_refund_preserves_discount(self):
        # 退一件时只冲回实际成交金额，原票未税单价 450，打九折。
        move = invoice([line(1, 450, 10)])
        move.move_type = 'out_refund'
        move.reversed_entry_id = False
        move.agt_original_document_no = 'FT TEST/1'
        move.reason_cancel = 'Return'
        move._context = {'agt_refund_reference_map': {1: 1}}
        move.invoice_line_ids[0].agt_reference_item_line_no = 1
        original = self.build(invoice([line(1, 4500, 10)]))[0]
        original['lines'][0]['quantity'] = 10
        config = NS(company_id=NS(vat='5000468770'), default_eac_code=False, _document_private_key=lambda: None)
        with patch.object(pb, 'jws_rs256', return_value='test'):
            result = pb.build_document(move, config, refund_original=original)
        self.assertEqual(result['documentTotals'], {'netTotal': 405, 'taxPayable': 56.7, 'grossTotal': 461.7})

    def test_negative_lines_rejected(self):
        """原先允许的负价行也必须在签名前阻止，不得静默跳过或分摊。"""
        for kind in ('out_invoice', 'out_refund'):
            for currency in ('AOA', 'USD'):
                for amount, quantity, tax in [(-10, 1, 1), (-101, 1, 2), (-10, -1, 1), (10, -1, 1)]:
                    with self.subTest(kind=kind, currency=currency, amount=amount, quantity=quantity):
                        row = line(1, amount, tax_id=tax)
                        row.quantity = quantity
                        move = invoice([row, line(2, 100, 10)])
                        move.move_type = kind
                        move.currency_id.name = currency
                        with self.assertRaisesRegex(pb.UserError, 'non-negative prices'):
                            self.build(move)

    def test_product_type_and_line_discount(self):
        """货物、消耗品与服务各自生成编码，折扣只减一次。"""
        for kind, code in [('product', 'TB'), ('consu', 'TB'), ('service', 'SG')]:
            row = line(1, 200, 5)
            row.product_id.detailed_type = kind
            document, mapping = self.build(invoice([row, line(2, 50)]))
            self.assertEqual(mapping, {'1': 1, '2': 2})
            self.assertEqual(document['lines'][0]['operationType'], code)
            self.assertEqual(document['lines'][0]['settlementAmount'], 10)
            self.assertEqual(document['lines'][0]['creditAmount'], 190)
            self.assertEqual(document['documentTotals']['grossTotal'], 273.6)
        for rate in (-1, 101):
            with self.assertRaises(pb.UserError):
                self.build(invoice([line(1, 100, rate)]))

    def test_pos_refund_line_reference(self):
        """部分退货沿原 POS 行定位原票第二行，错票和歧义都不得自动选择。"""
        original_row = NS(id=8, sequence=1, display_type="product", product_id=3,
                          price_unit=90, discount=0, quantity=4)
        original = NS(invoice_line_ids=Records([
            original_row, NS(id=5, sequence=1, display_type="product", product_id=2),
        ]))
        source = NS(order_id=NS(account_move=original), product_id=3,
                    price_unit=90, discount=0, qty=4)
        refund = NS(product_id=3, price_unit=80, discount=0, qty=-1,
                    refunded_orderline_id=source)
        move = NS(reversed_entry_id=original)
        move.pos_order_ids = [NS(account_move=move, lines=Records([refund]))]
        row = NS(product_id=3, price_unit=80, discount=0, quantity=1)
        self.assertEqual(pb._pos_original_line_number(move, row), 2)
        source.order_id.account_move = False
        self.assertEqual(pb._pos_original_line_number(move, row), 0)
        source.order_id.account_move = original
        original.invoice_line_ids.append(NS(**dict(vars(original_row), id=9)))
        self.assertEqual(pb._pos_original_line_number(move, row), 0)

    def test_non_discount_unchanged(self):
        """普通行折扣继续使用原报文计算。"""
        result,_=self.build(invoice([line(1,100,10)]))
        self.assertEqual(result["lines"][0]["creditAmount"],90)
        self.assertEqual(result["lines"][0]["settlementAmount"],10)


if __name__ == "__main__":
    main()
