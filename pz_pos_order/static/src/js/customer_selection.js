/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { PartnerListScreen } from "@point_of_sale/app/screens/partner_list/partner_list";

patch(PartnerListScreen.prototype, {
    // POS 新建客户也默认安哥拉葡语，编辑已有客户时不覆盖其手工语言。
    createPartner() {
        super.createPartner();
        this.state.editModeProps.partner.lang = "pt_AO";
    },

    // 仅显示有效客户；默认客户置顶但不自动选中，搜索时仍尊重搜索结果。
    get partners() {
        const partners = super.partners.filter((partner) =>
            ["customer", "customer_supplier"].includes(partner.partner_type) &&
            (partner.vat || "").trim()
        );
        const defaultId = this.pos.config.pengzhan_client_final_id;
        if (!this.state.query?.trim()) {
            const customer = this.pos.db.get_partner_by_id(defaultId);
            if (customer && ["customer", "customer_supplier"].includes(customer.partner_type) &&
                (customer.vat || "").trim() && !partners.some((p) => p.id === defaultId)) {
                partners.unshift(customer);
            }
        }
        return partners.sort((a, b) => Number(b.id === defaultId) - Number(a.id === defaultId));
    },

    // 在线搜索使用客户专用接口，避免影响历史订单按 ID 补载原联系人。
    async getNewPartners() {
        let domain = [];
        if (this.state.query) {
            const fields = ["name", "parent_name", "phone_mobile_search", "email"];
            domain = [
                ...Array(fields.length - 1).fill("|"),
                ...fields.map((field) => [field, "ilike", this.state.query + "%"]),
            ];
        }
        return this.orm.silent.call("pos.session", "get_pos_customers_by_params", [
            [odoo.pos_session_id], { domain, limit: 30, offset: this.state.currentOffset },
        ]);
    },
});
