/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { PivotModel } from "@web/views/pivot/pivot_model";

patch(PivotModel.prototype, {
    // 账龄动作固定请求剩余价值，字段权限过滤后只加载可用度量。
    load(searchParams) {
        const { resModel, fields } = this.metaData;
        const { context } = searchParams;
        const measures = context.pivot_measures;
        if (resModel === "stock.valuation.layer" && !fields.remaining_value &&
            Array.isArray(measures) && measures.includes("remaining_value")) {
            const visible = measures.filter((name) => name !== "remaining_value");
            return super.load({
                ...searchParams,
                context: { ...context, pivot_measures: visible.length ? visible : ["remaining_qty"] },
            });
        }
        return super.load(searchParams);
    },
});
