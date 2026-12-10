/** @odoo-module **/

import {patch} from "@web/core/utils/patch";

const HeaderButton = require("point_of_sale.HeaderButton");

const {onWillStart, useState} = owl;

patch(HeaderButton.prototype, {
    setup() {
        super.setup(...arguments);
        this.state = useState({isCloseAvailable: false});
        onWillStart(async () => {
            var user_id = this.pos.cashier ? this.pos.cashier.user_id : this.pos.user.id;
            const res = await this.env.services.rpc({
                model: "pos.config",
                method: "get_unified_valid_user",
                args: [this.pos.config.id, user_id, ["hide_close"]],
            });
            this.state.isCloseAvailable = Boolean(res.hide_close);
        });
    },
});
