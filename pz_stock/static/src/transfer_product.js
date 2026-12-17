/** @odoo-module **/

import { Component, xml } from "@odoo/owl";
import { Domain } from "@web/core/domain";
import { registry } from "@web/core/registry";
import { Many2OneField, many2OneField } from "@web/views/fields/many2one/many2one_field";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

// 只读文本使用浏览器原生选区，阻止行编辑或明细弹窗抢走编码选区。
class TransferCode extends Component {
    static props = standardFieldProps;
    static template = xml`
        <span class="user-select-all d-block" t-on-click.stop="" t-esc="props.record.data[props.name] || ''"/>
    `;
}

registry.category("fields").add("pz_transfer_code", {
    component: TransferCode,
    supportedTypes: ["char"],
});

class TransferProduct extends Many2OneField {
    // 列表只读时保持普通文本，编辑时沿用原生产品搜索和选择。
    static template = xml`
        <span t-if="props.readonly" t-esc="displayName"/>
        <t t-else="" t-call="web.Many2OneField"/>
    `;

    // 作业行读取表头，独立的详细操作列表使用打开时传入的作业类型，新增行也能筛选。
    getDomain() {
        const domain = super.getDomain();
        const { record } = this.props;
        const pickingCode = record.evalContext.parent?.picking_type_code ?? record.context.picking_code;
        if (pickingCode !== "internal") {
            return domain;
        }
        return Domain.and([domain, [["type", "=", "product"]]]).toList();
    }

    // 所有作业明细均单列编码，只移除本产品的编码前缀，保留名称原有的方括号和规格。
    get displayName() {
        const name = super.displayName;
        const { pz_product_code: code } = this.props.record.data;
        const prefix = `[${code}] `;
        return code && name.startsWith(prefix) ? name.slice(prefix.length) : name;
    }
}

registry.category("fields").add("pz_transfer_product", {
    ...many2OneField,
    component: TransferProduct,
});
