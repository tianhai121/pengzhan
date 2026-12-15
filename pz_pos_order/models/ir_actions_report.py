from odoo import api, models


class IrActionsReport(models.Model):
    _inherit = 'ir.actions.report'

    @api.model
    def _run_wkhtmltopdf(self, bodies, report_ref=False, *args, **kwargs):
        # 按实际报表限定短等待，普通财务发票、出库单及其他报表沿用原设置。
        report = self._get_report(report_ref) if report_ref else self.browse()
        fast = report.report_name == 'point_of_sale.report_saledetails' or (
            self.env.context.get('pz_pos_payment')
            and report.report_name == 'account.report_invoice_with_payments'
        )
        renderer = self.with_context(pz_fast_pos_pdf=bool(fast))
        return super(IrActionsReport, renderer)._run_wkhtmltopdf(bodies, report_ref, *args, **kwargs)

    @api.model
    def _build_wkhtmltopdf_args(self, *args, **kwargs):
        # 服务端已生成明细和税额，保留 100 毫秒供页眉页码脚本完成布局。
        arguments = super()._build_wkhtmltopdf_args(*args, **kwargs)
        if self.env.context.get('pz_fast_pos_pdf') and '--javascript-delay' in arguments:
            arguments[arguments.index('--javascript-delay') + 1] = '100'
        return arguments
