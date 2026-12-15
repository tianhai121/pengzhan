/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { ClosePosPopup } from "@point_of_sale/app/navbar/closing_popup/closing_popup";

patch(ClosePosPopup.prototype, {
    // 下载期间只接受第一次点击，成功或失败后均允许再次生成最新报表。
    async downloadSalesReport() {
        if (this.state.generatingDailySales) {
            return;
        }
        this.state.generatingDailySales = true;
        try {
            return await super.downloadSalesReport(...arguments);
        } finally {
            this.state.generatingDailySales = false;
        }
    },

    // 现金盘点初始填入预计金额；保留原有手工修改、差异计算及关账检查。
    getInitialState() {
        const state = super.getInitialState();
        if (this.pos.config.cash_control) {
            const cash = this.props.default_cash_details;
            state.payments[cash.id].counted = this.env.utils.formatCurrency(cash.amount, false);
        }
        return state;
    },
});
