/** @odoo-module **/

import { ProductCard } from "@point_of_sale/app/generic_components/product_card/product_card";
import { patch } from "@web/core/utils/patch";

// 选品列表传入内部编码，其他复用卡片的界面仍可省略。
patch(ProductCard, {
    props: {
        ...ProductCard.props,
        internalReference: { type: String, optional: true },
    },
});
