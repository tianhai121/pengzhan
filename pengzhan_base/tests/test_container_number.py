from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestContainerNumber(TransactionCase):

    def setUp(self):
        # 使用事务内采购和可消耗产品验证实际收货流程，不改已有业务单据。
        super().setUp()
        self.vendor = self.env['res.partner'].create({
            'name': 'Container Test Vendor', 'partner_type': 'supplier',
        })
        self.product = self.env['product.product'].create({
            'name': 'Container Test Product', 'default_code': 'TEST-CONTAINER-PRODUCT',
            'detailed_type': 'consu', 'categ_id': self.env.ref('product.cat_expense').id,
        })

    def _create_order(self, container_number):
        # 通过确认采购订单触发原生入库单创建，验证字段真实传递。
        order = self.env['purchase.order'].create({
            'partner_id': self.vendor.id, 'container_number': container_number,
            'order_line': [(0, 0, {
                'product_id': self.product.id, 'product_qty': 1, 'price_unit': 10,
            })],
        })
        order.button_confirm()
        self.assertEqual(len(order.picking_ids), 1)
        return order

    def test_create_update_and_clear(self):
        # 一个文本字段容纳多个号码；待收货阶段的修改、清空均同步。
        order = self._create_order('MSCU1234567 / TCLU7654321')
        self.assertEqual(order.picking_ids.container_number, order.container_number)
        order.container_number = 'MSCU9999999'
        self.assertEqual(order.picking_ids.container_number, 'MSCU9999999')
        order.container_number = False
        self.assertFalse(order.picking_ids.container_number)
        order.container_number = 'MSCU1111111'
        self.assertEqual(order.picking_ids.container_number, 'MSCU1111111')

    def test_done_and_cancelled_receipts_preserve_number(self):
        # 已收货或已取消的入库单保存当时货柜号，不随采购单后续修改。
        order = self._create_order('MSCU1234567')
        receipt = order.picking_ids
        receipt.move_ids.quantity = 1
        receipt.button_validate()
        self.assertEqual(receipt.state, 'done')
        order.container_number = 'MSCU2222222'
        self.assertEqual(receipt.container_number, 'MSCU1234567')
        other = self._create_order('TCLU1234567')
        other.picking_ids.action_cancel()
        other.container_number = 'TCLU2222222'
        self.assertEqual(other.picking_ids.container_number, 'TCLU1234567')
