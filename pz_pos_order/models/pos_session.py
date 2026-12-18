from math import isfinite

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.osv import expression
from odoo.tools import float_compare


# 仅服务端可传递这两个标记，普通留言不能通过 RPC 上下文切换到内部日志。
_CASH_LOG = object()
_SESSION_END_LOG = object()


class PosSession(models.Model):
    _inherit = 'pos.session'

    def check_sale_stock(self, items):
        # 合并正向明细，按会话出库位置及其内部货位统计可用量，不含预留和本单退款。
        self.ensure_one()
        self.check_access_rights('read')
        self.check_access_rule('read')
        demand = {}
        for product_id, qty in items:
            if qty > 0:
                demand[product_id] = demand.get(product_id, 0) + qty
        products = self.env['product.product'].browse(list(demand)).filtered(lambda p: p.type == 'product')
        location = self.config_id.picking_type_id.default_location_src_id
        if products and location.usage == 'internal':
            totals = self.env['stock.quant']._read_group(
                [('location_id', 'child_of', location.id), ('location_id.usage', '=', 'internal'),
                 ('product_id', 'in', products.ids)],
                ['product_id'], ['quantity:sum', 'reserved_quantity:sum'])
            quantities = {product: qty - reserved for product, qty, reserved in totals}
            for product in products:
                if float_compare(quantities.get(product, 0), demand[product.id],
                                 precision_rounding=product.uom_id.rounding) < 0:
                    raise UserError(_('Insufficient stock for %(product)s in %(location)s.',
                                      product=product.display_name, location=location.display_name))
        return True

    # 仅更新原交班状态的名称，保留状态值和流转顺序。
    state = fields.Selection(selection_add=[('closing_control', 'Shift Reconciliation')])

    def _post_cash_details_message(self, state, difference, notes):
        # 保留原生开班和交班差异的格式、备注转义及空记录判断。
        session = self.with_context(_pz_session_log=_CASH_LOG)
        return super(PosSession, session)._post_cash_details_message(state, difference, notes)

    def log_partner_message(self, partner_id, action, message_type):
        # 现金收支记账后另行记录钱箱操作，保留员工模式传入的操作人。
        session = self.with_context(_pz_session_log=_CASH_LOG)
        return super(PosSession, session).log_partner_message(partner_id, action, message_type)

    def close_session_from_ui(self, bank_payment_method_diff_pairs=None):
        # 由原生流程完成关账和异常处理，只有成功结束的通知改写内部日志。
        session = self.with_context(_pz_session_log=_SESSION_END_LOG)
        return super(PosSession, session).close_session_from_ui(bank_payment_method_diff_pairs)

    def message_post(self, *, body='', **kwargs):
        # 仅接管原生 POS 操作日志，其他留言、收件人及附件沿用邮件线程机制。
        marker = self.env.context.get('_pz_session_log')
        if (marker is _CASH_LOG and not kwargs.keys() - {'author_id'}) or (
            marker is _SESSION_END_LOG and not kwargs and body == 'Point of Sale Session ended'
        ):
            # _message_log 本身不检查单据权限，提前校验会话写权限及记录规则。
            self.ensure_one()
            self.check_access_rights('write')
            self.check_access_rule('write')
            return self._message_log(body=body, author_id=kwargs.get('author_id'))
        return super().message_post(body=body, **kwargs)

    def try_cash_in_out(self, _type, amount, reason, extras):
        # 收支方向决定金额符号，两个方向都先检查原始金额和对应科目。
        self.ensure_one()
        if (_type not in ('in', 'out') or type(amount) not in (int, float)
                or not isfinite(amount) or amount <= 0 or self.currency_id.is_zero(amount)):
            raise UserError(_("Enter a positive cash amount."))
        if _type == 'out':
            # 以交班预计现金为准，允许按币种精度一次取完，不能使用银行收款抵扣。
            balance = self.get_closing_control_data()['default_cash_details']['amount']
            if self.currency_id.compare_amounts(amount, balance) > 0:
                raise UserError(_("Cash out cannot exceed the available cash balance."))
            # 在可重复读事务中更新行版本但保留审计值，并发支出由 Odoo 重试后重新验余额。
            self.env.cr.execute("UPDATE pos_session SET write_date = write_date WHERE id = %s", [self.id])
        journal = self.cash_journal_id
        if not journal.pos_cash_counterpart_id:
            return super().try_cash_in_out(_type, amount, reason, extras)

        # 仅手工收支指定对方科目。沿用原生流水创建及过账，财务端不另建反向流水。
        journal._check_pos_cash_counterpart()
        self.env['account.bank.statement.line'].create({
            'pos_session_id': self.id,
            'journal_id': journal.id,
            'amount': amount if _type == 'in' else -amount,
            'date': fields.Date.context_today(self),
            'payment_ref': '-'.join([self.name, extras['translatedType'], reason]),
            'counterpart_account_id': journal.pos_cash_counterpart_id.id,
        })

    def _get_pos_ui_pos_config(self, params):
        # 用外部 ID 标识默认客户，避免按名称或固定数据库编号置顶。
        values = super()._get_pos_ui_pos_config(params)
        partner = self.env.ref('pengzhan_base.partner_client_final', raise_if_not_found=False)
        values['pengzhan_client_final_id'] = partner.id if partner else False
        return values

    def _get_pos_ui_res_partner(self, params):
        # 默认客户也需经过正常访问规则读取，避免初始加载数量限制导致无法置顶。
        values = super()._get_pos_ui_res_partner(params)
        partner = self.env.ref('pengzhan_base.partner_client_final', raise_if_not_found=False)
        if partner and partner.id not in {row['id'] for row in values}:
            values += self.env['res.partner'].search_read(
                [('id', '=', partner.id)], params['search_params']['fields'])
        return values

    def _loader_params_res_partner(self):
        # 加载联系人类型供前端筛选，保留历史订单所需的联系人资料。
        values = super()._loader_params_res_partner()
        values['search_params']['fields'].append('partner_type')
        return values

    def get_pos_customers_by_params(self, custom_search_params):
        # 客户选择搜索独立限制类型；原生按 ID 补载历史订单联系人仍保持可用。
        params = dict(custom_search_params)
        params['domain'] = expression.AND([
            params.get('domain', []), self.env['res.partner']._customer_selection_domain()])
        return super().get_pos_ui_res_partner_by_params(params)

    def _loader_params_product_product(self):
        # 无成本组的收银员继续加载商品，但响应中不包含受限的产品成本。
        values = super()._loader_params_product_product()
        values['search_params']['fields'].append('pos_max_discount')
        if not self.env.user.has_group('pengzhan_base.group_product_cost_reader'):
            values['search_params']['fields'] = [
                name for name in values['search_params']['fields'] if name != 'standard_price']
        return values
