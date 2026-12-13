/** @odoo-module **/

import { Message } from "@mail/core/common/message";
import { patch } from "@web/core/utils/patch";

patch(Message.prototype, {
    // 业务单据回复会通知外部联系人；讨论频道的内部回复继续保留。
    get canReplyTo() {
        return this.props.thread?.model === "discuss.channel" && super.canReplyTo;
    },
});
