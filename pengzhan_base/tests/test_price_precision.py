from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPricePrecision(TransactionCase):
    def test_purchase_and_sale_digits(self):
        # 验证供应商自动带价、账单落库和折后金额，排除税率配置影响。
        vendor = self.env['res.partner'].create({'name': 'Precision vendor', 'partner_type': 'supplier'})
        customer = self.env.ref('pengzhan_base.partner_client_final')
        product = self.env['product.product'].create({
            'name': 'Precision test', 'default_code': 'TEST-UNIT-DIGITS',
            'detailed_type': 'service', 'categ_id': self.env.ref('product.cat_expense').id,
            'taxes_id': [Command.clear()], 'supplier_taxes_id': [Command.clear()],
            'list_price': 1234.5, 'standard_price': 865.126,
        })
        self.assertEqual(product.lst_price, 1235)
        self.assertEqual(product.standard_price, 865.13)
        supplier = self.env['product.supplierinfo'].create({
            'partner_id': vendor.id, 'product_tmpl_id': product.product_tmpl_id.id, 'price': 865.12346,
        })
        self.assertEqual(supplier.price, 865.1235)
        po = self.env['purchase.order'].create({
            'partner_id': vendor.id,
            'order_line': [Command.create({'product_id': product.id, 'product_qty': 100})],
        })
        self.assertEqual(po.order_line.price_unit, 865.1235)
        self.assertAlmostEqual(po.amount_total, 86512.35)
        bill, invoice = self.env['account.move'].create([{
            'move_type': kind, 'partner_id': partner.id,
            'invoice_line_ids': [Command.create({
                'product_id': product.id, 'quantity': qty, 'price_unit': price,
                'discount': discount, 'tax_ids': [Command.clear()],
            })],
        } for kind, partner, qty, price, discount in [
            ('in_invoice', vendor, 100, po.order_line.price_unit, 0),
            ('out_invoice', customer, 1, 1234.5, 5),
        ]])
        self.env.invalidate_all()
        self.assertEqual(bill.invoice_line_ids.price_unit, 865.1235)
        self.assertAlmostEqual(bill.amount_total, 86512.35)
        self.assertEqual(invoice.invoice_line_ids.price_unit, 1235)
        self.assertAlmostEqual(invoice.amount_total, 1173.25)
        (bill | invoice).invoice_line_ids.write({'price_unit': 321.9876})
        # ORM 使用二进制浮点，直接核对 PostgreSQL numeric 落库值。
        self.env.flush_all()
        self.env.cr.execute("SELECT price_unit::text FROM account_move_line WHERE id = %s", (bill.invoice_line_ids.id,))
        self.assertEqual(self.env.cr.fetchone()[0], '321.9876')
        self.assertEqual(invoice.invoice_line_ids.price_unit, 322)
