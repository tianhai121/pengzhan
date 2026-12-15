"""无需数据库的上传分摊回归；真实签名与外部请求由独立 HML 验收覆盖。"""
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


def line(number, price, discount=0, classified=False, tax_id=1):
    """构造独立销售行，不写入任何业务数据。"""
    product = NS(id=number, default_code=str(number), name="Item", detailed_type="product",
                 agt_operation_type=False, agt_discount_allocation=classified, agt_discount_product_ids=[])
    product.sudo = lambda: product
    return NS(id=number, sequence=number, display_type="product", product_id=product,
              price_unit=price, quantity=1, discount=discount, price_subtotal=round(price*(1-discount/100),2),
              tax_ids=Taxes([NS(id=tax_id, amount_type="percent", amount=14, saft_tax_type="IVA", saft_tax_code="NOR")]),
              product_uom_id=NS(name="UN"), name="Item")


def invoice(lines, original_net=None, original_tax=None, original_gross=None):
    """构造金额可独立扰动的凭证以验证 100 Kz 边界。"""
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
        """退款沿用凭证折扣冲回金额，原商品行折扣不重复扣减，独立折扣不上传。"""
        move = invoice([line(1, 1000, 10), line(2, -300, classified=True)])
        move.move_type = 'out_refund'
        move.name = 'NC TEST/1'
        move.reversed_entry_id = False
        move.agt_original_document_no = 'FT TEST/1'
        move.reason_cancel = 'Return'
        move._context = {'agt_refund_reference_map': {1: 1}}
        move.invoice_line_ids[0].agt_reference_item_line_no = 1
        result, mapping = self.build(move)
        self.assertEqual(result['documentTotals'], {'netTotal': 600, 'taxPayable': 84, 'grossTotal': 684})
        self.assertEqual(result['lines'][0]['debitAmount'], 600)
        self.assertEqual(result['lines'][0]['settlementAmount'], 400)
        self.assertEqual(mapping, {'1': 1, '2': 0})
        self.assertEqual(move.invoice_line_ids[0].price_unit, 1000)
        self.assertEqual(move.invoice_line_ids[1].price_unit, -300)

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
                move = invoice([line(1, 1000), line(2, -100, classified=True)],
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

    def test_line_discount_not_reallocated(self):
        """原有 10% 行折扣只计算一次，额外 19 按 90:100 分摊。"""
        rows=[line(1,100,10),line(2,100),line(3,-19,classified=True)]
        result,mapping=self.build(invoice(rows))
        self.assertEqual([x["creditAmount"] for x in result["lines"]],[81,90])
        self.assertEqual([x["settlementAmount"] for x in result["lines"]],[19,10])
        self.assertEqual(mapping,{"1":1,"2":2,"3":0})
        self.assertEqual(rows[0].price_subtotal,90)
        self.assertEqual(rows[2].price_unit,-19)

    def test_restricted_products(self):
        """指定促销商品时不影响其他商品。"""
        a,b,d=line(1,100),line(2,100),line(3,-20,classified=True)
        d.product_id.agt_discount_product_ids=[b.product_id]
        result,_=self.build(invoice([a,b,d]))
        self.assertEqual([x["creditAmount"] for x in result["lines"]],[100,80])

    def test_unflagged_sales_discount_is_allocated(self):
        """正向销售负价商品不依赖标记或商品类型，分摊后金额守恒且原行不变。"""
        for kind in ('product', 'consu', 'service'):
            for flagged in (False, True):
                with self.subTest(kind=kind, flagged=flagged):
                    rows = [line(1, 100), line(2, 200), line(3, -60, classified=flagged)]
                    rows[2].product_id.detailed_type = kind
                    result, mapping = self.build(invoice(rows))
                    self.assertEqual([x['creditAmount'] for x in result['lines']], [80, 160])
                    self.assertEqual(result['documentTotals'],
                                     {'netTotal': 240, 'taxPayable': 33.6, 'grossTotal': 273.6})
                    self.assertEqual(mapping, {'1': 1, '2': 2, '3': 0})
                    self.assertEqual([x.price_subtotal for x in rows], [100, 200, -60])

    def test_unflagged_refund_remains_blocked(self):
        """本次只调整正向销售，未标记的退款负价行仍遵循原限制。"""
        move = invoice([line(1, 100), line(2, -10)])
        move.move_type = 'out_refund'
        with self.assertRaises(pb.UserError):
            self.build(move)

    def test_unflagged_discount_keeps_amount_and_quantity_guards(self):
        """自动识别不能放行超额、零数量、负数量或非负小计的折扣行。"""
        for quantity, subtotal in ((1, -101), (0, -10), (-1, -10), (1, 0)):
            with self.subTest(quantity=quantity, subtotal=subtotal):
                discount = line(2, subtotal if subtotal < 0 else -10)
                discount.quantity, discount.price_subtotal = quantity, subtotal
                with self.assertRaises(pb.UserError):
                    self.build(invoice([line(1, 100), discount]))

    def test_wrong_tax_blocked(self):
        """是否勾选均不能跨税组分摊。"""
        for discount in [line(2,-10,tax_id=2),line(2,-10,classified=True,tax_id=2)]:
            with self.assertRaises(pb.UserError):self.build(invoice([line(1,100),discount]))

    def test_excessive_discount_blocked(self):
        """超过适用商品金额时不能生成负上传行。"""
        with self.assertRaises(pb.UserError):self.build(invoice([line(1,10),line(2,-11,classified=True)]))

    def test_each_100_kz_boundary(self):
        """未税、税额、含税逐项独立检查；100 允许，100.01 拒绝。"""
        for key,base in [("original_net",900),("original_tax",126),("original_gross",1026)]:
            for sign in [-1,1]:
                rows=[line(1,1000),line(2,-100,classified=True)]
                self.build(invoice(rows,**{key:base+sign*100}))
                with self.assertRaises(pb.UserError):self.build(invoice(rows,**{key:base+sign*100.01}))

    def test_zero_and_multiple_discount_remainder(self):
        """多折扣和分位尾差均守恒；全额优惠可产生零金额商品。"""
        result,_=self.build(invoice([line(1,1),line(2,2),line(3,-1,classified=True),line(4,-2,classified=True)]))
        self.assertEqual(result["documentTotals"]["grossTotal"],0)

    def test_multiple_tax_groups_and_small_last_line(self):
        """税组独立分摊；小金额末行不能承受全部分位尾差。"""
        rows=[line(1,1),line(2,1),line(3,.01),line(4,10,tax_id=2),line(5,-1,classified=True)]
        result,_=self.build(invoice(rows))
        values=[item["creditAmount"] for item in result["lines"]]
        self.assertEqual(values[-1],10)
        self.assertTrue(all(value >= 0 for value in values))
        self.assertAlmostEqual(sum(values),11.01)

    def test_foreign_currency_and_negative_quantity_blocked(self):
        """100 Kz 不能误用于外币；负数量不视作销售折扣。"""
        move=invoice([line(1,100),line(2,-10,classified=True)])
        move.currency_id.name="USD"
        with self.assertRaises(pb.UserError):self.build(move)
        move=invoice([line(1,100),line(2,-10,classified=True)])
        move.invoice_line_ids[1].quantity=-1
        with self.assertRaises(pb.UserError):self.build(move)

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
