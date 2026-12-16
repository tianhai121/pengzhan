from io import BytesIO
from unittest.mock import patch

from PyPDF2 import PdfFileReader

from lxml import html

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestDeliveryNote(TransactionCase):

    def setUp(self):
        # 使用事务内耗材和订单执行真实出库流程，所有记录随测试回滚。
        super().setUp()
        self.customer = self.env.ref('pengzhan_base.partner_client_final')
        self.product = self.env['product.product'].create({
            'name': 'Delivery Test Product', 'default_code': 'TEST-DN',
            'detailed_type': 'consu', 'categ_id': self.env.ref('product.cat_expense').id,
        })
        self.tax = self.env['account.tax'].create({
            'name': 'Delivery Test 14%', 'amount': 14, 'amount_type': 'percent',
            'type_tax_use': 'sale', 'company_id': self.env.company.id,
        })
        self.warehouse = self.env['stock.warehouse'].search([('company_id', '=', self.env.company.id)], limit=1)

    def _sale_delivery(self, quantity=2, line_count=1, dozens=False, free=False):
        # 仅在测试夹具中模拟历史已确认订单，继续验证原生库存和打印流程。
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id, 'warehouse_id': self.warehouse.id,
            'order_line': [Command.create({
                'product_id': self.product.id, 'product_uom_qty': 5,
                'product_uom': (self.env.ref('uom.product_uom_dozen') if dozens else self.product.uom_id).id,
                'price_unit': 0 if free else (1200 if dozens else 100), 'discount': 10, 'tax_id': [Command.set(self.tax.ids)],
            }) for i in range(line_count)],
        })
        with patch.object(type(order), '_pz_block_confirmation'):
            order.action_confirm()
        picking = order.picking_ids
        picking.move_ids.write({'quantity': quantity, 'picked': True})
        picking.with_context(cancel_backorder=True)._action_done()
        self.assertEqual(picking.state, 'done')
        return picking

    def test_quotation_only(self):
        # 验证手动确认、导入和默认状态三种入口，并确认报价仍可编辑。
        orders = self.env['sale.order']
        vals = {'partner_id': self.customer.id}
        quote = orders.create(vals)
        quote.write({'state': 'sent'})
        with self.assertRaises(UserError):
            quote.action_confirm()
        with self.assertRaises(UserError):
            quote.write({'state': 'sale'})
        with self.assertRaises(UserError):
            orders.create(dict(vals, state='sale'))
        with self.assertRaises(UserError):
            orders.with_context(default_state='sale').create(vals)
        self.assertEqual(quote.state, 'sent')
        self.assertFalse(quote.picking_ids)

    def _pos_delivery(self):
        # 同商品两条不同含税成交价，经原生 POS 流程合并为一个库存移动。
        config = self.env['pos.config'].create({'name': 'Delivery Note Test POS'})
        session = self.env['pos.session'].create({'config_id': config.id})
        order = self.env['pos.order'].create({
            'session_id': session.id, 'partner_id': self.customer.id,
            'amount_total': 307.8, 'amount_tax': 37.8, 'amount_paid': 307.8, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': self.product.id, 'qty': 1, 'price_unit': price,
                'discount': 10, 'price_subtotal': price * .9,
                'price_subtotal_incl': price * .9 * 1.14,
                'tax_ids': [Command.set(self.tax.ids)],
            }) for price in (100, 200)],
        })
        picking = self.env['stock.picking']._create_picking_from_pos_order_lines(
            self.customer.property_stock_customer.id, order.lines,
            self.warehouse.out_type_id, self.customer)
        picking.write({'pos_order_id': order.id, 'pos_session_id': session.id})
        self.assertEqual(picking.state, 'done')
        return order, picking

    def test_sale_discount_tax_and_actual_quantity(self):
        # 含税金额来自实际交付两件而非订单五件，展示与税计算一致。
        picking = self._sale_delivery()
        currency = picking.sale_id.currency_id
        rows = picking._get_sale_delivery_lines(picking.move_ids, currency)
        self.assertEqual(rows[0]['quantity'], 2)
        self.assertAlmostEqual(rows[0]['unit_price'], 102.6)
        self.assertAlmostEqual(rows[0]['amount'], 205.2)
        self.tax.price_include = True
        rows = picking._get_sale_delivery_lines(picking.move_ids, currency)
        self.assertAlmostEqual(rows[0]['unit_price'], 90)
        self.assertAlmostEqual(rows[0]['amount'], 180)

    def test_uom_conversion(self):
        # 一打销售单位换算成件，单价和数量同步换算，避免金额扩大十二倍。
        picking = self._sale_delivery(dozens=True)
        move = self.env['stock.move'].new({
            'product_id': self.product.id, 'product_uom': self.product.uom_id.id,
            'quantity': 2, 'sale_line_id': picking.move_ids.sale_line_id.id,
        })
        rows = picking._get_sale_delivery_lines(move, picking.sale_id.currency_id)
        self.assertAlmostEqual(rows[0]['unit_price'], 102.6)
        self.assertAlmostEqual(rows[0]['amount'], 205.2)

    def test_pos_keeps_individual_prices_and_ambiguous_partial(self):
        # 同商品不同成交价分行，不取平均；部分出库无法辨别价格时保持未知。
        order, picking = self._pos_delivery()
        self.assertEqual(len(picking.move_ids), 1)
        rows = picking._get_pos_delivery_lines(picking.move_ids, order.currency_id)
        self.assertEqual(len(rows), 2)
        self.assertAlmostEqual(rows[0]['unit_price'], 102.6)
        self.assertAlmostEqual(rows[1]['unit_price'], 205.2)
        move = self.env['stock.move'].new({
            'product_id': self.product.id, 'product_uom': self.product.uom_id.id, 'quantity': 1,
        })
        rows = picking._get_pos_delivery_lines(move, order.currency_id)
        self.assertIsNone(rows[0]['amount'])
        self.assertTrue(rows[0]['remark'])
        order.lines[1].write({'price_subtotal_incl': 102.6})
        rows = picking._get_pos_delivery_lines(move, order.currency_id)
        self.assertAlmostEqual(rows[0]['amount'], 102.6)

    def test_pos_refund_delivery_price_and_direction(self):
        """同商品换货时分开取价，退款按本次折后含税价打印负数，不回查原销售价。"""
        original, _picking = self._pos_delivery()
        order = self.env['pos.order'].create({
            'session_id': original.session_id.id, 'partner_id': self.customer.id,
            'amount_total': 45.6, 'amount_tax': 5.6, 'amount_paid': 45.6, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': self.product.id, 'qty': qty, 'price_unit': price,
                'discount': discount, 'price_subtotal': subtotal, 'price_subtotal_incl': subtotal * 1.14,
                'tax_ids': [Command.set(self.tax.ids)],
                'refunded_orderline_id': original.lines[0].id if qty < 0 else False,
            }) for qty, price, discount, subtotal in [(1, 120, 0, 120), (-1, 100, 20, -80)]],
        })
        self.warehouse.out_type_id.return_picking_type_id = self.warehouse.in_type_id
        pickings = self.env['stock.picking']._create_picking_from_pos_order_lines(
            self.customer.property_stock_customer.id, order.lines, self.warehouse.out_type_id, self.customer)
        pickings.write({'pos_order_id': order.id, 'pos_session_id': order.session_id.id})
        # 构造启用限价前的历史换货单，保留原有异价退款打印断言。
        with patch.object(type(order), '_check_pos_pricing'):
            order.state = 'paid'
        self.assertCountEqual(order.get_receipt_document_ids()['delivery_ids'], pickings.ids)
        refund = pickings.filtered(lambda p: p.picking_type_code == 'incoming')
        sale = pickings - refund
        self.assertEqual(refund.move_ids.quantity, 1)
        row = refund._get_pos_delivery_lines(refund.move_ids, order.currency_id)[0]
        self.assertEqual(row['quantity'], -1)
        self.assertAlmostEqual(row['unit_price'], 91.2)
        self.assertAlmostEqual(row['amount'], -91.2)
        sale_row = sale._get_pos_delivery_lines(sale.move_ids, order.currency_id)[0]
        self.assertEqual(sale_row['quantity'], 1)
        self.assertAlmostEqual(sale_row['unit_price'], 136.8)
        report = self.env['ir.actions.report']
        self.assertEqual(report._pz_stock_report(refund, 'stock.report_deliveryslip'),
                         'pengzhan_base.action_report_delivery_note')
        self.assertEqual(report._pz_stock_report(refund, 'stock.report_picking'),
                         'pengzhan_base.action_stock_operations')
        self.assertEqual(refund._get_delivery_note_values()['total'], order.currency_id.format(-91.2))

    def test_manual_delivery_hides_prices_in_mixed_batch(self):
        """手工出库即使填写销售单号，也不能在混打时继承销售单的价格列和金额汇总。"""
        sale = self._sale_delivery()
        manual = self.env['stock.picking'].create({
            'picking_type_id': sale.picking_type_id.id, 'partner_id': self.customer.id,
            'location_id': sale.location_id.id, 'location_dest_id': sale.location_dest_id.id,
            'origin': sale.sale_id.name,
            'move_ids': [Command.create({
                'name': self.product.name, 'product_id': self.product.id,
                'product_uom': self.product.uom_id.id, 'product_uom_qty': 2,
                'location_id': sale.location_id.id, 'location_dest_id': sale.location_dest_id.id,
            })],
        })
        manual.action_confirm()
        manual.move_ids.write({'quantity': 2, 'picked': True})
        manual._action_done()
        info = manual._get_delivery_note_values()
        self.assertFalse(info['show_prices'])
        self.assertFalse(info['pages'][0][0]['remark'])
        content, _kind = self.env['ir.actions.report']._render_qweb_html(
            'pengzhan_base.action_report_delivery_note', [sale.id, manual.id])
        priced, plain = html.fromstring(content).xpath('//div[@class="sheet"]')
        for sheet, columns in ((priced, 8), (plain, 6)):
            table = sheet.xpath('.//table[@class="items"]')[0]
            self.assertEqual(len(table.xpath('colgroup/col')), columns)
            self.assertEqual(len(table.xpath('thead/tr/th')), columns)
            self.assertTrue(all(len(row.xpath('td')) == columns for row in table.xpath('tbody/tr')))
            self.assertIn('TEST-DN', sheet.text_content())
            self.assertEqual(len(sheet.xpath('.//div[@class="total" or @class="words"]')), 2 if columns == 8 else 0)
        self.assertEqual(len(plain.xpath('.//table[@class="items"]/tbody/tr[1]/td[@class="number"]')), 1)
        self.assertNotIn(sale.sale_id.currency_id.name, plain.text_content())

    def test_missing_and_free_prices(self):
        # 未关联成交单据留空且总额未知；明确免费商品的单价和合计仍为零。
        picking = self._sale_delivery(free=True)
        self.assertEqual(picking._get_sale_delivery_lines(picking.move_ids, picking.sale_id.currency_id)[0]['amount'], 0)
        picking.move_ids.sale_line_id = False
        info = picking._get_delivery_note_values()
        self.assertEqual(info['total'], '—')
        self.assertEqual(info['pages'][0][0]['unit_price'], '')
        self.assertTrue(info['pages'][0][0]['remark'])

    def test_pagination_languages_and_offline_html(self):
        # 每页重复标题、页码和表头，客户与单据信息只在首页显示，正文不加载外部资源。
        self.env.user.lang = 'zh_CN'
        picking = self._sale_delivery(line_count=41)
        info = picking._get_delivery_note_values()
        self.assertEqual([len(page) for page in info['pages']], [18, 22, 1])
        self.assertEqual(info['blank_rows'], [0, 0, 21])
        self.assertEqual(picking.with_context(lang='zh_CN')._delivery_amount_words(
            15000, self.env.ref('base.AOA')), '壹万伍仟宽扎整')
        report = self.env['ir.actions.report']
        content, kind = report._render_qweb_html('pengzhan_base.action_report_delivery_note', picking.ids)
        tree = html.fromstring(content)
        sheets = tree.xpath('//div[@class="sheet"]')
        self.assertEqual(len(sheets), 3)
        for index, sheet in enumerate(sheets, 1):
            self.assertEqual(sheet.xpath('.//span[@class="page-number"]/text()'), [f'{index}/3'])
            self.assertEqual(len(sheet.xpath('./table[@class="meta"]')), int(index == 1))
            self.assertTrue(sheet.xpath('./h1') and sheet.xpath('.//h2'))
            self.assertTrue(sheet.xpath('./table[@class="items"]/thead'))
        self.assertIn('腾飞建材线缆', content.decode())
        self.assertFalse(tree.xpath('//script | //link | //img'))
        bodies, ids, header, footer, args = report.with_context(pengzhan_delivery_report=True)._prepare_html(content, 'stock.picking')
        self.assertEqual(ids, picking.ids)
        self.assertFalse(header or footer)
        self.assertEqual(len(bodies), 1)
        paper = self.env.ref('pengzhan_base.paperformat_delivery_note')
        native_args = report._build_wkhtmltopdf_args(paper, landscape=False)
        fast_args = report.with_context(pengzhan_delivery_report=True)._build_wkhtmltopdf_args(paper, landscape=False)
        self.assertEqual(fast_args[fast_args.index('--javascript-delay') + 1], '0')
        self.assertEqual(native_args[native_args.index('--javascript-delay') + 1],
                         self.env['ir.config_parameter'].get_param('report.print_delay', '1000'))

    def test_delivery_pdf_physical_pages(self):
        # 让实际转换器检查一行长品名和三页满表，防止页码单独落到下一张纸。
        report = self.env['ir.actions.report'].with_context(force_report_rendering=True)
        if report.get_wkhtmltopdf_state() not in ('ok', 'workers'):
            self.skipTest('wkhtmltopdf unavailable')
        self.env.user.lang = 'zh_CN'
        for count in (1, 41):
            with self.subTest(count=count):
                if count == 1:
                    self.product.name = '给排水 PVC直管 20mm×3m'
                else:
                    self.product.name = 'Delivery Test Product'
                picking = self._sale_delivery(line_count=count)
                data, kind = report._render_qweb_pdf('stock.action_report_delivery', picking.ids)
                self.assertEqual(kind, 'pdf')
                self.assertEqual(PdfFileReader(BytesIO(data)).getNumPages(), 1 if count == 1 else 3)

    def test_existing_report_routing(self):
        # 中文用户从原交货单入口打印仍使用中文；其他调拨继续保持原格式。
        self.env.user.lang = 'zh_CN'
        picking = self._sale_delivery()
        report = self.env['ir.actions.report']
        content, kind = report._render_qweb_pdf('stock.action_report_delivery', picking.ids)
        self.assertIn('腾飞建材线缆', content.decode())
        for operation in (self.warehouse.int_type_id, self.warehouse.in_type_id, self.warehouse.out_type_id):
            other = self.env['stock.picking'].create({
                'picking_type_id': operation.id, 'partner_id': self.customer.id,
                'location_id': (operation.default_location_src_id or self.customer.property_stock_supplier).id,
                'location_dest_id': (operation.default_location_dest_id or self.customer.property_stock_customer).id,
            })
            content, kind = report._render_qweb_pdf('stock.action_report_delivery', other.ids)
            self.assertNotIn('腾飞建材线缆', content.decode())

    def test_delivery_language_follows_printing_user(self):
        # 用户、客户和请求语言不一致时，商号及表格标签必须跟随实际打印用户。
        picking = self._sale_delivery()
        for language, customer_language, title, label in (
            ('pt_AO', 'zh_CN', 'Tengfei Materiais de Construção e Cabos', 'Guia de entrega'),
            ('pt_PT', 'zh_CN', 'Tengfei Materiais de Construção e Cabos', 'Guia de entrega'),
            ('zh_CN', 'pt_AO', '腾飞建材线缆', '销售出库单'),
        ):
            self.env.user.lang = language
            self.customer.lang = customer_language
            report = self.env['ir.actions.report'].with_context(lang=customer_language)
            content, kind = report._render_qweb_html('pengzhan_base.action_report_delivery_note', picking.ids)
            tree = html.fromstring(content)
            self.assertEqual(tree.xpath('//h1/text()'), [title])
            self.assertEqual(tree.xpath('//h2/text()'), [label])

    def test_receipt_documents_are_read_only_and_access_checked(self):
        # 付款前拒绝；付款后只返回已有记录，未开票不创建发票，跨公司及无权限访问被拒绝。
        order, picking = self._pos_delivery()
        with self.assertRaises(UserError):
            order.get_receipt_document_ids()
        # 模拟历史同商品异价单已结算，仅隔离与凭证访问无关的新定价检查。
        with patch.object(type(order), '_check_pos_pricing'):
            order.state = 'paid'
        count = self.env['account.move'].search_count([])
        documents = order.get_receipt_document_ids()
        self.assertEqual(documents['delivery_ids'], picking.ids)
        self.assertFalse(documents['invoice_id'])
        self.assertEqual(count, self.env['account.move'].search_count([]))
        invoice = self.env['account.move'].create({'move_type': 'out_invoice', 'partner_id': self.customer.id})
        order.account_move = invoice
        self.assertEqual(order.get_receipt_document_ids()['invoice_id'], invoice.id)
        with self.assertRaises(AccessError):
            order.with_user(self.env.ref('base.public_user')).get_receipt_document_ids()
        company = self.env['res.company'].create({'name': 'Delivery Access Test'})
        user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Delivery Access Test', 'login': 'delivery_access_test',
            'company_id': company.id, 'company_ids': [Command.set(company.ids)],
            'groups_id': [Command.set([self.env.ref('base.group_user').id,
                                      self.env.ref('point_of_sale.group_pos_user').id,
                                      self.env.ref('stock.group_stock_user').id])],
        })
        with self.assertRaises(AccessError):
            order.with_user(user).with_context(allowed_company_ids=company.ids).get_receipt_document_ids()
