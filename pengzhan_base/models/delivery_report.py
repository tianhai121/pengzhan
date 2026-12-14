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

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        # 复用交货单打印入口；已完成出库使用实际数量，未完成及其他调拨保留原格式。
        report = self._get_report(report_ref)
        ids = [res_ids] if isinstance(res_ids, int) else res_ids
        if report.report_name == 'pengzhan_base.report_delivery_note':
            return super(IrActionsReport, self.with_context(
                pengzhan_delivery_report=True))._render_qweb_pdf(report_ref, res_ids, data)
        if report.report_name != 'stock.report_deliveryslip' or not ids:
            return super()._render_qweb_pdf(report_ref, res_ids, data)
        pickings = self.env['stock.picking'].browse(ids)
        if not any(p.picking_type_code == 'outgoing' and p.state == 'done' for p in pickings):
            return super()._render_qweb_pdf(report_ref, res_ids, data)
        results = []
        for outgoing, records in groupby(pickings, key=lambda p: p.picking_type_code == 'outgoing' and p.state == 'done'):
            group_ids = [p.id for p in records]
            target = 'pengzhan_base.action_report_delivery_note' if outgoing else report_ref
            renderer = self.with_context(pengzhan_delivery_report=outgoing)
            results.append(super(IrActionsReport, renderer)._render_qweb_pdf(target, group_ids, data))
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
