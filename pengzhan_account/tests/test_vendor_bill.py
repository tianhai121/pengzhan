from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestVendorBillProduct(TransactionCase):

    def test_bill_line_product(self):
        """验证草稿新增、直接清空产品及分节、备注和服务产品的边界。"""
        moves = self.env['account.move']
        product = self.env['product.product'].create({
            'name': 'Test service', 'type': 'service', 'categ_id': self.env.ref('product.product_category_all').id,
        })
        values = {'move_type': 'in_invoice', 'partner_id': self.env.company.partner_id.id}
        with self.assertRaisesRegex(ValidationError, 'Select a product'), self.cr.savepoint():
            moves.with_context(lang='en_US').create({
                **values, 'invoice_line_ids': [Command.create({'name': 'Missing product'})],
            })
        bill = moves.with_context(lang='en_US').create({
            **values,
            'invoice_line_ids': [
                Command.create({'display_type': 'line_section', 'name': 'Services'}),
                Command.create({'display_type': 'line_note', 'name': 'Note'}),
                Command.create({'product_id': product.id, 'price_unit': 1140}),
            ],
        })
        line = bill.invoice_line_ids.filtered(lambda item: item.display_type == 'product')
        self.assertEqual(line.product_id, product)
        with self.assertRaisesRegex(ValidationError, 'Select a product'), self.cr.savepoint():
            line.write({'product_id': False})

    def test_existing_draft_and_other_documents(self):
        """模拟旧草稿过账，并确认客户发票、退款及普通凭证不受此限制。"""
        moves = self.env['account.move'].with_context(lang='en_US')
        for kind in ('entry', 'out_invoice', 'in_refund', 'out_refund', 'in_receipt', 'in_invoice'):
            move = moves.new({'move_type': kind})
            line = self.env['account.move.line'].new({'move_id': move.id, 'display_type': 'product'})
            move.invoice_line_ids = line
            if kind == 'in_invoice':
                with self.assertRaisesRegex(ValidationError, 'Select a product'):
                    move._post()
            else:
                line._check_vendor_bill_product()
