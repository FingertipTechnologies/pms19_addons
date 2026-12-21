from odoo import _, api, fields, models

from .daily_report import REPORT_TYPES

# Default CC job roles of a report created for the first time: PMS job
# buckets (project.task._ft_job_bucket) and/or words of the job name.
DEFAULT_ROLES = {
    # 'pm' = Project Manager and Project Coordinator job positions
    'implementation': (('pm',), ()),
    'support': (('pm',), ()),
    'development': (('dev', 'tl', 'pm'), ()),
    'qa': (('qa',), ()),
    'sales': ((), ('sales', 'business development')),  # = SALES_WORDS
    'trainee': (('pm', 'tl'), ()),
    'marketing': ((), ('marketing',)),
    'resource_plan': (('pm', 'tl'), ()),
    'timesheet': (('pm', 'tl'), ()),
    'payment_milestone': (('pm',), ('finance', 'accounts')),
}
# People always in CC of a report besides its job roles: users whose name
# starts with one of these (editable afterwards under "CC Users").
DEFAULT_CC_USER_NAMES = {'qa': ('Ashitha', 'Shwetha')}


# Groups whose members must never be added to CC for a given report type.
EXCLUDED_CC_GROUPS = {
    'qa': (
        'qa_testapp.group_qa_bug_only',
        'qa_testapp.group_qa_external_developer',
    ),
}
# Specific user emails excluded from CC for a given report type.
EXCLUDED_CC_EMAILS = {
    'payment_milestone': {'nisarga@fingertipplus.com'},
}


class FtPmsDailyReportConfig(models.Model):
    """Who receives each daily e-mail. One line per report: ONE consolidated
    e-mail is sent per report and day, to the "To" users, with every employee
    of the CC job roles (and the extra CC users / addresses) in copy."""
    _name = 'ft.pms.daily.report.config'
    _description = 'PMS Daily E-mail Recipients'
    _order = 'sequence, id'
    _rec_name = 'report_type'

    sequence = fields.Integer(default=10)
    report_type = fields.Selection(REPORT_TYPES, string='Email Report', required=True)
    active = fields.Boolean(
        string='Send', default=True,
        help="Untick to stop the scheduled sending of this e-mail.")
    to_user_ids = fields.Many2many(
        'res.users', 'ft_daily_report_config_to_rel', 'config_id', 'user_id',
        string='To', domain=[('share', '=', False)],
        help="Main recipients. When empty the e-mail is addressed to the "
             "daily report sender address and everybody else is in CC.")
    job_ids = fields.Many2many(
        'hr.job', 'ft_daily_report_config_job_rel', 'config_id', 'job_id',
        string='CC Job Roles',
        help="Every active employee with one of these job positions is put "
             "in CC.")
    cc_user_ids = fields.Many2many(
        'res.users', 'ft_daily_report_config_cc_rel', 'config_id', 'user_id',
        string='CC Users', domain=[('share', '=', False)],
        help="Extra people in CC whatever their job position (management).")
    cc_project_managers = fields.Boolean(
        string='CC Project Managers of the Report', default=True,
        help="Implementation / Support: the Project Managers (and Technical "
             "Leads for Support) of the projects listed are put in CC. "
             "Timesheet: every employee. Trainee: the trainees listed and the Project Managers of the "
             "projects they logged time on.")
    extra_cc = fields.Char(
        string='Extra CC E-mails', help="Comma-separated e-mail addresses. shebin@fingertipplus.com is "
                                       "always in CC of every report and need not be typed here.")
    recipient_count = fields.Integer(
        string='CC Employees', compute='_compute_recipient_count')

    _unique_report_type = models.Constraint(
        'unique(report_type)', 'There is already a recipient line for this e-mail report.')

    @api.depends('job_ids', 'cc_user_ids')
    def _compute_recipient_count(self):
        for config in self:
            config.recipient_count = len(config._cc_users())

    def _excluded_cc_groups(self):
        self.ensure_one()
        groups = self.env['res.groups'].sudo()
        for xmlid in EXCLUDED_CC_GROUPS.get(self.report_type, ()):
            group = self.env.ref(xmlid, raise_if_not_found=False)
            if group:
                groups |= group
        return groups

    def _filter_cc_users(self, users):
        self.ensure_one()
        excluded_groups = self._excluded_cc_groups()
        excluded_emails = EXCLUDED_CC_EMAILS.get(self.report_type, set())
        return users.sudo().filtered(
            lambda u: u.active and not u.share
            and not (excluded_groups & u.all_group_ids)
            and (u.email or '').strip().lower() not in excluded_emails
            and (u.login or '').strip().lower() not in excluded_emails
        )

    def _cc_users(self):
        """Internal active users of the CC job roles + the extra CC users."""
        self.ensure_one()
        users = self.cc_user_ids
        if self.job_ids:
            users |= self.env['hr.employee'].sudo().search([
                ('job_id', 'in', self.job_ids.ids), ('user_id', '!=', False),
            ]).user_id
        return self._filter_cc_users(users)

    @api.model
    def _default_vals(self, report_type):
        buckets, words = DEFAULT_ROLES.get(report_type, ((), ()))
        if 'pm' in buckets:
            # a combined position such as "Senior Quality Analyst (Project
            # Co-ordinator)" is a QA position AND a coordinator
            words += ('coordinator', 'co-ordinator', 'cordinator')
        bucket_of = self.env['ft.pms.daily.report']._job_bucket
        jobs = self.env['hr.job'].sudo().search([]).filtered(
            lambda j: bucket_of(j) in buckets
            or any(w in (j.name or '').lower() for w in words))
        return {
            'report_type': report_type,
            'sequence': [t for t, _l in REPORT_TYPES].index(report_type) + 1,
            'job_ids': [fields.Command.set(jobs.ids)],
            'cc_user_ids': [fields.Command.set(
                self._default_cc_users(report_type).ids)],
            'extra_cc': False,
        }

    @api.model
    def _for_type(self, report_type):
        """The line of ``report_type``; created with the default job roles
        the first time."""
        config = self.sudo().with_context(active_test=False).search(
            [('report_type', '=', report_type)], limit=1)
        return config or self.sudo().create(self._default_vals(report_type))

    @api.model
    def _ensure_all(self):
        for report_type, _label in REPORT_TYPES:
            self._for_type(report_type)
        return True

    def _add_default_cc_users(self):
        """Add the named default CC users that are missing (nothing removed)."""
        for config in self:
            users = self._default_cc_users(config.report_type) - config.cc_user_ids
            if users:
                config.write({'cc_user_ids': [fields.Command.link(u) for u in users.ids]})
        return True

    @api.model
    def _default_cc_users(self, report_type):
        users = self.env['res.users'].sudo()
        for name in DEFAULT_CC_USER_NAMES.get(report_type, ()):
            users |= users.search(
                [('name', '=ilike', name + '%'), ('share', '=', False)])
        return users

    def _add_default_jobs(self):
        """Add the default CC job roles that are missing (nothing removed)."""
        for config in self:
            jobs = self._default_vals(config.report_type)['job_ids'][0][2]
            missing = set(jobs) - set(config.job_ids.ids)
            if missing:
                config.write({'job_ids': [fields.Command.link(j) for j in missing]})
        return True

    def action_reset_defaults(self):
        for config in self:
            vals = self._default_vals(config.report_type)
            vals.pop('report_type')
            config.write(vals)
        return True
