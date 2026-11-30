from odoo import _, fields, models

from ..models.daily_report import REPORT_TYPES


class FtPmsDailyReportWizard(models.TransientModel):
    """Project > Configuration > Send Daily Status Report: send now, to the
    configured recipients or to a few test recipients only."""
    _name = 'ft.pms.daily.report.wizard'
    _description = 'Send PMS Daily Status Report Now'

    user_ids = fields.Many2many(
        'res.users', string='Test Recipients', domain=[('share', '=', False)],
        help="Leave empty to send to the recipients configured in Daily "
             "E-mail Recipients (To + CC). Pick users to send the same "
             "consolidated e-mail to them only, without any CC.")
    report_type = fields.Selection(
        REPORT_TYPES, string='Report',
        help="Leave empty to send every daily report.")
    force = fields.Boolean(
        string='Resend Even If Already Sent Today',
        help="Ignore the one-e-mail-per-report-per-day check and send again.")

    def action_send(self):
        self.ensure_one()
        logs = self.env['ft.pms.daily.report'].send_daily_reports(
            users=self.user_ids or None, force=self.force, force_send=True,
            report_types=[self.report_type] if self.report_type else None)
        action = self.env['ir.actions.act_window']._for_xml_id(
            'ft_pms_daily_status_report.action_daily_report_log')
        action['domain'] = [('id', 'in', logs.ids)]
        action['context'] = {}
        if not logs:
            action['help'] = _(
                "<p class='o_view_nocontent_smiling_face'>Nothing to send</p>"
                "<p>Today's report was already sent (tick \"Resend\" to send "
                "it again) or there is nothing to report.</p>")
        return action
