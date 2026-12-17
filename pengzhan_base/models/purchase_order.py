from markupsafe import Markup

from odoo import fields, models


_BILL_ORIGIN_LOG = object()


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    container_number = fields.Char(string='Container Number')

    def action_create_invoice(self):
        # 只标记无邮箱用户从采购单创建账单的调用链，客户端无法伪造对象身份。
        if self.env.user.partner_id.email:
            return super().action_create_invoice()
        orders = self.with_context(_pz_bill_origin_log=_BILL_ORIGIN_LOG)
        return super(PurchaseOrder, orders).action_create_invoice()

    def _prepare_picking(self):
        # 创建收货单时保存采购单货柜号，后续分批收货沿用原生建单流程。
        values = super()._prepare_picking()
        values['container_number'] = self.container_number
        return values

    def write(self, values):
        # 修改或清空货柜号时同步待收货单，已完成、已取消以及出库单不回写。
        result = super().write(values)
        if 'container_number' in values:
            for order in self:
                receipts = order.picking_ids.filtered(
                    lambda picking: picking.picking_type_code == 'incoming'
                    and picking.state not in ('done', 'cancel')
                )
                receipts.write({'container_number': order.container_number})
        return result


class AccountMove(models.Model):
    _inherit = 'account.move'

    def message_post(self, *, body='', **kwargs):
        # 只接管原生采购来源消息；保留原文、链接和作者，不向关注者发送通知。
        if (self.env.context.get('_pz_bill_origin_log') is _BILL_ORIGIN_LOG
                and not kwargs and self.move_type == 'in_invoice' and isinstance(body, Markup)):
            purchases = self.line_ids.purchase_line_id.order_id
            if purchases and body.endswith(Markup(',').join(po._get_html_link() for po in purchases)):
                # 内部日志不自行检查访问权限，先验证当前用户可写此账单。
                self.check_access_rights('write')
                self.check_access_rule('write')
                return self._message_log(body=body)
        return super().message_post(body=body, **kwargs)
