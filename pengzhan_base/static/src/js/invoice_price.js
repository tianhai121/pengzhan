/** @odoo-module **/

import { registry } from "@web/core/registry";
import { FloatField, floatField } from "@web/views/fields/float/float_field";

class InvoicePrice extends FloatField {
    // 发票和账单共用视图。历史带小数的售价及预收款仍展示实际金额。
    get digits() {
        const type = this.props.record.model.root.data.move_type;
        if (type === "out_invoice" || type === "out_refund") {
            return [16, Number.isInteger(this.value) ? 0 : 2];
        }
        return super.digits;
    }
}

registry.category("fields").add("pz_invoice_price", { ...floatField, component: InvoicePrice });
