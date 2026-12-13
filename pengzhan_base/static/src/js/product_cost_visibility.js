/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { ProductInfoPopup } from "@point_of_sale/app/screens/product_screen/product_info_popup/product_info_popup";

patch(ProductInfoPopup.prototype, {
    // 成本未由服务器授权加载时，不展示由缺失成本计算出的金额。
    _hasMarginsCostsAccessRights() {
        return this.props.product.standard_price !== undefined && super._hasMarginsCostsAccessRights();
    },
});
