from odoo import models, fields


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    ft_default_task_time_limit = fields.Float(
        string='Time Limit (Hours)',
        config_parameter='ft_task_hours_tracker.default_time_limit',
        help='Default maximum hours allowed per task across all projects. Set to 0 to disable.',
    )
    ft_timesheet_cutoff_days = fields.Selection(
        [
            ('0', 'Same Day'),
            ('1', '1 Day'),
            ('2', '2 Days'),
            ('3', '3 Days'),
            ('4', '4 Days'),
            ('5', '5 Days'),
        ],
        string='Timesheet Past-Date Cutoff',
        default='3',
        config_parameter='ft_task_hours_tracker.timesheet_cutoff_days',
        help='How many working days (excluding Saturday, Sunday, and Odoo holidays) '
             'past-dated timesheets can be created or edited. Also sets the calendar-day '
             'window for editing rejected timesheets. HR-opened LateEntry tasks always '
             'allow 24 calendar hours.',
    )
