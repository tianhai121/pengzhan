/** @odoo-module **/

import {patch} from "@web/core/utils/patch";
import {Navbar} from "@point_of_sale/app/navbar/navbar";

const {onWillStart, useState} = owl;

patch(Navbar.prototype, {
    // 初始化当前登录用户的界面权限限制。
    setup() {
        super.setup(...arguments);
        this.access = useState({
            isCashInAvailable: false,
            isCloseAvailable: false,
            isDebugAvailable: false,
            isBackendAvailable: false,
        });
        onWillStart(async () => {
            // 权限绑定当前登录用户，不能用前端收银员身份替代服务端身份。
            var user_id = this.pos.user.id;
            const res = await this.env.services.orm.call(
                "pos.config",
                "get_unified_valid_user",
                [this.pos.config.id, user_id, ["hide_cash_in", "hide_close", "hide_debug_window", "hide_backend_pos"]]
            );
            this.access.isCashInAvailable = Boolean(res.hide_cash_in);
            this.access.isCloseAvailable = Boolean(res.hide_close);
            this.access.isDebugAvailable = Boolean(res.hide_debug_window);
            this.access.isBackendAvailable = Boolean(res.hide_backend_pos);
        });
    },

    get showCashMoveButton() {
        const res = super.showCashMoveButton;
        return res && this.access.isCashInAvailable;
    },
});
