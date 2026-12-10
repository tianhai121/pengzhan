/** @odoo-module **/

import {patch} from "@web/core/utils/patch";
import {Numpad} from "@point_of_sale/app/generic_components/numpad/numpad";
import {usePos} from "@point_of_sale/app/store/pos_hook";

const {onWillStart, useEffect, useState} = owl;

patch(Numpad.prototype, {
    // 初始化当前登录用户的界面权限限制。
    setup() {
        super.setup(...arguments);
        this.pos = usePos();
        this.state = useState({
            isNumpadAvailable: false,
        });

        onWillStart(async () => {
            // 权限绑定当前登录用户，不能用前端收银员身份替代服务端身份。
            var user_id = this.pos.user.id;
            const res = await await this.env.services.orm.call(
                "pos.config",
                "get_unified_valid_user",
                [this.pos.config.id, user_id, ["hide_numpad"]]
            );
            this.state.isNumpadAvailable = Boolean(res.hide_numpad);
        });
    },
});
