/** @odoo-module **/

import { onWillStart } from "@odoo/owl";
import { CashMovePopup } from "@point_of_sale/app/navbar/cash_move_popup/cash_move_popup";
import { CashMoveReceipt } from "@point_of_sale/app/navbar/cash_move_popup/cash_move_receipt/cash_move_receipt";
import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { parseFloat } from "@web/views/fields/parsers";

patch(CashMovePopup.prototype, {
    // 打开时按交班口径取当前会话预计现金，避免异步响应覆盖手工输入。
    setup() {
        super.setup(...arguments);
        onWillStart(async () => {
            const info = await this.pos.getClosePosInfo();
            const balance = info.default_cash_details?.amount;
            this.cashBalance = Number.isFinite(balance) ? this.env.utils.roundCurrency(balance) : 0;
            this.cashOutDefault = this.cashBalance > 0
                ? this.env.utils.formatCurrency(this.cashBalance, false)
                : "";
            this.state.amount = this.cashOutDefault;
        });
    },

    // 存入不沿用支出金额，重复点击同一方向时保留手工修改。
    onClickButton(type) {
        const changed = type !== this.state.type;
        super.onClickButton(...arguments);
        if (changed) {
            this.state.amount = type === "out" ? this.cashOutDefault : "";
        }
    },

    // 点击和回车共用金额校验；流水、钱箱日志和小票使用同一收支名称。
    async confirm() {
        const raw = this.state.amount;
        const amount = raw && this.env.utils.isValidFloat(raw) ? parseFloat(raw) : NaN;
        if (!Number.isFinite(amount) || amount <= 0 || this.env.utils.floatIsZero(amount)) {
            this.notification.add(_t("Enter a positive cash amount."), 3000);
            return;
        }
        if (this.state.type === "out" && this.env.utils.roundCurrency(amount) > this.cashBalance) {
            this.notification.add(_t("Cash out cannot exceed the available cash balance."), 3000);
            return;
        }
        // 原生 confirm 将 in/out 直接拼入提示，保留其记账、日志、打印顺序及 setup 的防重锁。
        const type = this.state.type;
        const translatedType = type === "in" ? _t("Cash deposit") : _t("Cash withdrawal");
        const formattedAmount = this.env.utils.formatCurrency(amount);
        const reason = this.state.reason.trim();
        await this.orm.call("pos.session", "try_cash_in_out", [
            [this.pos.pos_session.id], type, amount, reason, { formattedAmount, translatedType },
        ]);
        await this.pos.logEmployeeMessage(
            `${translatedType} - ${_t("Amount")}: ${formattedAmount}`,
            "CASH_DRAWER_ACTION"
        );
        await this.printer.print(CashMoveReceipt, {
            reason,
            translatedType,
            formattedAmount,
            headerData: this.pos.getReceiptHeaderData(),
            date: new Date().toLocaleString(),
        });
        this.props.close();
        this.notification.add(
            type === "in"
                ? _t("Cash deposit successful. Amount: %s", formattedAmount)
                : _t("Cash withdrawal successful. Amount: %s", formattedAmount),
            3000
        );
    },
});
