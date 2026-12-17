from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMaterialIssue(TransactionCase):

    def test_header_account(self):
        # 用原生分析账户验证领用必填、共享账户、归档拒绝和普通调拨隔离。
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', self.env.company.id)], limit=1)
        operation = warehouse.int_type_id
        issue = operation.copy({'name': 'Material Issues', 'sequence_code': 'LY'})
        account = self.env['account.analytic.account'].create({
            'name': 'QA', 'plan_id': next(self.env['account.analytic.plan']._get_all_plans()).id,
            'company_id': False,
        })
        picking = self.env['stock.picking']
        values = {'picking_type_id': issue.id, 'location_id': warehouse.lot_stock_id.id,
                  'location_dest_id': warehouse.lot_stock_id.id}
        with self.assertRaises(ValidationError):
            picking.create(values.copy())
        transfer = picking.create(dict(values, pz_project_id=account.id))
        self.assertFalse(transfer.pz_material_account_id)
        self.assertFalse(transfer.pz_issue_type_id)
        with self.assertRaises(ValidationError):
            transfer.write({'pz_project_id': False})
        with self.assertRaises(ValidationError):
            transfer.write({'picking_type_id': operation.id})
        account.active = False
        with self.assertRaises(ValidationError):
            transfer._check_issue_origin()

    def test_legacy_return_account(self):
        # 同一张历史凭证合并多笔移动；只冲销本移动借方，歧义时禁止回退到库位科目。
        company = self.env.company
        accounts = self.env['account.account'].search([('company_id', '=', company.id)], limit=2)
        self.assertEqual(len(accounts), 2)
        picking = self.env['stock.picking']
        issue = picking.new({'pz_material_account_id': accounts[1].id})
        returned = picking.new({'return_id': issue})
        returned.pz_is_issue = True
        move = self.env['stock.move']
        original = move.new({'picking_id': issue, 'company_id': company.id})
        other = move.new({'picking_id': issue, 'company_id': company.id})
        reversal = move.new({'picking_id': returned, 'origin_returned_move_id': original,
                             'company_id': company.id})
        entry = self.env['account.move'].new({'company_id': company.id, 'state': 'posted'})
        layer = self.env['stock.valuation.layer'].new({
            'quantity': -1, 'company_id': company.id, 'account_move_id': entry,
        })
        original.stock_valuation_layer_ids = layer
        line = self.env['account.move.line']
        entry.line_ids = line.new({'pz_stock_move_id': other, 'balance': 5, 'account_id': accounts[1].id}) | (
            line.new({'pz_stock_move_id': original, 'balance': 5, 'account_id': accounts[0].id}))
        self.assertEqual(reversal._get_src_account({}), accounts[0].id)
        # 纯内存凭证用匹配异常文案的断言，避免回滚保存点清空临时记录。
        entry.line_ids[0].pz_stock_move_id = original
        with self.assertRaisesRegex(ValidationError, 'unique debit account'):
            reversal._get_src_account({})
        entry.line_ids[0].pz_stock_move_id = other
        entry.state = 'draft'
        with self.assertRaisesRegex(ValidationError, 'unique debit account'):
            reversal._get_src_account({})
