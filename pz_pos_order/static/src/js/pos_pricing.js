/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { roundDecimals } from "@web/core/utils/numbers";
import { parseFloat as parseAmount } from "@web/views/fields/parsers";
import { ErrorPopup } from "@point_of_sale/app/errors/popups/error_popup";
import { PosStore } from "@point_of_sale/app/store/pos_store";
import { Order, Orderline, Product } from "@point_of_sale/app/store/models";
import { formatCurrency } from "@web/core/currency";
import { ProductScreen } from "@point_of_sale/app/screens/product_screen/product_screen";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";

// 仅校验销售折扣；原单退款由服务端核对原价和原折扣。
function discountError(line, discount) {
    const product = line.get_product();
    const limit = line.pos.config.manual_discount ? product.pos_max_discount || 0 : 0;
    if (!Number.isFinite(discount) || discount < 0 || discount > limit) {
        return _t("%s: maximum POS discount is %s.", product.display_name, limit + "%");
    }
}

// 在进入收款和最终确认时检查离线恢复、报价导入等非数字键盘路径。
function pricingError(order) {
    const pos = order.pos;
    if (order.pricelist?.id !== pos.default_pricelist?.id) {
        return _t("Use the default POS pricelist.");
    }
    for (const line of order.get_orderlines()) {
        if (line.refunded_orderline_id) {
            continue;
        }
        const error = discountError(line, line.get_discount());
        if (error) {
            return error;
        }
        const product = line.get_product();
        const price = product.get_price(pos.default_pricelist, line.get_quantity(), line.get_price_extra());
        const expected = line.compute_fixed_price(price);
        if (line.get_unit_price() !== expected) {
            return _t("The POS unit price for %s must match the system price.", product.display_name);
        }
    }
}

// 使用原生弹窗，保留订单当前有效值。
function warn(pos, body) {
    return pos.popup.add(ErrorPopup, { title: _t("POS pricing"), body });
}

patch(PosStore.prototype, {
    // 所有收银角色统一锁定手动单价。
    cashierHasPriceControlRights() {
        return false;
    },

    // 在原生折扣截断之前检查键盘和折扣条码，拒绝后清空数字缓冲。
    async setDiscountFromUI(line, value) {
        const input = value === "remove" || value === "-" ? "0" : value;
        const discount = typeof input === "number" ? input : parseAmount(input || "0");
        const error = line.refunded_orderline_id
            ? _t("Refunds must match the original sale price and discount.")
            : discountError(line, discount);
        if (error) {
            this.numberBuffer.reset();
            return warn(this, error);
        }
        return super.setDiscountFromUI(line, discount);
    },
});

patch(ProductScreen.prototype, {
    // 阻止快捷键或其他界面逻辑进入价格输入模式。
    onNumpadClick(key) {
        if (key !== "price") {
            return super.onNumpadClick(...arguments);
        }
    },

    // 防止从其他界面返回后仍处于改价模式。
    _setValue(value) {
        if (this.pos.numpadMode !== "price") {
            return super._setValue(...arguments);
        }
    },

    // 带价条码只按商品码查货，仍使用系统定价。
    async _barcodeProductAction(code) {
        return super._barcodeProductAction(code.type === "price" ? { ...code, type: "product" } : code);
    },
});

// 只汇总普通销售，保留退货、报价来源、批次序列号和组合商品的逐行关系。
function isSimpleSale(line) {
    return line.get_quantity() > 0 && line.price_type === "original" &&
        line.product.tracking === "none" && !line.product.combo_ids?.length &&
        !line.isPartOfCombo() && !line.refunded_orderline_id && !line.sale_order_origin_id &&
        !line.sale_order_line_id && !line.skipChange && !line.custom_attribute_value_ids?.length;
}

// 商品内部编码在鹏展库中唯一；缺码时用数字 ID，避免空编码互相匹配。
function saleKey(line) {
    return line.product.default_code || line.product.id;
}

// 同编码不受名称、单位合并开关或原行备注影响，保留交易的计价和配置边界。
function sameSale(a, b) {
    return saleKey(a) === saleKey(b) && isSimpleSale(a) && isSimpleSale(b) &&
        a.get_unit_price() === b.get_unit_price() && a.get_price_extra() === b.get_price_extra() &&
        JSON.stringify(a.attribute_value_ids || []) === JSON.stringify(b.attribute_value_ids || []) &&
        JSON.stringify(a.tax_ids || a.product.taxes_id) === JSON.stringify(b.tax_ids || b.product.taxes_id);
}

