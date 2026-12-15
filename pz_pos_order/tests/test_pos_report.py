from unittest.mock import patch

from odoo.addons.base.models.ir_actions_report import IrActionsReport
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPosReport(TransactionCase):

    def test_print_delay_scope(self):
        # 在原生转换入口截取参数，核对日报、付款开票和其他单据之间的隔离。
        report = self.env['ir.actions.report']
        paper = self.env.ref('base.paperformat_euro')
        default = self.env['ir.config_parameter'].get_param('report.print_delay', '1000')

        def read_delay(renderer, bodies, report_ref):
            # 调用实际参数构建链，测试时不启动 PDF 子进程。
            args = renderer._build_wkhtmltopdf_args(paper, landscape=False)
            return args[args.index('--javascript-delay') + 1]

        with patch.object(IrActionsReport, '_run_wkhtmltopdf', read_delay):
            payment = report.with_context(pz_pos_payment=True)
            self.assertEqual(report._run_wkhtmltopdf([], 'point_of_sale.sale_details_report'), '100')
            self.assertEqual(payment._run_wkhtmltopdf([], 'account.account_invoices'), '100')
            self.assertEqual(report._run_wkhtmltopdf([], 'account.account_invoices'), default)
            self.assertEqual(payment._run_wkhtmltopdf([], 'stock.action_report_delivery'), default)
            delivery = report.with_context(pengzhan_delivery_report=True)
            self.assertEqual(delivery._run_wkhtmltopdf([], 'stock.action_report_delivery'), '0')
