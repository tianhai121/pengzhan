/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { Order } from "@point_of_sale/app/store/models";

patch(Order.prototype, {
    // 新订单及恢复的未完成订单默认开票，不改变历史已完成订单的开票状态。
    setup(defaultObj, options) {
        super.setup(...arguments);
        if (!this.finalized && !["paid", "done", "invoiced", "cancel"].includes(options?.json?.state)) {
            this.to_invoice = true;
        }
    },

    // 离线草稿恢复时也启用开票，保留已完成订单的原始状态。
    init_from_JSON(json) {
        super.init_from_JSON(...arguments);
        if (!this.finalized && !["paid", "done", "invoiced", "cancel"].includes(json.state)) {
            this.to_invoice = true;
        }
    },

    // 禁止收银订单取消开票；沿用原生可编辑性校验和变更通知。
    set_to_invoice() {
        return super.set_to_invoice(true);
    },
});
