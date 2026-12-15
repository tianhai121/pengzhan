/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/store/pos_store";
import { ProductInfoPopup } from "@point_of_sale/app/screens/product_screen/product_info_popup/product_info_popup";

patch(PosStore.prototype, {
    // 未加载成本时只取商品信息，跳过原生的成本和订单毛利格式化。
    async getProductInfo(product, quantity) {
        if (product.standard_price !== undefined) {
            return super.getProductInfo(...arguments);
        }
        const productInfo = await this.orm.call("product.product", "get_product_info_pos", [
            [product.id],
            product.get_price(this.get_order().pricelist, quantity),
            quantity,
            this.config.id,
        ]);
        return { productInfo };
    },
});

patch(ProductInfoPopup.prototype, {
    // 成本未由服务器授权加载时，不展示由缺失成本计算出的金额。
    _hasMarginsCostsAccessRights() {
        return this.props.product.standard_price !== undefined && super._hasMarginsCostsAccessRights();
    },
});
