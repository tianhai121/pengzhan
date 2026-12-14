from io import BytesIO
from itertools import groupby

from lxml import etree, html

from odoo import models


class IrActionsReport(models.Model):
    _inherit = 'ir.actions.report'

    def _build_wkhtmltopdf_args(self, *args, **kwargs):
        # 本报表无脚本和外部资源，无须等待 JavaScript；其他报表保留原生等待参数。
        arguments = super()._build_wkhtmltopdf_args(*args, **kwargs)
        if self.env.context.get('pengzhan_delivery_report') and '--javascript-delay' in arguments:
            arguments[arguments.index('--javascript-delay') + 1] = '0'
        return arguments

    def _pz_stock_report(self, picking, report_name):
        # 两个入口各自保留原明细；已完成销售出库仅在交货条入口使用 A5。
        if picking.picking_type_code in ('incoming', 'internal'):
            if report_name == 'stock.report_picking':
                return 'pengzhan_base.action_stock_operations'
            return 'pengzhan_base.action_stock_slip'
        if report_name == 'stock.report_deliveryslip' and picking.picking_type_code == 'outgoing' and picking.state == 'done':
            return 'pengzhan_base.action_report_delivery_note'
        return report_name

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        # 按相邻报表分组，混合纸型批量打印时保持原单据顺序。
        report = self._get_report(report_ref)
        ids = [res_ids] if isinstance(res_ids, int) else res_ids
        if report.report_name == 'pengzhan_base.report_delivery_note':
            return super(IrActionsReport, self.with_context(
                pengzhan_delivery_report=True))._render_qweb_pdf(report_ref, res_ids, data)
        if report.report_name not in ('stock.report_deliveryslip', 'stock.report_picking') or not ids:
            return super()._render_qweb_pdf(report_ref, res_ids, data)
        pickings = self.env['stock.picking'].browse(ids)
        results = []
        for target, records in groupby(pickings, key=lambda p: self._pz_stock_report(p, report.report_name)):
            group_ids = [p.id for p in records]
            renderer = self.with_context(pengzhan_delivery_report=target == 'pengzhan_base.action_report_delivery_note')
            results.append(super(IrActionsReport, renderer)._render_qweb_pdf(
                report_ref if target == report.report_name else target, group_ids, dict(data or {})))
        if len(results) == 1:
            return results[0]
        if results[0][1] != 'pdf':
            return b''.join(content for content, kind in results), results[0][1]
        streams = [BytesIO(content) for content, kind in results]
        try:
            with self._merge_pdfs(streams) as merged:
                return merged.getvalue(), 'pdf'
        finally:
            for stream in streams:
                stream.close()

    def _prepare_html(self, source, report_model=False):
        # 此报表自带完整样式且无网络资源，直接构建正文，省去原生空页眉页脚的资源请求。
        if not self.env.context.get('pengzhan_delivery_report'):
            return super()._prepare_html(source, report_model)
        root = html.fromstring(source)
        head = etree.tostring(root.find('head'), encoding='unicode', method='html')
        bodies, ids = [], []
        for article in root.xpath('//main/div[@data-oe-model="stock.picking"]'):
            body = etree.tostring(article, encoding='unicode', method='html')
            bodies.append(f'<!DOCTYPE html><html>{head}<body>{body}</body></html>')
            ids.append(int(article.get('data-oe-id')))
        return bodies, ids, False, False, {}
