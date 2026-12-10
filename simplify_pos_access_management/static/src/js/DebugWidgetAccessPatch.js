/** @odoo-module **/

import {patch} from "@web/core/utils/patch";
import {DebugWidget} from "@point_of_sale/app/debug/debug_widget";

const {onWillStart, useState} = owl;

patch(DebugWidget.prototype, {
    // 初始化当前登录用户的界面权限限制。
    setup() {
        super.setup(...arguments);
        this.access = useState({debugWidgetIsShown: false});
        onWillStart(async () => {
            // 权限绑定当前登录用户，不能用前端收银员身份替代服务端身份。
            var user_id = this.pos.user.id;
            const res = await this.env.services.orm.call(
                "pos.config",
                "get_unified_valid_user",
                [this.pos.config.id, user_id, ["hide_debug_window"]]
            );
            this.access.debugWidgetIsShown = Boolean(res.hide_debug_window);
            this.state.isShown = this.access.debugWidgetIsShown && this.state.isShown;
        });
    },
});
