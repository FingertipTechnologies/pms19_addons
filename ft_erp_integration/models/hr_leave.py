from odoo import _, api, models
from odoo.exceptions import UserError


class HrLeave(models.Model):
    _inherit = 'hr.leave'

    @api.model_create_multi
    def create(self, vals_list):
        """Leave counts in the ERP only: one kept here would never reach it."""
        if not self.env.su:
            raise UserError(_('Apply under Time Off > My Time > My Leave. That request goes to the ERP.'))
        return super().create(vals_list)
