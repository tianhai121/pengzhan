import math
import unicodedata

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare, format_date, formatLang


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    def _delivery_line(self, product, uom, quantity, unit_price=None, amount=None, remark=''):
        # 统一报表行数据；未知价格保留 None，与免费商品的零金额区分。
        return {'code': product.default_code or '', 'name': product.name,
                'uom': uom.name, 'quantity': quantity, 'unit_price': unit_price,
                'amount': amount, 'remark': remark}

    def _get_sale_delivery_lines(self, moves, currency):
        # 销售行先应用折扣及税项，再换算出库单位；金额仅按本次已完成数量计税。
        lines = []
        for move in moves:
            sale = move.sale_line_id
            if not sale or sale.product_id != move.product_id:
                lines.append(self._delivery_line(move.product_id, move.product_uom,
                                                move.quantity, remark=_('No sale price')))
                continue
            price = sale.price_unit * (1 - sale.discount / 100)
            quantity = move.product_uom._compute_quantity(move.quantity, sale.product_uom, round=False)
            taxes = sale.tax_id.with_company(self.company_id)
            unit = taxes.with_context(round=False).compute_all(
                price, currency, 1, product=sale.product_id, partner=sale.order_id.partner_id)['total_included']
            unit = sale.product_uom._compute_price(unit, move.product_uom)
            amount = taxes.compute_all(price, currency, quantity,
                                      product=sale.product_id, partner=sale.order_id.partner_id)['total_included']
            lines.append(self._delivery_line(move.product_id, move.product_uom,
                                            move.quantity, unit, currency.round(amount)))
        return lines

    def _get_pos_delivery_lines(self, moves, currency):
        # POS 库存按商品合并，完整出库时还原原销售明细价格；部分出库多价格不猜测分配。
        lines = []
        for product in moves.product_id:
            product_moves = moves.filtered(lambda move: move.product_id == product)
            quantity = sum(move.product_uom._compute_quantity(
                move.quantity, product.uom_id, round=False) for move in product_moves)
            sold = self.pos_order_id.lines.filtered(lambda line: line.product_id == product and line.qty > 0)
            sold_quantity = sum(sold.mapped('qty'))
            if sold and not float_compare(quantity, sold_quantity, precision_rounding=product.uom_id.rounding):
                for line in sold.sorted('id'):
                    lines.append(self._delivery_line(product, product.uom_id, line.qty,
                                                    line.price_subtotal_incl / line.qty,
                                                    currency.round(line.price_subtotal_incl)))
            elif sold and all(abs(line.price_subtotal_incl / line.qty -
                                  sold[0].price_subtotal_incl / sold[0].qty) < 1e-8 for line in sold):
                unit = sold[0].price_subtotal_incl / sold[0].qty
                lines.append(self._delivery_line(product, product.uom_id, quantity,
                                                unit, currency.round(unit * quantity)))
            else:
                remark = _('Ambiguous POS price') if sold else _('No sale price')
                lines.append(self._delivery_line(product, product.uom_id, quantity, remark=remark))
        return lines

    def _delivery_amount_words(self, amount, currency):
        # 原生中文金额会回退英语；此处仅为报表补充中文大写，其他语言继续使用原生转换。
        if not (self.env.lang or '').startswith('zh'):
            return currency.amount_to_text(amount)

        def chinese_integer(number):
            # 按亿、万及四位组递归补零，不把宽扎小数称作人民币的角。
            if not number:
                return '零'
            for base, suffix in ((100000000, '亿'), (10000, '万')):
                if number >= base:
                    high, low = divmod(number, base)
                    return (chinese_integer(high) + suffix +
                            ('零' if low and low < base // 10 else '') +
                            (chinese_integer(low) if low else ''))
            output, zero = '', False
            for digit, suffix in zip(f'{number:04d}', ('仟', '佰', '拾', '')):
                if digit != '0':
                    output += ('零' if zero else '') + '零壹贰叁肆伍陆柒捌玖'[int(digit)] + suffix
                    zero = False
                elif output:
                    zero = True
            return output

        parts = f'{abs(currency.round(amount)):.{currency.decimal_places}f}'.split('.')
        name = _('Kwanzas') if currency.name == 'AOA' else currency.name
        words = (_('Negative') if amount < 0 else '') + chinese_integer(int(parts[0])) + name
        fraction = int(parts[1]) if len(parts) > 1 else 0
        if fraction:
            # 非两位小数币种保留完整小数读法，避免错误地将其当成百分币。
            words += (chinese_integer(fraction) + _('Cents') if currency.decimal_places == 2
                      else _('Point') + ''.join('零壹贰叁肆伍陆柒捌玖'[int(d)] for d in parts[1]))
        else:
            words += _('Only')
        return words

    def _get_delivery_note_values(self):
        # 只读取已完成移动；文案使用报表传入的打印用户语言，时间使用当前用户时区。
        self.ensure_one()
        if self.picking_type_code != 'outgoing' or self.state != 'done':
            raise UserError(_('This delivery note requires a completed outgoing transfer.'))
        moves = self.move_ids.filtered(lambda move: move.state == 'done' and move.quantity > 0)
        currency = (self.pos_order_id.currency_id or self.sale_id.currency_id or self.company_id.currency_id)
        raw = (self._get_pos_delivery_lines(moves, currency) if self.pos_order_id
               else self._get_sale_delivery_lines(moves, currency))
        known = all(line['amount'] is not None for line in raw)
        total = currency.round(sum(line['amount'] for line in raw)) if known else None
        pages, page, used = [], [], 0
        for number, row in enumerate(raw, 1):
            row['number'] = number
            # 单元格按中英文显示宽度估算，每行文字预留一个标准行高，避免长名称挤出签字栏。
            units = max(1, *(math.ceil(sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1
                                          for c in row[key]) / capacity)
                             for key, capacity in (('name', 24), ('code', 12), ('remark', 14))))
            if page and used + units > 12:
                pages.append(page)
                page, used = [], 0
            row = dict(row, units=units)
            row['quantity'] = formatLang(self.env, row['quantity'], dp='Product Unit of Measure')
            row['unit_price'] = formatLang(self.env, row['unit_price'], digits=currency.decimal_places) if row['unit_price'] is not None else ''
            row['amount'] = formatLang(self.env, row['amount'], digits=currency.decimal_places) if row['amount'] is not None else ''
            page.append(row)
            used += units
        pages.append(page)
        partner = self.partner_id or self.pos_order_id.partner_id or self.sale_id.partner_id
        now = fields.Datetime.context_timestamp(self, fields.Datetime.now())
        return {
            'title': _('Tengfei Building Materials and Cables'),
            'pages': pages, 'warehouse': self.picking_type_id.warehouse_id.name or '',
            'customer': partner.name or '', 'phone': partner.mobile or partner.phone or '',
            'address': partner._display_address(without_company=True).strip() if partner else '',
            'order': self.pos_order_id.name or self.sale_id.name or self.origin or '',
            'delivery_date': format_date(self.env, fields.Datetime.context_timestamp(self, self.date_done).date()),
            'print_time': now.strftime('%Y-%m-%d %H:%M:%S'), 'currency': currency.name,
            'total': currency.format(total) if known else '—',
            'words': self._delivery_amount_words(total, currency) if known else '—',
        }
