/** @odoo-module **/

import {patch} from "@web/core/utils/patch";
import {TicketScreen} from "@point_of_sale/app/screens/ticket_screen/ticket_screen";

const {onWillStart, useState} = owl;

patch(TicketScreen.prototype, {
    // 初始化当前登录用户的界面权限限制。
    setup() {
        super.setup();
        this.access = useState({
            isDeleteAvailable: false,
            isFilterShown: false,
            isNewAvailable: false,
            show_salesperson_orders: false,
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
                    [
                        "hide_delete_order",
                        "only_show_active_order",
                        "show_salesperson_orders"
                    ],
                ]
            );
            this.access.isDeleteAvailable = Boolean(res.hide_delete_order);
            this.access.isFilterShown = Boolean(res.only_show_active_order);
            this.access.show_salesperson_orders = Boolean(res.show_salesperson_orders);
        });
    },

    shouldHideDeleteButton(order) {
        const res = super.shouldHideDeleteButton(...arguments);
        return !this.access.isDeleteAvailable || res;
    },

    getSearchBarConfig() {
        const res = super.getSearchBarConfig(...arguments);
        res.filter.show = this.access.isFilterShown;
        return res;
    },
});
