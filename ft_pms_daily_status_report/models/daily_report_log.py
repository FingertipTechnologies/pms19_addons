from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .daily_report import REPORT_TYPES


class FtPmsDailyReportLog(models.Model):
    """One row per (report type, day): the dedupe of the consolidated
    daily e-mail.

    Created before the e-mail is built, so a failure (no recipient,
    rendering error, mail queue exception) stays visible and can be retried
    from the list. send_daily_reports looks the row up, so a report is not
    sent twice the same day unless somebody forces it from the wizard.
    ``user_id`` is only filled on rows of the former one-e-mail-per-person
    versions.
    """
    _name = 'ft.pms.daily.report.log'
    _description = 'PMS Daily Status Report Log'
    _order = 'report_date desc, id desc'

    user_id = fields.Many2one(
        'res.users', string='Recipient (old logs)', index=True,
        ondelete='cascade', readonly=True)
    email = fields.Char(related='user_id.email', string='E-mail (old logs)')
    email_to = fields.Text(string='To', readonly=True)
    email_cc = fields.Text(string='CC', readonly=True)
    is_test = fields.Boolean(
        string='Test Send', readonly=True,
        help="Sent from the wizard to test recipients only.")
    report_date = fields.Date(string='Report Date', required=True, index=True, readonly=True)
    report_type = fields.Selection(
        REPORT_TYPES, string='Report', required=True, default='implementation',
        index=True, readonly=True)
    state = fields.Selection([
        ('queued', 'Queued'),
        ('sent', 'Sent'),
        ('failed', 'Failed'),
    ], string='Status', default='queued', required=True, index=True, readonly=True)
    mail_id = fields.Many2one('mail.mail', string='Email', ondelete='set null', readonly=True)
    mail_state = fields.Selection(related='mail_id.state', string='Email Status')
    error = fields.Text(string='Error', readonly=True)
    sent_on = fields.Datetime(string='Sent On', readonly=True)
    implementation_count = fields.Integer(string='Implementation Projects', readonly=True)
    amc_task_count = fields.Integer(string='AMC Tasks', readonly=True)
    attachment_ids = fields.One2many(
        'ir.attachment', 'res_id', string='Attachments', readonly=True,
        domain=[('res_model', '=', 'ft.pms.daily.report.log')])

    @api.depends('report_date', 'report_type')
    def _compute_display_name(self):
        for log in self:
            log.display_name = "%s - %s" % (
                fields.Date.to_string(log.report_date) if log.report_date else '',
                dict(REPORT_TYPES).get(log.report_type, ''))

    # ------------------------------------------------------------------
    # Mail queue follow-up
    # ------------------------------------------------------------------
    def _sync_mail_state(self):
        """Copy the outcome of the mail queue onto queued logs."""
        for log in self.filtered(lambda l: l.state == 'queued'):
            mail = log.mail_id.sudo()
            if not mail:
                continue
            if mail.state == 'sent':
                log.write({'state': 'sent', 'sent_on': fields.Datetime.now(), 'error': False})
            elif mail.state in ('exception', 'cancel'):
                log.write({
                    'state': 'failed',
                    'error': mail.failure_reason or mail.failure_type
                    or _('The e-mail could not be delivered.'),
                })

    # ------------------------------------------------------------------
    # Buttons / server action
    # ------------------------------------------------------------------
    def action_sync_mail_state(self):
        self.sudo()._sync_mail_state()
        return True

    def action_retry_failed(self):
        """Rebuild and resend the report of the FAILED logs in the selection.

        The figures are always today's (the dashboards have no history), so
        only today's logs can be retried; a past day's failure is kept as a
        record and cannot be re-sent.
        """
        Report = self.env['ft.pms.daily.report']
        today = Report._report_date()
        failed = self.filtered(lambda l: l.state == 'failed' and not l.is_test)
        if not failed:
            raise UserError(_(
                "Select at least one failed report. A failed test send is "
                "sent again from the wizard."))
        past = failed.filtered(lambda l: l.report_date != today)
        if past:
            raise UserError(_(
                "Only today's reports (%s) can be retried; the data of a past "
                "day cannot be rebuilt. Past logs: %s",
                fields.Date.to_string(today),
                ', '.join(past.mapped('display_name'))))
        Report.send_daily_reports(
            force=True, report_date=today, force_send=True,
            report_types=list(set(failed.mapped('report_type'))))
        return True
