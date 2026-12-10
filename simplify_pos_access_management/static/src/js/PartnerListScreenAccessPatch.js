/** @odoo-module **/

import {patch} from "@web/core/utils/patch";
import {PartnerListScreen} from "@point_of_sale/app/screens/partner_list/partner_list";

const {onWillStart, onMounted, useState} = owl;
patch(PartnerListScreen.prototype, {
    // 初始化当前登录用户的界面权限限制。
    setup() {
        super.setup(...arguments);
        this.access = useState({
            isCreateAvailable: false,
            isSaveAvailable: false,
            show_salesperson_customers: false
        });
        onWillStart(async () => {
            // 权限绑定当前登录用户，不能用前端收银员身份替代服务端身份。
            var user_id = this.pos.user.id;
            const res = await this.env.services.orm.call(
                "pos.config",
                "get_unified_valid_user",
                [
                    this.pos.config.id,
                    user_id,
                    ["hide_create_customer", "hide_save_customer", "show_salesperson_customers"],
                ]
            );
            this.access.isCreateAvailable = Boolean(res.hide_create_customer);
            this.access.isSaveAvailable = Boolean(res.hide_save_customer);
            this.access.show_salesperson_customers = Boolean(res.show_salesperson_customers);
        });
    },
});
