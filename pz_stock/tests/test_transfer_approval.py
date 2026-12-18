from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestTransferApproval(TransactionCase):

    @classmethod
    def setUpClass(cls):
        # 在回滚事务内准备两个仓库、独立库管和一个无审批权限的库存用户。
        super().setUpClass()
        env = cls.env
        cls.source = env['stock.warehouse'].search([('company_id', '=', env.company.id)], limit=1)
        cls.target = env['stock.warehouse'].create({'name': 'Approval QA', 'code': 'APQA'})
        cls.sender, cls.receiver, cls.applicant = [
            new_test_user(env, login='pz_' + login, groups='stock.group_stock_user')
            for login in ('sender', 'receiver', 'applicant')]
        cls.source.pz_keeper_ids = [Command.set(cls.sender.ids)]
        cls.target.pz_keeper_ids = [Command.set(cls.receiver.ids)]
        cls.src = cls.source.lot_stock_id
        cls.dst = cls.target.lot_stock_id
        cls.transit = env.company.internal_transit_location_id
        cls.transit.active = True
        for wh in (cls.source, cls.target):
            if not env['stock.picking.type'].search_count([
                    ('warehouse_id', '=', wh.id), ('sequence_code', '=', 'DBIN')]):
                wh.int_type_id.copy({
                    'name': 'QA Receipt', 'sequence_code': 'DBIN', 'warehouse_id': wh.id,
                    'default_location_src_id': cls.transit.id, 'default_location_dest_id': wh.lot_stock_id.id,
                })
        category = env['product.category'].create({'name': 'Approval QA'})
        cls.product = env['product.product'].create({
            'name': 'Transfer QA', 'detailed_type': 'product', 'default_code': 'PZ-APPROVAL-QA',
            'categ_id': category.id,
        })
        env['stock.quant']._update_available_quantity(cls.product, cls.src, 10)
        cls.cross = cls.source.int_type_id.copy({
            'name': 'QA Transfer', 'sequence_code': 'QA', 'default_location_src_id': cls.src.id,
            'default_location_dest_id': cls.dst.id, 'warehouse_id': cls.source.id,
        })

    def _transfer(self, operation, destination, *quantities):
        # 通过普通库存用户建立草稿，允许同产品拆行。
        return self.env['stock.picking'].with_user(self.applicant).create({
            'picking_type_id': operation.id, 'location_id': self.src.id, 'location_dest_id': destination.id,
            'move_ids': [Command.create({
                'name': 'QA', 'product_id': self.product.id, 'product_uom': self.product.uom_id.id,
                'product_uom_qty': qty, 'location_id': self.src.id, 'location_dest_id': destination.id,
            }) for qty in quantities],
        })

    def _stock(self, location):
        # 按精确库位核对在手量和预留量，不把子库位重复统计。
        quants = self.env['stock.quant'].search([
            ('location_id', '=', location.id), ('product_id', '=', self.product.id)])
        return sum(quants.mapped('quantity')), sum(quants.mapped('reserved_quantity'))

    def test_bin_transfer(self):
        # 仅对应库管可换货位；发出到在途后接收数量不变，实际落在接收货架。
        src, dst = self.env['stock.location'].create([
            {'name': 'Shelf', 'location_id': loc.id} for loc in (self.src, self.dst)])
        self.env['stock.quant']._update_available_quantity(self.product, src, 4)
        p = self._transfer(self.cross, self.dst, 3)
        p.action_pz_submit()
        with self.assertRaises(AccessError):
            p.move_line_ids.with_user(self.applicant).location_id = src
        with self.assertRaises(ValidationError):
            p.move_line_ids.with_user(self.sender).location_id = dst
        p.move_line_ids.with_user(self.sender).location_id = src
        p.with_user(self.sender).action_pz_dispatch()
        self.assertEqual(self._stock(src), (1, 0))
        receipt = p.pz_receipt_id.with_user(self.receiver)
        with self.assertRaises(AccessError):
            receipt.move_line_ids.with_user(self.sender).location_dest_id = dst
        receipt.move_line_ids.location_dest_id = dst
        receipt.action_pz_receive()
        self.assertEqual(self._stock(dst), (3, 0))

    def test_cross_transfer(self):
        # 两次审核分别产生真实库存变动，接收单不能改量、取消或重复确认。
        p = self._transfer(self.cross, self.dst, 5)
        with self.assertRaises(AccessError):
            p.button_validate()
        p.action_pz_submit()
        receipt = p.pz_receipt_id
        self.assertEqual(receipt.pz_stage, 'waiting')
        self.assertEqual(receipt.move_ids.product_uom_qty, 5)
        self.assertEqual(receipt.picking_type_id.sequence_code, 'DBIN')
        self.assertEqual(self._stock(self.transit), (0, 0))
        with self.assertRaises(ValidationError):
            receipt.with_user(self.receiver).action_pz_receive()
        self.assertEqual(self._stock(self.src), (10, 5))
        with self.assertRaises(AccessError):
            p.with_user(self.receiver).action_pz_dispatch()
        with self.assertRaises(AccessError):
            p.move_ids.product_uom_qty = 4
        with self.assertRaises(AccessError):
            p.move_line_ids.quantity = 2
        sender = p.with_user(self.sender)
        sender.write({'move_ids_without_package': [Command.update(p.move_ids.id, {'product_uom_qty': 4})]})
        self.assertEqual(receipt.move_ids.product_uom_qty, 4)
        self.assertEqual(self._stock(self.src), (10, 4))
        sender.action_pz_dispatch()
        self.assertEqual(self._stock(self.src), (6, 0))
        self.assertEqual(self._stock(self.transit), (4, 4))
        self.assertEqual(self._stock(self.dst), (0, 0))
        receipt = p.pz_receipt_ids.with_user(self.receiver)
        self.assertEqual(receipt.pz_stage, 'receive')
        with self.assertRaises(AccessError):
            receipt.move_ids.product_uom_qty = 3
        with self.assertRaises(AccessError):
            receipt.action_cancel()
        with self.assertRaises(ValidationError):
            receipt.action_pz_reject()
        with self.assertRaises(AccessError):
            receipt.with_user(self.sender).action_pz_receive()
        receipt.action_pz_receive()
        self.assertEqual(self._stock(self.transit), (0, 0))
        self.assertEqual(self._stock(self.dst), (4, 0))
        self.assertEqual(p.pz_received_by, self.receiver)
        self.assertEqual(p.pz_stage, 'done')
        with self.assertRaises(ValidationError):
            receipt.action_pz_receive()

    def test_rejection_and_shortage(self):
        # 缺货整单回滚，驳回释放预留，撤销库管资格后拒绝直接调用。
        p = self._transfer(self.cross, self.dst, 6, 5)
        with self.assertRaises(ValidationError):
            p.action_pz_submit()
        self.assertEqual(self._stock(self.src), (10, 0))
        p.move_ids[0].product_uom_qty = 3
        p.action_pz_submit()
        sender = p.with_user(self.sender)
        with self.assertRaises(ValidationError):
            sender.move_ids[0].product_uom_qty = 9
        self.assertEqual(self._stock(self.src), (10, 8))
        wizard = self.env['pz.transfer.rejection'].with_user(self.sender).create({
            'picking_id': p.id, 'reason': 'QA'})
        self.source.pz_keeper_ids = [Command.clear()]
        with self.assertRaises(AccessError):
            wizard.action_reject()
        self.source.pz_keeper_ids = [Command.set(self.sender.ids)]
        old = p.pz_receipt_id
        wizard.action_reject()
        self.assertEqual(old.state, 'cancel')
        self.assertEqual(old.pz_original_id, p)
        self.assertFalse(p.pz_receipt_id)
        self.assertEqual(p.location_dest_id, self.dst)
        self.assertEqual(p.state, 'draft')
        self.assertFalse(p.pz_stage)
        self.assertEqual(self._stock(self.src), (10, 0))
        sender.action_pz_submit()
        self.assertNotEqual(p.pz_receipt_id, old)
        sender.action_pz_dispatch()
        self.assertEqual(self._stock(self.transit), (8, 8))

    def test_same_warehouse(self):
        # 同仓提交直接完成，禁止通过同仓作业改道到其他仓库。
        local = self.env['stock.location'].create({
            'name': 'QA', 'location_id': self.src.id, 'usage': 'internal'})
        with self.assertRaises(ValidationError):
            self._transfer(self.source.int_type_id, self.dst, 2)
        p = self._transfer(self.source.int_type_id, local, 2)
        p.action_pz_submit()
        self.assertEqual(p.state, 'done')
        self.assertEqual(self._stock(local), (2, 0))
        self.assertFalse(p.pz_receipt_ids)

    def test_approval_permissions(self):
        # 禁止伪造审核信息、越公司操作、擅自配置名单或在未配置时审核。
        p = self._transfer(self.cross, self.dst, 1)
        with self.assertRaises(AccessError):
            p.with_context(_pz_flow=True).button_validate()
        with self.assertRaises(AccessError):
            p.write({'pz_stage': 'done'})
        with self.assertRaises(AccessError):
            self.source.with_user(self.applicant).write({'pz_keeper_ids': [Command.set(self.applicant.ids)]})
        p.action_pz_submit()
        with self.assertRaises(AccessError):
            p.with_user(self.sender).with_context(allowed_company_ids=[-1]).action_pz_dispatch()
        self.source.pz_keeper_ids = [Command.clear()]
        with self.assertRaises(AccessError):
            p.with_user(self.sender).action_pz_dispatch()
        self.assertEqual(self._stock(self.src), (10, 1))

    def test_native_receipt_delivery(self):
        # 收货与出库沿原生按钮完成，不进入内部审核。
        for op in (self.source.in_type_id, self.source.out_type_id):
            src = op.default_location_src_id or self.env.ref('stock.stock_location_suppliers')
            dst = op.default_location_dest_id or self.env.ref('stock.stock_location_customers')
            p = self.env['stock.picking'].with_user(self.applicant).create({
                'picking_type_id': op.id, 'location_id': src.id, 'location_dest_id': dst.id,
                'move_ids': [Command.create({
                    'name': 'QA', 'product_id': self.product.id, 'product_uom': self.product.uom_id.id,
                    'product_uom_qty': 1, 'location_id': src.id, 'location_dest_id': dst.id,
                })],
            })
            p.action_confirm()
            p.move_ids.quantity = 1
            p.button_validate()
            self.assertEqual(p.state, 'done')
            self.assertFalse(p.pz_stage)

    def test_pair_cancel(self):
        # 验证两端取消、禁止手工接收及接收库管越权。
        for from_receipt in (False, True):
            p = self._transfer(self.cross, self.dst, 2)
            p.action_pz_submit()
            r = p.pz_receipt_id
            with self.assertRaises(AccessError):
                self.env['stock.picking'].with_user(self.applicant).create({
                    'picking_type_id': r.picking_type_id.id, 'location_id': self.transit.id,
                    'location_dest_id': self.dst.id})
            with self.assertRaises(AccessError):
                r.with_user(self.receiver).action_cancel()
            (r.with_user(self.sender) if from_receipt else p).action_cancel()
            self.assertEqual((p.state, r.state), ('cancel', 'cancel'))
            self.assertEqual(self._stock(self.src), (10, 0))
            self.assertEqual(self._stock(self.transit), (0, 0))

    def test_transit_return(self):
        # 冻结期间不可接收或重复取消，只有发起人能撤销，最终只能由发出库管全额退回。
        p = self._transfer(self.cross, self.dst, 2, 3)
        p.action_pz_submit()
        p.with_user(self.sender).action_pz_dispatch()
        r = p.pz_receipt_id.with_user(self.receiver)
        with self.assertRaises(AccessError):
            r.action_pz_request_return()
        with self.assertRaises(ValidationError):
            p._pz_request_return(' ')
        p._pz_request_return('QA')
        back = p.pz_return_id
        self.assertEqual((p.pz_stage, r.pz_stage, back.pz_stage), ('returning', 'held', 'back'))
        self.assertEqual(self._stock(self.transit), (5, 5))
        with self.assertRaises(ValidationError):
            r.action_pz_receive()
        with self.assertRaises(ValidationError):
            p._pz_request_return('again')
        with self.assertRaises(AccessError):
            p.with_user(self.sender).action_pz_withdraw_return()
        p.action_pz_withdraw_return()
        self.assertEqual(back.state, 'cancel')
        self.assertEqual(r.pz_stage, 'receive')
        self.assertEqual(self._stock(self.transit), (5, 5))
        p.with_user(self.sender)._pz_request_return('QA2')
        with self.assertRaises(AccessError):
            p.pz_return_id.action_pz_confirm_return()
        with self.assertRaises(ValidationError):
            back.with_user(self.sender).action_pz_confirm_return()
        p.pz_return_id.with_user(self.sender).action_pz_confirm_return()
        self.assertEqual((p.state, r.state, p.pz_return_id.state), ('done', 'cancel', 'done'))
        self.assertEqual(p.pz_stage, 'returned')
        self.assertEqual(self._stock(self.transit), (0, 0))
        self.assertEqual(self._stock(self.src), (10, 0))
        self.assertEqual(self._stock(self.dst), (0, 0))
        with self.assertRaises(ValidationError):
            p.pz_return_id.with_user(self.sender).action_pz_confirm_return()
