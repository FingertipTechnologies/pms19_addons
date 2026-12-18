from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    ft_erp_url = fields.Char(string='ERP Address', config_parameter='ft_erp_integration.url')
    ft_erp_token = fields.Char(string='ERP API Token', config_parameter='ft_erp_integration.token', groups='base.group_system')
