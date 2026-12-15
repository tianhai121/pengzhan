/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { useState } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";
import { ErrorPopup } from "@point_of_sale/app/errors/popups/error_popup";
import { ReceiptScreen } from "@point_of_sale/app/screens/receipt_screen/receipt_screen";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { PosStore } from "@point_of_sale/app/store/pos_store";

patch(PosStore.prototype, {
    // 仅调整本次 POS 前端配置，付款后保留完成页并等待手动选择单据，不改后台配置。
    _loadPoSConfig() {
        super._loadPoSConfig(...arguments);
        this.config.iface_print_auto = false;
        this.config.iface_print_skip_screen = false;
    },
});

patch(PaymentScreen.prototype, {
    // 发票仍由原生付款流程生成，但下载改由完成页按钮触发。
    shouldDownloadInvoice() {
        return false;
    },
});

patch(ReceiptScreen.prototype, {
    // 完成页增加手动单据打印状态，保留原生付款和新订单流程。
    setup() {
        super.setup();
        this.deliveryDocuments = useState({ busy: false });
        this.deliveryReport = useService("report");
        this.deliveryPopup = useService("popup");
    },

    // 仅查询已同步订单的已有出库单或发票；离线、尚未出库或未开票时提示，不自动创建。
    async printDeliveryDocument(kind) {
        if (this.deliveryDocuments.busy) {
            return;
        }
        const order = this.currentOrder;
        const id = order.server_id || order.backendId ||
            this.pos.validated_orders_name_server_id_map[order.name];
        if (!id) {
            return this.deliveryPopup.add(ErrorPopup, {
                title: _t("Order Not Synced"),
                body: _t("Sync this order before printing delivery notes or invoices."),
            });
        }
        this.deliveryDocuments.busy = true;
        try {
            const documents = await this.orm.call("pos.order", "get_receipt_document_ids", [[id]]);
            const ids = kind === "delivery" ? documents.delivery_ids :
                (documents.invoice_id ? [documents.invoice_id] : []);
            if (!ids.length) {
                return await this.deliveryPopup.add(ErrorPopup, {
                    title: _t("Document Not Available"),
                    body: kind === "delivery" ? _t("No completed delivery is linked to this order.") :
                        _t("No invoice has been generated for this order."),
                });
            }
            await this.deliveryReport.doAction(kind === "delivery" ?
                "stock.action_report_delivery" : "account.account_invoices", ids);
        } finally {
            this.deliveryDocuments.busy = false;
        }
    },
});
