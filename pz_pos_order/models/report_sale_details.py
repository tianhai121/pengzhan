from collections import defaultdict

from odoo import api, models


class _DailyLines:
    """只在本次打印过程中随原生遍历收集订单号，避免重复检索订单和混入其他会话。"""

    def __init__(self):
        # 原生报表按销售、退款分表，再按变体、单价和折扣率汇总。
        self.names = defaultdict(set)
        self.discounts = defaultdict(float)
        self.discounted_orders = set()

    def add(self, line):
        # 逐行复算折前含税额，保留税务映射、逐行舍入和退款负号。
        key = (line.qty < 0, line.product_id.id, line.price_unit, line.discount)
        self.names[key].add(line.order_id.name)
        if line.discount:
            self.discounted_orders.add(line.order_id.id)
            gross = line.tax_ids_after_fiscal_position.compute_all(
                line.price_unit, line.currency_id, line.qty, product=line.product_id,
                partner=line.order_id.partner_id)['total_included']
            self.discounts[key] += line.currency_id.round(gross - line.price_subtotal_incl)


class ReportSaleDetails(models.AbstractModel):
    _inherit = 'report.point_of_sale.report_saledetails'

    def _get_product_total_amount(self, line):
        # 打印以实际含税行小计为准，不影响其他销售明细接口。
        details = self.env.context.get('pz_daily_lines')
        if isinstance(details, _DailyLines):
            details.add(line)
            return line.price_subtotal_incl
        return super()._get_product_total_amount(line)

    @api.model
    def _get_report_values(self, docids, data=None):
        # 复用原生筛选和分组，折扣次数按本次入选的不同订单计数。
        details = _DailyLines()
        report = self.with_context(pz_daily_lines=details)
        values = super(ReportSaleDetails, report)._get_report_values(docids, data)
        for rows, summary in (('products', 'products_info'), ('refund_products', 'refund_info')):
            for category in values[rows]:
                for line in category['products']:
                    key = (rows == 'refund_products', line['product_id'], line['price_unit'], line['discount'])
                    line['order_numbers'] = sorted(details.names[key])
                    line['discount_amount'] = details.discounts[key]
                category['total'] = sum(line['total_paid'] for line in category['products'])
            values[summary]['total'] = sum(category['total'] for category in values[rows])
        values['discount_number'] = len(details.discounted_orders)
        values['discount_amount'] = sum(details.discounts.values())
        values['net_sales'] = values['products_info']['total'] + values['refund_info']['total']
        values['gross_sales'] = values['net_sales'] + values['discount_amount']
        values['payment_total'] = sum(payment['total'] for payment in values['payments'])
        return values
