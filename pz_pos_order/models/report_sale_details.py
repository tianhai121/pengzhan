from odoo import api, models


class ReportSaleDetails(models.AbstractModel):
    _inherit = 'report.point_of_sale.report_saledetails'

    def _get_product_total_amount(self, line):
        # 打印时直接累计订单行的折后含税金额，保留退款符号和原税额舍入。
        if self.env.context.get('pz_daily_sales_print'):
            return line.price_subtotal_incl
        return super()._get_product_total_amount(line)

    @api.model
    def _get_report_values(self, docids, data=None):
        # 仅调整每日销售报表的金额汇总，其他调用方仍使用原生销售明细接口。
        report = self.with_context(pz_daily_sales_print=True)
        values = super(ReportSaleDetails, report)._get_report_values(docids, data)
        for rows, summary in (('products', 'products_info'), ('refund_products', 'refund_info')):
            for category in values[rows]:
                category['total'] = sum(line['total_paid'] for line in category['products'])
            values[summary]['total'] = sum(category['total'] for category in values[rows])
        return values
