from datetime import date, datetime
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace

from odoo.addons.pengzhan_report.reports import _date, _money, _qr, _words


class TestPrintedValues(TestCase):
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
