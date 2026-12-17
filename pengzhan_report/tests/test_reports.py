from datetime import date, datetime
from unittest import TestCase
from unittest.mock import MagicMock, patch
from types import SimpleNamespace

from odoo.addons.pengzhan_report.reports import _date, _items, _money, _qr, _words


class TestPrintedValues(TestCase):
    def test_quotation_and_invoice_prices(self):
        """同笔含税销售在报价单展示含税金额，在发票展示未税金额，税基不变。"""
        taxes = MagicMock()
        taxes.__iter__.return_value = [SimpleNamespace(price_include=True)]
        taxes.with_context.return_value.compute_all.return_value = {
            "total_excluded": 600, "total_included": 684,
        }
        taxes.compute_all.return_value = {"taxes": []}
        doc = MagicMock(move_type="out_invoice")
        doc.currency_id = SimpleNamespace(decimal_places=2, round=lambda n: round(n, 2))
        line = MagicMock(display_type=False, price_unit=684, discount=6, product_uom_qty=2,
                         quantity=2, tax_id=taxes, tax_ids=taxes, price_total=1285.92, price_subtotal=1128)
        doc._get_order_lines_to_report.return_value = doc.invoice_line_ids = [line]
        for sale, unit, subtotal in [(True, "684,00", "1.285,92"), (False, "600,00", "1.128,00")]:
            rows, _, gross = _items(doc, sale)
            self.assertEqual((rows[0]["unit"], rows[0]["subtotal"], gross), (unit, subtotal, 1200))

        # 未税录价且全额折扣时仍须打印含税原价。
        taxes.__iter__.return_value = [SimpleNamespace(price_include=False)]
        line.price_unit, line.discount, line.price_total, line.price_subtotal = 600, 100, 0, 0
        rows, _, gross = _items(doc, True)
        self.assertEqual((rows[0]["unit"], rows[0]["subtotal"], gross), ("684,00", "0,00", 1200))

    def test_dates(self):
        """跨午夜保留罗安达时间，历史日期不补午夜时分秒。"""
        self.assertEqual(_date(datetime(2026, 12, 31, 23, 2, 3), True), "01/01/2027 00:02:03")
        self.assertEqual(_date(date(2026, 12, 31)), "31/12/2026")

    def test_aoa(self):
        """核验多组千位、负折扣、不同货币精度及金额大写。"""
        currency = SimpleNamespace(name="AOA", round=lambda n: round(n, 2))
        self.assertEqual(_money(-6000), "-6.000,00")
        self.assertEqual(_money(66000000), "66.000.000,00")
        self.assertEqual(_money(57894736.84), "57.894.736,84")
        self.assertEqual(_money(1234, 0), "1.234")
        self.assertEqual(_money(1234.567, 3), "1.234,567")
        self.assertEqual(_words(currency, 176700), "Cento e setenta e seis mil e setecentos kwanzas.")
        self.assertEqual(_words(currency, 1.01), "Um kwanza e um cêntimo.")

    def test_lookup(self):
        """验证查验链接的空格编码，缺少税号时不生成伪二维码。"""
        move = SimpleNamespace(company_id=SimpleNamespace(vat="5000000000"), name="FT DEMO/1")
        with patch("qrcode.QRCode.add_data") as add:
            _qr(move)
            self.assertTrue(add.call_args.args[0].endswith("emissor=5000000000&document=FT%20DEMO/1"))
        move.company_id.vat = False
        self.assertFalse(_qr(move))
