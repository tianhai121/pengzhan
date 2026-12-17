from odoo import _, api, Command, fields, models
from odoo.exceptions import UserError


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    pz_advance_ids = fields.One2many('account.move', 'pz_advance_order_id', string='Advance Bills')

    @api.model
    def _pz_apply_ordered_billing(self):
        # 安装和升级使用同一策略；重算时沿用原生草稿、退款和计量单位规则。
        self.env['ir.default'].set('product.template', 'purchase_method', 'purchase')
        products = self.env['product.template'].with_context(active_test=False).search([
            ('purchase_ok', '=', True), ('purchase_method', '!=', 'purchase')])
        products.with_context(tracking_disable=True).write({'purchase_method': 'purchase'})
        orders = self.search([('state', 'in', ('purchase', 'done'))])
        for start in range(0, len(orders), 500):
            batch = orders[start:start + 500]
            batch.order_line._compute_qty_invoiced()
            batch._get_invoiced()

    @api.depends('pz_advance_ids')
    def _compute_invoice(self):
        # 预付账单不占商品数量，单独纳入采购单原生账单入口。
        super()._compute_invoice()
        for order in self.filtered('pz_advance_ids'):
            order.invoice_ids |= order.pz_advance_ids
            order.invoice_count = len(order.invoice_ids)

    def action_pz_bill_options(self):
        # 仅从单张采购单表头弹窗，保留列表批量常规开单。
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'pz.purchase.bill.wizard',
                'name': _('Create Bill'), 'view_mode': 'form', 'target': 'new',
                'context': {'default_order_id': self.id}}

    def _pz_lock_billing(self):
        # 仅锁定有权访问的本公司订单，避免并发开单重复使用预付款。
        self.check_access_rights('read')
        self.check_access_rule('read')
        if any(o.company_id not in self.env.companies or o.state not in ('purchase', 'done') for o in self):
            raise UserError(_('Select a confirmed purchase order in an active company.'))
        if self:
            self.env.cr.execute('SELECT id FROM purchase_order WHERE id IN %s ORDER BY id FOR UPDATE',
                                [tuple(self.ids)])

    def _pz_advance_product(self):
        # 使用模块专用服务产品，避免同名产品或 POS 预付产品混用。
        return self.env.ref('pengzhan_base.product_purchase_advance').product_variant_id

    def _pz_advance_account(self):
        # 使用订单公司独立的预付科目，缺失时不回退到费用科目。
        self.ensure_one()
        account = self.env['account.account'].search([
            ('company_id', '=', self.company_id.id), ('code', '=', '112300'),
            ('deprecated', '=', False), ('account_type', '=', 'asset_prepayments')], limit=1)
        if not account:
            raise UserError(_('Configure prepayment account 112300 for this company.'))
        return account

    def _pz_remaining(self, exclude=None):
        # 按退货后的有效含税金额扣除已开商品及未抵扣预付，草稿也占用额度。
        self.ensure_one()
        if self.pz_refund_required:
            return 0.0
        bills = self.invoice_ids.filtered(lambda m: m.state != 'cancel' and m != exclude)
        product = self._pz_advance_product()
        total = 0
        for bill in bills:
            if bill.currency_id != self.currency_id:
                raise UserError(_('Advance billing requires the purchase order currency.'))
            lines = bill.invoice_line_ids.filtered(
                lambda l: l.purchase_line_id.order_id == self or l.product_id == product)
            total += sum(lines.mapped('price_total')) * (-1 if bill.move_type == 'in_refund' else 1)
        return self.currency_id.round(max(0, self._pz_billable_total() - total))

    def _pz_available(self, bill):
        # 只抵本单已过账预付款；其他常规草稿已占用的抵扣也要扣除。
        self.ensure_one()
        if self.pz_advance_ids.filtered(lambda m: m.state == 'draft'):
            raise UserError(_('Post or cancel the draft advance bill first.'))
        posted = self.pz_advance_ids.filtered(lambda m: m.state == 'posted')
        regular = (self.invoice_ids - self.pz_advance_ids - bill).filtered(lambda m: m.state != 'cancel')
        product = self._pz_advance_product()
        used = sum(l.price_total * (-1 if l.move_id.move_type == 'in_refund' else 1)
                   for l in regular.invoice_line_ids if l.product_id == product)
        return self.currency_id.round(max(0, sum(posted.mapped('amount_total')) + used))

    def _pz_advance_values(self, amount):
        # 预付与抵扣共用无税服务行，采购商品税额及原始单价保持不变。
        product = self._pz_advance_product()
        return {'product_id': product.id, 'name': product.name, 'quantity': 1,
                'account_id': self._pz_advance_account().id, 'price_unit': amount,
                'tax_ids': [Command.clear()]}


class PurchaseBillWizard(models.TransientModel):
    _name = 'pz.purchase.bill.wizard'
    _description = 'Purchase Bill Options'

    order_id = fields.Many2one('purchase.order', string='Purchase Order', required=True)
    currency_id = fields.Many2one(related='order_id.currency_id')
    method = fields.Selection([('regular', 'Regular Bill'), ('percent', 'Advance (Percentage)'),
                               ('fixed', 'Advance (Fixed Amount)')], string='Bill Method',
                              default='regular', required=True)
    percentage = fields.Float(string='Percentage of Order Total', digits=(16, 4))
    amount = fields.Monetary(string='Advance Amount')
    remaining = fields.Monetary(string='Available to Advance', compute='_compute_remaining')

    @api.depends('order_id', 'method')
    def _compute_remaining(self):
        # 仅在预付模式显示含税余额，常规开单不受币种检查影响。
        for wizard in self:
            wizard.remaining = wizard.order_id._pz_remaining() if wizard.order_id and wizard.method != 'regular' else 0

    def action_create(self):
        # 原生用户权限创建草稿，百分比按订单含税总额计算，超额不自动截断。
        self.ensure_one()
        order = self.order_id
        order._pz_lock_billing()
        order = order.with_company(order.company_id)
        if self.method == 'regular':
            return order.action_create_invoice()
        amount = order.amount_total * self.percentage / 100 if self.method == 'percent' else self.amount
        amount = order.currency_id.round(amount)
        if not 0 < amount <= order._pz_remaining():
            raise UserError(_('Enter a positive advance within the remaining order amount.'))
        vals = order._prepare_invoice()
        vals.update(move_type='in_invoice', pz_advance_order_id=order.id,
                    invoice_line_ids=[Command.create(order._pz_advance_values(amount))])
        bill = order.env['account.move'].with_context(default_move_type='in_invoice').create(vals)
        return order.action_view_invoice(bill)
