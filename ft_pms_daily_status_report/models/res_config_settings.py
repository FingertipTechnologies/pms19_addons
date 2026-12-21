from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    daily_report_email_from = fields.Char(
        related='company_id.daily_report_email_from', readonly=False)
    daily_report_send_hour = fields.Float(
        related='company_id.daily_report_send_hour', readonly=False)
    daily_report_milestone_upcoming_days = fields.Integer(
        string='Upcoming Payment Milestones (Days)',
        default=30,
        config_parameter='ft_pms_daily_status_report.milestone_upcoming_days',
    )
