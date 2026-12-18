from odoo import models


class Picking(models.Model):
    _inherit = 'stock.picking'

    def action_detailed_operations(self):
        # 仅调拨审核按阶段开放发出和接收货位，其余详细操作沿用标准库位。
        action = super().action_detailed_operations()
        action['context'].update(
            pz_source_choice=self.pz_stage == 'dispatch' and self.pz_can_approve,
            pz_fixed_lines=bool(self.pz_stage),
            pz_receive_choice=bool(self.pz_dispatch_id and self.pz_stage == 'receive' and self.pz_can_approve),
        )
        return action
