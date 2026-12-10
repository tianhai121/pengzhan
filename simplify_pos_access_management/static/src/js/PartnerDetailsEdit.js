/** @odoo-module **/

import {patch} from "@web/core/utils/patch";
import {PartnerDetailsEdit} from "@point_of_sale/app/screens/partner_list/partner_editor/partner_editor";

const {useState} = owl;

patch(PartnerDetailsEdit.prototype, {
    setup() {
        super.setup(...arguments);
        const partner = this.props.partner;
        var user_id = this.pos.cashier ? this.pos.cashier.user_id : this.pos.user.id;
        this.changes.user_id = user_id;
    }
});
    
