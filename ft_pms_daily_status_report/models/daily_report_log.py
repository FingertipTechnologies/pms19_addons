from email.utils import getaddresses

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.misc import format_date

from .daily_report import REPORT_TYPES

DIGEST_CATEGORIES = (
    'Projects & Engineering',
    'Business & Finance',
    'People & Operations',
)

REPORT_UI_META = {
    'implementation': {
        'category': 'Projects & Engineering',
        'icon': 'fa-rocket',
        'summary': 'Stage progress, Next Target Dates, project hours and open tickets.',
    },
    'support': {
        'category': 'Projects & Engineering',
        'icon': 'fa-wrench',
        'summary': '6-month AMC utilisation, ticket age and overdue AMC tasks.',
    },
    'development': {
        'category': 'Projects & Engineering',
        'icon': 'fa-code',
        'summary': 'Developer hours breakdown, bug-fix % and TL/PM activity summary.',
    },
    'qa': {
        'category': 'Projects & Engineering',
        'icon': 'fa-check-square-o',
        'summary': '30-day QA activity by person and project (test cases & bugs).',
    },
    'sales': {
        'category': 'Business & Finance',
        'icon': 'fa-line-chart',
        'summary': 'Pipeline summary and revenue totals grouped by sales executive.',
    },
    'marketing': {
        'category': 'Business & Finance',
        'icon': 'fa-bullhorn',
        'summary': 'Last 30 days campaign, lead and marketing activity overview.',
    },
    'payment_milestone': {
        'category': 'Business & Finance',
        'icon': 'fa-credit-card',
        'summary': 'Upcoming and overdue customer payment milestones.',
    },
    'resource_plan': {
        'category': 'People & Operations',
        'icon': 'fa-calendar',
        'summary': '12-week developer and QA capacity across AMC and Implementation.',
    },
    'timesheet': {
        'category': 'People & Operations',
        'icon': 'fa-clock-o',
        'summary': 'Last 15 working days: submitted, approved and PM-approved hours.',
    },
    'trainee': {
        'category': 'People & Operations',
        'icon': 'fa-graduation-cap',
        'summary': 'Cumulative trainee progress and activity tracking.',
    },
}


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
    body_html = fields.Html(
        string='Report Preview', compute='_compute_body_html',
        readonly=True, sanitize=False)
    error = fields.Text(string='Error', readonly=True)
    sent_on = fields.Datetime(string='Sent On', readonly=True)
    implementation_count = fields.Integer(string='Implementation Projects', readonly=True)
    amc_task_count = fields.Integer(string='AMC Tasks', readonly=True)
    attachment_ids = fields.One2many(
        'ir.attachment', 'res_id', string='Attachments', readonly=True,
        domain=[('res_model', '=', 'ft.pms.daily.report.log')])

    @api.depends('mail_id.body_html')
    def _compute_body_html(self):
        for log in self:
            log.body_html = log.mail_id.sudo().body_html or False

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
    # Homepage Full-Screen Digest (recipient-filtered, today only)
    # ------------------------------------------------------------------
    @api.model
    def _parse_email_set(self, raw_text):
        """Return normalized lowercase email addresses parsed from RFC-2822 text."""
        if not raw_text:
            return set()
        return {
            addr.strip().lower()
            for _name, addr in getaddresses([raw_text])
            if addr and '@' in addr
        }

    @api.model
    def _user_match_emails(self, user):
        """Return all normalized email addresses belonging to ``user``."""
        emails = set()
        for raw in (user.email, user.partner_id.email, user.login):
            emails |= self._parse_email_set(raw)
        employees = self.env['hr.employee'].sudo().search([
            ('user_id', '=', user.id),
            ('work_email', '!=', False),
        ])
        for employee in employees:
            emails |= self._parse_email_set(employee.work_email)
        return emails

    @api.model
    def _log_recipient_role(self, log, user_emails):
        """Return 'To', 'CC', or False depending on whether ``user_emails``
        appears on ``log``."""
        if not user_emails:
            return False
        if user_emails & self._parse_email_set(log.email_to):
            return 'To'
        if user_emails & self._parse_email_set(log.email_cc):
            return 'CC'
        return False

    @api.model
    def _report_order_map(self):
        """Order report types by Daily E-mail Recipients sequence, then REPORT_TYPES."""
        default_order = {rtype: idx for idx, (rtype, _label) in enumerate(REPORT_TYPES)}
        configs = self.env['ft.pms.daily.report.config'].sudo().with_context(
            active_test=False).search([])
        seq_map = {cfg.report_type: (cfg.sequence, default_order.get(cfg.report_type, 999))
                   for cfg in configs}
        return {
            rtype: seq_map.get(rtype, (default_order[rtype] + 1, default_order[rtype]))
            for rtype, _label in REPORT_TYPES
        }

    @api.model
    def _serialize_digest_log(self, log, role, report_labels):
        meta = REPORT_UI_META.get(log.report_type, {})
        state_labels = dict(self._fields['state']._description_selection(self.env))
        sent_time = False
        if log.sent_on:
            local_dt = fields.Datetime.context_timestamp(self, log.sent_on)
            sent_time = local_dt.strftime('%I:%M %p').lstrip('0')
        mail = log.mail_id.sudo()
        return {
            'id': log.id,
            'report_type': log.report_type,
            'title': report_labels.get(log.report_type, log.report_type),
            'category': meta.get('category', DIGEST_CATEGORIES[0]),
            'icon': meta.get('icon', 'fa-file-text-o'),
            'summary': meta.get('summary', ''),
            'state': log.state,
            'state_label': state_labels.get(log.state, log.state),
            'recipient_role': role,
            'sent_time': sent_time,
            'has_mail': bool(mail and mail.body_html),
            'implementation_count': log.implementation_count or 0,
            'amc_task_count': log.amc_task_count or 0,
        }

    @api.model
    def get_user_daily_digest(self):
        """Return today's non-test daily report instances addressed to the
        current user (matched via ``email_to`` / ``email_cc``)."""
        user = self.env.user
        today = self.env['ft.pms.daily.report']._report_date()
        empty = {
            'report_date': fields.Date.to_string(today),
            'date_label': format_date(self.env, today),
            'user_name': user.name or '',
            'categories': list(DIGEST_CATEGORIES),
            'counts': {'total': 0, 'sent': 0, 'queued': 0, 'failed': 0},
            'reports': [],
        }
        if not user or not user.active or user.share:
            return empty
        user_emails = self._user_match_emails(user)
        if not user_emails:
            return empty

        logs = self.sudo().search([
            ('report_date', '=', today),
            ('is_test', '=', False),
        ], order='id asc')
        if not logs:
            return empty

        logs._sync_mail_state()
        order_map = self._report_order_map()
        report_labels = dict(REPORT_TYPES)
        matched = []
        for log in logs:
            role = self._log_recipient_role(log, user_emails)
            if role:
                matched.append((log, role))
        matched.sort(key=lambda pair: (order_map.get(pair[0].report_type, (999, 999)), pair[0].id))

        items = [self._serialize_digest_log(log, role, report_labels) for log, role in matched]
        empty['counts'] = {
            'total': len(items),
            'sent': sum(1 for item in items if item['state'] == 'sent'),
            'queued': sum(1 for item in items if item['state'] == 'queued'),
            'failed': sum(1 for item in items if item['state'] == 'failed'),
        }
        empty['reports'] = items
        return empty

    @api.model
    def get_user_daily_digest_preview(self, log_id):
        """Return the rendered mail body for one today's report log, after
        verifying the current user is an actual recipient of that instance."""
        user = self.env.user
        if not user or not user.active or user.share:
            raise AccessError(_("You do not have access to daily insight reports."))
        try:
            rec_id = int(log_id)
        except (TypeError, ValueError) as exc:
            raise AccessError(_("Invalid report reference.")) from exc

        today = self.env['ft.pms.daily.report']._report_date()
        log = self.sudo().browse(rec_id).exists()
        if not log or log.is_test or log.report_date != today:
            raise AccessError(_("This daily report instance is not available."))

        role = self._log_recipient_role(log, self._user_match_emails(user))
        if not role:
            raise AccessError(_("You are not a recipient of this daily report."))

        log._sync_mail_state()
        mail = log.mail_id.sudo()
        state_labels = dict(self._fields['state']._description_selection(self.env))
        return {
            'id': log.id,
            'report_type': log.report_type,
            'title': dict(REPORT_TYPES).get(log.report_type, log.report_type),
            'subject': mail.subject or log.display_name,
            'date_label': format_date(self.env, log.report_date),
            'state': log.state,
            'state_label': state_labels.get(log.state, log.state),
            'recipient_role': role,
            'body_html': mail.body_html or '',
            'error': log.error or '',
        }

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
