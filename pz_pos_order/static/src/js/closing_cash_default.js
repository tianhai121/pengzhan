/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { onWillDestroy } from "@odoo/owl";
import { useBus } from "@web/core/utils/hooks";
import { PosStore } from "@point_of_sale/app/store/pos_store";
import { ClosePosPopup } from "@point_of_sale/app/navbar/closing_popup/closing_popup";

patch(PosStore.prototype, {
    // 原生跳转发起后立即返回，通知交班窗口在页面卸载前继续防重。
    redirectToBackend() {
        const result = super.redirectToBackend(...arguments);
        this.env.bus.trigger("pz-pos-returning-to-backend");
        return result;
    },
});

patch(ClosePosPopup.prototype, {
    // 仅锁定当前交班窗口，覆盖成功和异常后按原生流程返回后台的情况。
    setup() {
        super.setup(...arguments);
        useBus(this.env.bus, "pz-pos-returning-to-backend", () => {
            if (this.state.handoverBusy) {
                this.state.handoverReturning = true;
            }
        });
        onWillDestroy(() => clearTimeout(this.handoverTimer));
    },

    // 键盘确认与按钮使用相同的金额校验和忙碌状态。
    canConfirm() {
        return !this.state.handoverBusy && !this.state.generatingDailySales && super.canConfirm();
    },

    // 保留差异确认和原生异步锁，避免回车绕过禁用的确认按钮。
    async confirm() {
        if (this.canConfirm()) {
            return super.confirm(...arguments);
        }
    },

    // 同时阻止丢弃按钮和 Esc 关闭正在提交的窗口。
    canCancel() {
        return !this.state.handoverBusy && super.canCancel();
    },

    // 差异确认通过后才开始计时；同步失败或可重试错误时恢复输入。
    async closeSession() {
        if (this.state.handoverBusy) {
            return;
        }
        this.state.handoverBusy = true;
        this.handoverTimer = setTimeout(() => {
            this.state.handoverSlow = true;
        }, 3000);
        try {
            return await super.closeSession(...arguments);
        } finally {
            clearTimeout(this.handoverTimer);
            this.state.handoverSlow = false;
            this.state.handoverBusy = Boolean(this.state.handoverReturning);
        }
    },

    // 下载期间只接受第一次点击，成功或失败后均允许再次生成最新报表。
    async downloadSalesReport() {
        if (this.state.generatingDailySales || this.state.handoverBusy) {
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