// 整理旧草稿时保留每条非空备注，避免重复追加相同内容。
function combineNotes(first, second) {
    return [...new Set([first, second].filter(Boolean))].join("\n");
}

patch(Product.prototype, {
    // 商品卡片的整数售价不补零，称重商品保留计量单位。
    getFormattedUnitPrice() {
        const price = this.get_display_price();
        if (!Number.isInteger(price)) {
            return super.getFormattedUnitPrice();
        }
        const value = formatCurrency(price, this.pos.currency.id, { digits: [16, 0] });
        return this.to_weight ? `${value}/${this.get_unit().name}` : value;
    },
});

patch(Orderline.prototype, {
    // 财政位置转换后按整数售价收款，原单退货保持原价。
    compute_fixed_price(price) {
        const fixed = super.compute_fixed_price(price);
        return this.refunded_orderline_id ? fixed : roundDecimals(fixed, 0);
    },

    // 仅去掉整数单价末尾的零，折后单价及行合计仍按币种显示。
    getDisplayData() {
        const data = super.getDisplayData();
        const price = this.get_unit_display_price();
        if (Number.isInteger(price)) {
            data.unitPrice = formatCurrency(price, this.pos.currency.id, { digits: [16, 0] });
        }
        return data;
    },

    // 原生 merge 只累加数量，后续折扣不覆盖首行，即使首行折扣为零。
    can_be_merged_with(line) {
        return sameSale(this, line);
    },
});

patch(Order.prototype, {
    // 本机未付款草稿按原顺序汇总，全部数量沿用同编码首行的折扣。
    setup(defaultObj, options) {
        super.setup(...arguments);
        const json = options?.json;
        if (!json || this.server_id || this.locked || this.finalized || this.paymentlines.length ||
            json.amount_paid || (json.state && json.state !== "draft")) {
            return;
        }
        const groups = new Map();
        for (const line of [...this.orderlines]) {
            if (!isSimpleSale(line)) {
                continue;
            }
            const key = saleKey(line);
            const matches = groups.get(key) || [];
            const target = matches.find((other) => sameSale(other, line));
            if (target) {
                target.set_quantity(target.get_quantity() + line.get_quantity(), true);
                target.set_customer_note(combineNotes(target.get_customer_note(), line.get_customer_note()));
                target.setNote(combineNotes(target.getNote(), line.getNote()));
                this.removeOrderline(line);
            } else {
                matches.push(line);
                groups.set(key, matches);
            }
        }
    },

    // 数量、重量和折扣条码默认强制拆行，普通正数销售统一参与合并。
    async add_product(product, options) {
        if (options?.merge === false && (options.quantity ?? 1) > 0 &&
            (options.quantity !== undefined || options.discount !== undefined) &&
            options.price === undefined && !options.refunded_orderline_id && !options.extras &&
            !options.draftPackLotLines && product.tracking === "none") {
            return super.add_product(product, { ...options, merge: true });
        }
        return super.add_product(...arguments);
    },

    // 沿用原生重算及财政位置处理，客户专属价格表不能覆盖门店默认值。
    set_pricelist() {
        return super.set_pricelist(this.pos.default_pricelist);
    },

    // 进入付款页前阻止过期定价。
    async pay() {
        const error = pricingError(this);
        if (error) {
            return warn(this.pos, error);
        }
        return super.pay(...arguments);
    },
});

patch(PaymentScreen.prototype, {
    // 收款单锁定前在线检查库存，失败时保留可修改的订单。
    async _isOrderValid() {
        const error = pricingError(this.currentOrder);
        if (error) {
            await warn(this.pos, error);
            return false;
        }
        if (!(await super._isOrderValid(...arguments))) {
            return false;
        }
        const items = this.currentOrder.get_orderlines()
            .filter((line) => line.get_quantity() > 0)
            .map((line) => [line.get_product().id, line.get_quantity()]);
        if (items.length) {
            await this.orm.call("pos.session", "check_sale_stock", [[this.pos.pos_session.id], items]);
        }
        return true;
    },
});
