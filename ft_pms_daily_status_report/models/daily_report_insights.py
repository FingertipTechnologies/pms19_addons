"""The other daily e-mails: Development Team, QA, Sales, Trainee, Marketing,
Resource Plan and Timesheet. Like every daily e-mail each one is ONE
consolidated e-mail; its recipients come from Daily E-mail Recipients
(ft.pms.daily.report.config). See REPORT_TYPES in daily_report.py.
"""
import re
from collections import defaultdict
from datetime import datetime, time, timedelta

import pytz
from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.tools.misc import format_date

from .daily_report import BUG_FIX_RED_PCT, UTILISATION_MONTHS, month_start

DEV_WINDOW_DAYS = 60
PLAN_WEEKS = 12
WORKING_DAYS = 5
TIMESHEET_DAYS = 7   # days shown in the Timesheet e-mail, latest first
# PM / TL Recommendation of the weekly trainee review -> points.
RECOMMENDATION_POINTS = {'c1': 100, 'c2': 50, 'c3': 20, 'c4': 0}
# crm.lead.lead_source values that are paid advertising; the rest is organic.
PAID_SOURCES = ('meta', 'google_ads', 'linkedin')
LAKH = 100000.0
# Words of a job position that make it a Sales position.
SALES_WORDS = ('sales', 'business development')
# Resource plan colours (average planned hours per working day).
PLAN_GREY, PLAN_YELLOW, PLAN_GREEN, PLAN_RED = '#dfe2e6', '#ffe699', '#c6e9d0', '#f8bcc0'


def monday_of(day):
    return day - timedelta(days=day.weekday())


class FtPmsDailyReportInsights(models.AbstractModel):
    _inherit = 'ft.pms.daily.report'

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------
    @api.model
    def _utc_bounds(self, first_day, last_day, tz):
        """Naive UTC datetimes covering the local days first..last."""
        start = tz.localize(datetime.combine(first_day, time.min))
        end = tz.localize(datetime.combine(last_day + timedelta(days=1), time.min))
        return (start.astimezone(pytz.utc).replace(tzinfo=None),
                end.astimezone(pytz.utc).replace(tzinfo=None))

    @api.model
    def _months(self, report_date):
        """[(first day, last day, label)] current month to date first, then
        the five completed months before it."""
        months = []
        for index in range(UTILISATION_MONTHS):
            start = month_start(report_date) - relativedelta(months=index)
            end = min(start + relativedelta(months=1, days=-1), report_date)
            label = start.strftime('%b')
            months.append((start, end, _("%s MTD", label) if not index else label))
        return months

    @api.model
    def _employees(self):
        """Active employees linked to an active internal user."""
        return self.env['hr.employee'].sudo().search([
            ('user_id', '!=', False), ('user_id.active', '=', True),
            ('user_id.share', '=', False)])

    @api.model
    def _job_name(self, employee):
        return (employee.job_id.name or employee.job_title or '').strip().lower()

    @api.model
    def _bucket_of(self):
        """{employee id: PMS job bucket (dev / qa / tl / pm / ba / trainee)}
        from the employee's job position."""
        return {e.id: self._job_bucket(e.job_id, self._job_name(e))
                for e in self._employees()}

    @api.model
    def _job_bucket(self, job, name=None):
        """PMS role of a job position: dev / qa / tl / pm / ba / trainee.

        The PMS list of positions first (project.task._ft_job_bucket); a
        position that is not in that list is read from the words of its name
        ("Odoo Developer", "Senior Engineer", "QA Analyst", "Team Leader",
        "Project Co-ordinator" ...), so nobody is left out of the insights
        because of the exact wording of the position. ``name``: the job title
        typed on the employee, used when no job position is set."""
        bucket = self.env['project.task']._ft_job_bucket(job) if job else False
        if bucket:
            return bucket
        name = ((job.sudo().name if job else '') or name or '').strip().lower()
        if not name:
            return False
        has = lambda *words: any(w in name for w in words)  # noqa: E731
        if has('trainee', 'intern'):
            return 'trainee'
        if has('sales', 'marketing', 'human resource', 'recruit', 'account',
               'finance', 'admin'):
            return False  # not a delivery role, whatever else the name says
        if has('tester', 'testing', 'quality') or re.search(r'\bqa\b', name):
            return 'qa'
        if has('project manager', 'coordinator', 'cordinator', 'co-ordinator',
               'delivery manager', 'program manager'):
            return 'pm'
        if has('lead', 'architect') and has(
                'tech', 'team', 'software', 'develop', 'solution'):
            return 'tl'
        if has('business analyst', 'functional consultant'):
            return 'ba'
        if has('developer', 'engineer', 'programmer'):
            return 'dev'
        return False

    @api.model
    def _lakh(self, amount, company):
        return "%s%.2f lakh" % (company.currency_id.symbol or '', (amount or 0.0) / LAKH)

    # ------------------------------------------------------------------
    # 3. Development Team Insights (developers, then TL and PM activity)
    # ------------------------------------------------------------------
    @api.model
    def _build_development(self, report_date, company, limit):
        cell, hours_of = self._cell, self._hours
        tz = company._ft_daily_report_tz()
        start = report_date - timedelta(days=DEV_WINDOW_DAYS - 1)
        bucket = self._bucket_of()
        employees = self._employees().filtered(
            lambda e: bucket[e.id] in ('dev', 'tl', 'pm'))
        dev = {e.id: {'name': e.name, 'stories': set(), 'story': 0.0, 'bug': 0.0,
                      'internal': 0.0, 'external': 0.0, 'reopen_hours': 0.0,
                      'reopened': 0}
               for e in employees if bucket[e.id] == 'dev'}
        # lead[role][(employee, project)]: user stories and own activities
        lead = {role: defaultdict(lambda: {'stories': set(), 'story': 0.0,
                                           'acts': set(), 'hours': 0.0})
                for role in ('tl', 'pm')}
        lines = self.env['account.analytic.line'].sudo().search([
            ('employee_id', 'in', employees.ids), ('project_id', '!=', False),
            ('date', '>=', start), ('date', '<=', report_date)])
        for line in lines:
            role = bucket[line.employee_id.id]
            hours = line.unit_amount or 0.0
            kind = self._line_class(line, tz, developer=role == 'dev')
            if role == 'dev':
                data = dev[line.employee_id.id]
                if line.ft_is_rework:
                    data['reopen_hours'] += hours
                if kind in ('story', 'bug', 'internal', 'external'):
                    data[kind] += hours
                if kind in ('story', 'bug') and line.task_id:
                    data['stories'].add(line.task_id.id)
                continue
            data = lead[role][(line.employee_id, line.project_id)]
            if kind == 'story':
                data['story'] += hours
                data['stories'].add(line.task_id.id)
            elif kind == role:  # TL Activity / PM Activity tasks
                data['hours'] += hours
                data['acts'].add(line.task_id.id)
        # Reopened issues: QA bugs re-opened in the window, counted on the
        # developer the bug is assigned to.
        utc_from, utc_to = self._utc_bounds(start, report_date, tz)
        by_user = {e.user_id.id: e.id for e in employees if e.id in dev}
        for reopen in self.env['qa_testapp.bug_reopen_reason'].sudo().search([
                ('reopened_on', '>=', utc_from), ('reopened_on', '<', utc_to)]):
            employee_id = by_user.get(reopen.ticket_id.assignee_id.id)
            if employee_id:
                dev[employee_id]['reopened'] += 1
        rows = []
        for data in sorted(dev.values(), key=lambda d: d['name'].lower()):
            if not (data['story'] or data['bug'] or data['internal']
                    or data['external'] or data['reopened']):
                continue
            pct = data['bug'] / data['story'] * 100.0 if data['story'] else None
            rows.append([
                cell(data['name']), cell(len(data['stories']), num=True),
                cell(hours_of(data['story']), num=True),
                cell(hours_of(data['bug']), num=True),
                cell(hours_of(data['internal']), num=True),
                cell(hours_of(data['external']), num=True),
                cell(data['reopened'], num=True),
                cell(hours_of(data['reopen_hours']), num=True),
                cell('%.1f%%' % pct if pct is not None else None,
                     red=(pct or 0) > BUG_FIX_RED_PCT, num=True)])
        dev_section = self._section(
            'developers', _("Developer activity"),
            [_("Developer"), _("User stories"), _("Story hours"), _("Bug fix h"),
             _("Internal h"), _("External h"), _("Reopened issues"),
             _("Reopen h"), _("Bug fix %")],
            rows,
            note=_("Classified from the Task Type and Task Status saved on each "
                   "time entry: User Story + Working = story hours, any other "
                   "status on a User Story = bug fix hours; Internal Call and "
                   "External Call hours are shown separately. Reopen hours are "
                   "included in the logged hours. Bug fix %% = bug fix hours ÷ "
                   "story hours × 100; above %s%% appears in red, a zero "
                   "denominator displays a dash.", BUG_FIX_RED_PCT))

        def lead_section(role, key, title, who, acts, hours):
            data = lead[role]
            return self._section(
                key, title,
                [who, _("Project name"), _("User stories"), _("User story hours"),
                 acts, hours],
                [[cell(emp.name), cell(project.name),
                  cell(len(data[(emp, project)]['stories']), num=True),
                  cell(hours_of(data[(emp, project)]['story']), num=True),
                  cell(len(data[(emp, project)]['acts']), num=True),
                  cell(hours_of(data[(emp, project)]['hours']), num=True)]
                 for emp, project in sorted(data, key=lambda k: (
                     (k[0].name or '').lower(), (k[1].name or '').lower()))
                 if data[(emp, project)]['story'] or data[(emp, project)]['hours']])

        tl_section = lead_section('tl', 'tl_activity', _("TL activity"), _("TL name"),
                                  _("TL activities"), _("TL hours"))
        pm_section = lead_section('pm', 'pm_activity', _("PM activity"), _("PM name"),
                                  _("PM activities"), _("PM hours"))
        pm_section['note'] = _(
            "TL and PM hours come from their own time entries on TL Activity / "
            "PM Activity tasks; user story figures are their entries on User "
            "Story tasks. Counts use distinct tasks per person and project.")
        intro = _("Rolling %(days)s days from %(start)s through %(end)s.",
                  days=DEV_WINDOW_DAYS, start=format_date(self.env, start),
                  end=format_date(self.env, report_date))
        return self._payload('development', report_date, intro,
                             [dev_section, tl_section, pm_section], limit)

    # ------------------------------------------------------------------
    # 4. Quality Assurance Insights (everybody except Sales and Marketing)
    # ------------------------------------------------------------------
    @api.model
    def _qa_counts(self, first_day, last_day, tz):
        """{(user id, project id): [executed, bugs raised, sign-offs]}.

        Executed: test cases whose LATEST execution falls in the period (a
        test case keeps only its last execution). Bugs: QA bugs reported.
        Sign-offs: regression (REG) sign-offs stamped on projects."""
        counts = defaultdict(lambda: [0, 0, 0])
        utc_from, utc_to = self._utc_bounds(first_day, last_day, tz)
        for user, project, count in self.env['qa_testapp.test_case'].sudo()._read_group(
                [('executed_by', '!=', False), ('executed_date', '>=', first_day),
                 ('executed_date', '<=', last_day)],
                ['executed_by', 'project_id'], ['__count']):
            counts[(user.id, project.id)][0] += count
        for user, project, count in self.env['qa_testapp.ticket'].sudo()._read_group(
                [('reporter_id', '!=', False), ('reported_date', '>=', utc_from),
                 ('reported_date', '<', utc_to)],
                ['reporter_id', 'project_id'], ['__count']):
            counts[(user.id, project.id)][1] += count
        for project in self.env['project.project'].sudo().with_context(
                active_test=False).search([
                    ('pwf_reg_signed_by_id', '!=', False),
                    ('pwf_reg_signed_on', '>=', utc_from),
                    ('pwf_reg_signed_on', '<', utc_to)]):
            counts[(project.pwf_reg_signed_by_id.id, project.id)][2] += 1
        return counts

    @api.model
    def _build_qa(self, report_date, company, limit):
        cell, hours_of = self._cell, self._hours
        tz = company._ft_daily_report_tz()
        start = report_date - timedelta(days=DEV_WINDOW_DAYS - 1)
        utc_from, utc_to = self._utc_bounds(start, report_date, tz)
        bucket = self._bucket_of()
        # QA positions, plus the Project Coordinators: they also test, raise
        # bugs and execute test cases. A coordinator has a row only where
        # there is QA work of theirs in the period.
        testers = self._employees().filtered(
            lambda e: bucket[e.id] == 'qa' or any(
                w in self._job_name(e)
                for w in ('coordinator', 'cordinator', 'co-ordinator')))
        name_of = {e.user_id.id: e.name for e in testers}
        Project = self.env['project.project'].sudo().with_context(active_test=False)
        Task = self.env['project.task'].sudo().with_context(active_test=False)

        # rows[(user id, project id)]
        rows = defaultdict(lambda: {'stories': set(), 'acts': set(), 'hours': 0.0,
                                    'counts': [0, 0, 0]})
        for (uid, pid), values in self._qa_counts(start, report_date, tz).items():
            if uid in name_of:
                rows[(uid, pid)]['counts'] = values
        # User stories: a bug raised against the story by the QA, or the
        # story completed by the QA - once per story whatever the number.
        for ticket in self.env['qa_testapp.ticket'].sudo().search([
                ('reporter_id', 'in', list(name_of)), ('task_id', '!=', False),
                ('reported_date', '>=', utc_from), ('reported_date', '<', utc_to)]):
            task = ticket.task_id.sudo()
            if task.task_type == 'user_story':
                rows[(ticket.reporter_id.id, task.project_id.id or ticket.project_id.id)][
                    'stories'].add(task.id)
        for task in Task.search([
                ('task_type', '=', 'user_story'), ('project_id', '!=', False),
                ('ft_completed_by_id', 'in', list(name_of)),
                ('ft_last_completed_date', '>=', utc_from),
                ('ft_last_completed_date', '<', utc_to)]):
            rows[(task.ft_completed_by_id.id, task.project_id.id)]['stories'].add(task.id)
        # QA activities: Testing (QA Activity) tasks with time logged by the QA.
        for line in self.env['account.analytic.line'].sudo().search([
                ('employee_id', 'in', testers.ids), ('project_id', '!=', False),
                ('date', '>=', start), ('date', '<=', report_date)]):
            if self._line_class(line, tz, developer=False) == 'qa':
                data = rows[(line.employee_id.user_id.id, line.project_id.id)]
                data['hours'] += line.unit_amount or 0.0
                data['acts'].add(line.task_id.id)
        activity_section = self._section(
            'qa_activity', _("QA activity by person and project"),
            [_("QA name"), _("Project"), _("User stories"), _("QA activities"),
             _("QA activity hours"), _("Test cases executed"), _("Bugs raised"),
             _("Sign-offs")],
            [[cell(name_of[uid]), cell(Project.browse(pid).name),
              cell(len(rows[(uid, pid)]['stories']), num=True),
              cell(len(rows[(uid, pid)]['acts']), num=True),
              cell(hours_of(rows[(uid, pid)]['hours']), num=True)]
             + [cell(v, num=True) for v in rows[(uid, pid)]['counts']]
             for uid, pid in sorted(rows, key=lambda k: (
                 name_of[k[0]].lower(), (Project.browse(k[1]).name or '').lower()))],
            note=_("User stories: each distinct story the QA member completed "
                   "or raised a bug against during the period, once per person "
                   "and project. QA activities: Testing (QA Activity) tasks "
                   "with time logged by that person; QA activity hours sum "
                   "those time entries. Test cases are credited to Executed By "
                   "on the Executed Date."))

        months = self._months(report_date)
        per_user = defaultdict(lambda: [[0, 0, 0] for _m in months])
        for index, (first, last, _label) in enumerate(months):
            for (uid, _pid), values in self._qa_counts(first, last, tz).items():
                if uid in name_of:
                    for i in range(3):
                        per_user[uid][index][i] += values[i]
        month_section = self._section(
            'qa_months', _("Six-month QA performance"),
            [_("QA name")] + [label for _f, _l, label in months],
            [[cell(name_of[uid])]
             + [cell("%s / %s / %s" % tuple(v), num=True) for v in per_user[uid]]
             for uid in sorted(per_user, key=lambda u: name_of[u].lower())],
            note=_("Each monthly cell shows test cases executed / bugs raised / "
                   "sign-offs, summed across projects. A test case keeps only "
                   "its latest execution, so a case re-run in a later month is "
                   "counted in that later month only."))
        intro = _("Rolling %(days)s days from %(start)s through %(end)s, inclusive.",
                  days=DEV_WINDOW_DAYS, start=format_date(self.env, start),
                  end=format_date(self.env, report_date))
        return self._payload('qa', report_date, intro,
                             [activity_section, month_section], limit)

    # ------------------------------------------------------------------
    # 5. Sales Insights (management + Sales job positions)
    # ------------------------------------------------------------------
    @api.model
    def _sales_users(self):
        """Internal users whose job position is a Sales one."""
        return self._employees().filtered(lambda e: any(
            w in self._job_name(e) for w in SALES_WORDS)).user_id

    @api.model
    def _build_sales(self, report_date, company, limit):
        cell = self._cell
        tz = company._ft_daily_report_tz()
        Lead = self.env['crm.lead'].sudo()
        open_leads = Lead.search([
            ('type', '=', 'opportunity'), ('probability', '<', 100),
            ('stage_id.is_won', '=', False), ('stage_id.name', 'not ilike', 'lost')])
        far = fields.Date.to_date('9999-12-31')
        # Later pipeline stages first; inside a stage the earliest expected
        # closing date first.
        open_leads = open_leads.sorted(key=lambda l: (
            -(l.stage_id.sequence or 0), l.stage_id.id,
            l.date_deadline or far, l.id))
        pipeline = self._section(
            'pipeline', _("Opportunity pipeline"),
            [_("Opportunity name"), _("Sales executive"), _("Status"),
             _("Amount"), _("Expected closing"), _("Next step")],
            [[cell(l.name, url="%s/odoo/crm/%s" % (self._base_url(), l.id)),
              cell(l.user_id.name), cell(l.stage_id.name),
              cell(self._lakh(l.expected_revenue, company), num=True),
              cell(format_date(self.env, l.date_deadline) if l.date_deadline else None),
              cell(l.next_action)]
             for l in open_leads],
            note=_("Stage order takes priority. Within each stage, the earliest "
                   "expected closing date appears first."))

        first_day = month_start(report_date)
        last_day = first_day + relativedelta(months=1, days=-1)
        month_name = format_date(self.env, report_date, date_format='MMMM y')
        lead_url = lambda l: "%s/odoo/crm/%s" % (self._base_url(), l.id)  # noqa: E731
        closing = self._section(
            'closing_month', _("Expected to close in %s", month_name),
            [_("Opportunity name"), _("Sales executive"), _("Status"),
             _("Amount"), _("Expected closing"), _("Next step")],
            [[cell(l.name, url=lead_url(l)), cell(l.user_id.name),
              cell(l.stage_id.name),
              cell(self._lakh(l.expected_revenue, company), num=True),
              cell(format_date(self.env, l.date_deadline),
                   red=l.date_deadline < report_date),
              cell(l.next_action)]
             for l in open_leads.filtered(
                 lambda l: l.date_deadline and l.date_deadline <= last_day
             ).sorted(key=lambda l: (l.date_deadline, l.id))],
            note=_("Open opportunities whose expected closing date is on or "
                   "before %s. A date in red is already overdue.",
                   format_date(self.env, last_day)))

        months = self._months(report_date)
        per_user = defaultdict(lambda: [[0, 0.0] for _m in months])
        # Every sales executive has a row, closures or not: the employees of
        # the Sales job positions (so a new joiner appears by himself) and
        # the owners of the open opportunities.
        for user in self._sales_users() | open_leads.user_id:
            per_user[user]  # noqa: B018 - creates the empty row
        won_leads = Lead
        for index, (first, last, _label) in enumerate(months):
            utc_from, utc_to = self._utc_bounds(first, last, tz)
            if not index:
                won_leads = Lead.search([
                    ('type', '=', 'opportunity'),
                    ('date_closed', '>=', utc_from), ('date_closed', '<', utc_to),
                    '|', ('probability', '>=', 100), ('stage_id.is_won', '=', True)],
                    order='date_closed desc, id desc')
            for lead in Lead.search([
                    ('type', '=', 'opportunity'),
                    ('date_closed', '>=', utc_from), ('date_closed', '<', utc_to),
                    '|', ('probability', '>=', 100), ('stage_id.is_won', '=', True)]):
                slot = per_user[lead.user_id][index]
                slot[0] += 1
                slot[1] += lead.revenue or lead.expected_revenue or 0.0
        closures = self._section(
            'closures', _("Closures by sales executive"),
            [_("Sales executive")] + [label for _f, _l, label in months],
            [[cell(user.name or _("Unassigned"))]
             + [cell("%s / %.2f" % (count, value / LAKH), num=True)
                for count, value in values]
             for user, values in sorted(
                 per_user.items(), key=lambda kv: (kv[0].name or '').lower())],
            note=_("Each monthly cell shows Closed Won count / value in "
                   "%(currency)s lakh. %(mtd)s = %(first)s – %(last)s; the "
                   "other columns are the five full months before it.",
                   currency=company.currency_id.symbol or '', mtd=months[0][2],
                   first=format_date(self.env, first_day),
                   last=format_date(self.env, report_date)))
        won = self._section(
            'won_month', _("Closed won in %s", month_name),
            [_("Opportunity name"), _("Sales executive"), _("Amount"), _("Closed on")],
            [[cell(l.name, url=lead_url(l)), cell(l.user_id.name),
              cell(self._lakh(l.revenue or l.expected_revenue, company), num=True),
              cell(format_date(self.env, l.date_closed.date()))]
             for l in won_leads],
            note=_("%(first)s – %(last)s · the opportunities behind the "
                   "%(mtd)s column of the table below.",
                   first=format_date(self.env, first_day),
                   last=format_date(self.env, report_date), mtd=months[0][2]))
        won_count = sum(v[0][0] for v in per_user.values())
        won_value = sum(v[0][1] for v in per_user.values())
        intro = _(
            "%(open)s open opportunities total %(pipeline)s. %(month)s closures "
            "to date total %(won)s across %(wins)s win(s).",
            open=len(open_leads),
            pipeline=self._lakh(sum(open_leads.mapped('expected_revenue')), company),
            month=report_date.strftime('%B'),
            won=self._lakh(won_value, company), wins=won_count)
        return self._payload('sales', report_date, intro,
                             [pipeline, closing, won, closures], limit)

    # ------------------------------------------------------------------
    # 6. Trainee Performance (PMs, TLs, trainees and management)
    # ------------------------------------------------------------------
    @api.model
    def _build_trainee(self, report_date, company, limit):
        cell, hours_of = self._cell, self._hours
        # Trainee = the job position (or job title) says "trainee". Read from
        # the position itself: the stored Is Trainee flag can be out of date.
        trainees = self.env['hr.employee'].sudo().search([]).filtered(
            lambda e: e.is_trainee or 'trainee' in self._job_name(e)
            or 'trainee' in (e.job_title or '').lower())
        # Sales trainees are not delivery trainees: not in this report.
        trainees = trainees.filtered(lambda e: not any(
            w in self._job_name(e) or w in (e.job_title or '').lower()
            for w in SALES_WORDS))
        first = month_start(report_date)
        # Delivery = Implementation and AMC projects; training = General
        # projects (for trainees only).
        work = {e.id: {'delivery': defaultdict(float), 'training': defaultdict(float)}
                for e in trainees}
        managers = self.env['res.users']
        for employee, project, hours in self.env['account.analytic.line'].sudo()._read_group(
                [('employee_id', 'in', trainees.ids), ('project_id', '!=', False),
                 ('date', '>=', first), ('date', '<=', report_date)],
                ['employee_id', 'project_id'], ['unit_amount:sum']):
            kind = ('delivery' if project.sudo().ft_project_type in ('implementation', 'amc')
                    else 'training')
            work[employee.id][kind][project.sudo().name] += hours or 0.0
            managers |= project.sudo().user_id
        names = lambda d: ', '.join(sorted(d)) or None  # noqa: E731
        work_section = self._section(
            'trainee_work', _("Project work"),
            [_("Trainee name"), _("Projects"), _("Project hours"),
             _("Training projects"), _("Training project hours")],
            [[cell(e.name), cell(names(work[e.id]['delivery'])),
              cell(hours_of(sum(work[e.id]['delivery'].values())), num=True),
              cell(names(work[e.id]['training'])),
              cell(hours_of(sum(work[e.id]['training'].values())), num=True)]
             for e in trainees.sorted(lambda e: (e.name or '').lower())],
            note=_("%(first)s – %(last)s · Taken from the time entries of each "
                   "trainee. Projects are Implementation and AMC projects; "
                   "General projects are shown as training projects. Hours are "
                   "summed across the projects listed in each category.",
                   first=format_date(self.env, first),
                   last=format_date(self.env, report_date)))

        months = self._months(report_date)
        scores = defaultdict(lambda: [None] * len(months))
        for index, (start, end, _label) in enumerate(months):
            for review in self.env['ft.trainee.weekly.review'].sudo().search([
                    ('trainee_id', 'in', trainees.ids),
                    ('review_date', '>=', start), ('review_date', '<=', end),
                    ('pm_tl_recommendation', '!=', False)]):
                points = RECOMMENDATION_POINTS.get(review.pm_tl_recommendation, 0)
                scores[review.trainee_id.id][index] = (
                    scores[review.trainee_id.id][index] or 0) + points
        score_section = self._section(
            'trainee_scores', _("Monthly trainee scores"),
            [_("Trainee name")] + [label for _f, _l, label in months],
            [[cell(e.name)] + [cell(v, num=True) for v in scores[e.id]]
             for e in trainees.sorted(lambda e: (e.name or '').lower())
             if e.id in scores],
            note=_("Each month sums the points of the PM / TL Recommendation of "
                   "the weekly reviews dated in that calendar month. C1 = 100 "
                   "points · C2 = 50 points · C3 = 20 points · C4 = 0 points · "
                   "— = no review recorded."))
        intro = _("%s work hours are split between delivery projects and "
                  "training projects.", report_date.strftime('%B'))
        listed = trainees
        return self._payload('trainee', report_date, intro,
                             [work_section, score_section], limit,
                             cc_users=self._internal(listed.user_id | managers))

    # ------------------------------------------------------------------
    # 7. Marketing Insights (Marketing job positions + management)
    # ------------------------------------------------------------------
    @api.model
    def _build_marketing(self, report_date, company, limit):
        cell = self._cell
        tz = company._ft_daily_report_tz()
        first = month_start(report_date)
        utc_from, utc_to = self._utc_bounds(first, report_date, tz)
        Lead = self.env['crm.lead'].sudo().with_context(active_test=False)
        # Leads of the month: by their business "Created Date", else by the
        # record's creation. Converted leads are the same record with
        # type = opportunity.
        leads = Lead.search([
            '|',
            '&', ('lead_created_date', '>=', first), ('lead_created_date', '<=', report_date),
            '&', '&', ('lead_created_date', '=', False),
            ('create_date', '>=', utc_from), ('create_date', '<', utc_to)])
        sources = dict(Lead._fields['lead_source']._description_selection(self.env))
        paid = defaultdict(lambda: [0, 0])
        organic = defaultdict(lambda: [0, 0])
        for lead in leads:
            if lead.lead_source in PAID_SOURCES:
                slot = paid[(lead.cus_campaign_id, lead.lead_source)]
            else:
                slot = organic[lead.lead_source or False]
            slot[0] += 1
            slot[1] += lead.type == 'opportunity'
        rate = lambda v: ('%.1f%%' % (v[1] / v[0] * 100.0)) if v[0] else None  # noqa: E731
        symbol = company.currency_id.symbol or ''
        money = lambda amount: "%s%s" % (symbol, '{:,.0f}'.format(amount or 0.0))  # noqa: E731

        paid_items = sorted(paid.items(), key=lambda kv: (
            (kv[0][0].name or '').lower(), kv[0][1]))
        seen, spent_total = set(), 0.0
        paid_rows = []
        for (campaign, source), values in paid_items:
            # A campaign's budget is shown (and totalled) once.
            spent = None
            if campaign and campaign.id not in seen:
                seen.add(campaign.id)
                spent = campaign.amount or 0.0
                spent_total += spent
            paid_rows.append([
                cell(campaign.name or _("No campaign")), cell(sources.get(source, source)),
                cell(money(spent) if spent is not None else None, num=True),
                cell(values[0], num=True), cell(values[1], num=True),
                cell(rate(values), num=True)])
        paid_total = [sum(v[0] for v in paid.values()), sum(v[1] for v in paid.values())]
        paid_section = self._section(
            'paid', _("Paid campaigns"),
            [_("Campaign"), _("Source"), _("Amount spent"), _("Leads"),
             _("Opportunities"), _("Conversion")],
            paid_rows,
            note=_("Lead outcomes by campaign and source. Amount spent is the "
                   "campaign's budget (actual ad spend is not recorded)."),
            total=[cell(_("Paid total")), cell(''), cell(money(spent_total), num=True),
                   cell(paid_total[0], num=True), cell(paid_total[1], num=True),
                   cell(rate(paid_total), num=True)])
        organic_total = [sum(v[0] for v in organic.values()),
                         sum(v[1] for v in organic.values())]
        organic_section = self._section(
            'organic', _("Organic sources"),
            [_("Source"), _("Leads"), _("Opportunities"), _("Conversion")],
            [[cell(sources.get(source, _("Not set"))), cell(v[0], num=True),
              cell(v[1], num=True), cell(rate(v), num=True)]
             for source, v in sorted(organic.items(), key=lambda kv: -kv[1][0])],
            note=_("Conversion is the share of leads created this month that "
                   "became an opportunity by %s.", format_date(self.env, report_date)),
            total=[cell(_("Organic total")), cell(organic_total[0], num=True),
                   cell(organic_total[1], num=True), cell(rate(organic_total), num=True)])
        intro = _(
            "%(first)s – %(last)s · Paid campaigns generated %(paid)s lead(s) "
            "and organic sources generated %(organic)s.",
            first=format_date(self.env, first), last=format_date(self.env, report_date),
            paid=paid_total[0], organic=organic_total[0])
        return self._payload('marketing', report_date, intro,
                               [paid_section, organic_section], limit)

    # ------------------------------------------------------------------
    # 8. Resource Plan Analysis (developers: User Stories, QA: QA Activities)
    # ------------------------------------------------------------------
    @api.model
    def _plan_cell(self, value):
        """Average planned hours per working day, coloured by load."""
        color = (PLAN_GREY if value < 1 else PLAN_YELLOW if value < 6
                 else PLAN_GREEN if value <= 9 else PLAN_RED)
        return self._cell(self._hours(value), num=True, bg=color)

    @api.model
    def _build_resource_plan(self, report_date, company, limit):
        cell = self._cell
        first = monday_of(report_date)
        weeks = [first + timedelta(weeks=i) for i in range(PLAN_WEEKS)]
        last = weeks[-1] + timedelta(days=6)
        Planner = self.env['ft.pms.planner']
        tz = company._ft_daily_report_tz()
        utc_from, utc_to = self._utc_bounds(first, last, tz)
        # Developers are planned on User Stories, QA on Testing (QA Activity)
        # tasks. TL / PM activities are same-day tasks: not planned here.
        role_type = {'dev': 'user_story', 'qa': 'testing'}
        # Open tasks only: a completed (or cancelled) story is no longer
        # planned work.
        Task = self.env['project.task'].sudo()
        tasks = Task.search([
            ('user_ids', '!=', False), ('estimated', '>', 0),
            ('stage_id', 'not in', list(Task._ft_final_stage_ids())),
            ('state', 'not in', ('1_done', '1_canceled', '1_deployed')),
            ('project_id', '!=', False),
            ('task_type', 'in', list(role_type.values())),
            '|', '&', ('sprint_start_date', '>=', first), ('sprint_start_date', '<=', last),
            '&', '&', ('sprint_start_date', '=', False),
            ('date_deadline', '>=', utc_from), ('date_deadline', '<', utc_to)])
        bucket = self._bucket_of()
        # Role from the job position. Besides the PMS developer / QA
        # positions, any position named "... developer / engineer /
        # programmer" is a developer; a Technical Lead is listed as a
        # developer only when User Stories are planned on them.
        def plan_role(employee):
            role = bucket[employee.id]
            if role in role_type:
                return role
            job = self._job_name(employee)
            if role == 'trainee':
                if any(w in job for w in ('tester', 'testing', 'qa', 'quality')):
                    return 'qa'
                if any(w in job for w in ('developer', 'engineer', 'programmer')):
                    return 'dev'
            return 'dev_lead' if role == 'tl' else None

        employees, role_of = {}, {}
        for employee in self._employees():
            role = plan_role(employee)
            if role:
                employees[employee.user_id.id] = employee
                role_of[employee.user_id.id] = role
        # plan[(user id, project id)][week] = planned hours per working day:
        # the task estimate split equally between its assignees and spread
        # over the five working days of its week (planner rule).
        days_cache = {}

        def work_days(uid):
            # Scheduled working days per week of the person: the week days of
            # their working schedule (five when none is set).
            if uid not in days_cache:
                employee = employees.get(uid)
                calendar = employee.resource_calendar_id if employee else False
                days = len(set(calendar.attendance_ids.mapped('dayofweek'))) if calendar else 0
                days_cache[uid] = days or WORKING_DAYS
            return days_cache[uid]

        plan = defaultdict(lambda: [0.0] * PLAN_WEEKS)
        activities = defaultdict(set)   # (user id, project id) -> task ids
        for task in tasks:
            monday = Planner._pwf_task_monday(task)
            monday = monday_of(monday) if monday else None
            if monday not in weeks:
                continue
            for user in task.user_ids:
                share = ((task.estimated or 0.0) / len(task.user_ids)
                         / work_days(user.id))
                if (role_of.get(user.id) == 'dev_lead'
                        and task.task_type == 'user_story'):
                    role_of[user.id] = 'dev'
                if role_type.get(role_of.get(user.id)) == task.task_type:
                    key = (user.id, task.project_id.id)
                    plan[key][weeks.index(monday)] += share
                    activities[key].add(task.id)
        Project = self.env['project.project'].sudo().with_context(active_test=False)
        name = lambda uid: employees[uid].name or ''  # noqa: E731
        headers = ["W%s %s" % (i + 1, week.strftime('%d %b'))
                   for i, week in enumerate(weeks)]

        per_user = defaultdict(lambda: [0.0] * PLAN_WEEKS)
        per_user_tasks = defaultdict(set)
        per_project = defaultdict(lambda: [[0.0, set()] for _w in weeks])
        for (uid, pid), values in plan.items():
            per_user_tasks[uid] |= activities[(uid, pid)]
            for index, value in enumerate(values):
                per_user[uid][index] += value
                if value:
                    per_project[pid][index][0] += value
                    per_project[pid][index][1].add(uid)

        # Every developer / QA is listed, with zeros when nothing is planned.
        for uid, role in role_of.items():
            if role in role_type:
                per_user[uid]  # noqa: B018 - creates the empty row

        def people_section(role, key, title, who):
            return self._section(
                key, title, [who, _("Activity count")] + headers,
                [[cell(name(uid)), cell(len(per_user_tasks[uid]), num=True)]
                 + [self._plan_cell(v) for v in per_user[uid]]
                 for uid in sorted(per_user, key=lambda u: name(u).lower())
                 if role_of[uid] == role])

        def detail_section(role, key, title, who):
            return self._section(
                key, title,
                [who, _("Project"), _("PM"), _("Activity count")] + headers,
                [[cell(name(uid)), cell(Project.browse(pid).name),
                  cell(Project.browse(pid).user_id.name),
                  cell(len(activities[(uid, pid)]), num=True)]
                 + [self._plan_cell(v) for v in plan[(uid, pid)]]
                 for uid, pid in sorted(plan, key=lambda k: (
                     name(k[0]).lower(), (Project.browse(k[1]).name or '').lower()))
                 if role_of[uid] == role])

        project_section = self._section(
            'plan_projects', _("Project average across developers and QA"),
            [_("Project"), _("PM")] + headers,
            [[cell(Project.browse(pid).name), cell(Project.browse(pid).user_id.name)]
             + [self._plan_cell(total / len(people) if people else 0.0)
                for total, people in per_project[pid]]
             for pid in sorted(per_project,
                               key=lambda p: (Project.browse(p).name or '').lower())],
            note=_("Weekly cells show planned hours divided by each person's "
                   "scheduled working days (their working schedule; five "
                   "when none is set). Only open tasks are counted. Project averages are per person assigned to the "
                   "project that week. Developer plans use assigned User "
                   "Stories; QA plans use Testing (QA Activity) tasks. Activity "
                   "count = tasks planned in the twelve weeks."))
        intro = _(
            "Twelve-week staffing outlook · W1 begins %(first)s. W12 begins "
            "%(last)s.", first=format_date(self.env, weeks[0]),
            last=format_date(self.env, weeks[-1]))
        payload = self._payload('resource_plan', report_date, intro, [
            people_section('dev', 'plan_dev', _("Developer resource analysis | User Story plans"),
                           _("Developer")),
            people_section('qa', 'plan_qa', _("QA resource analysis | QA Activity plans"),
                           _("QA")),
            project_section,
            detail_section('dev', 'plan_dev_detail',
                           _("Developer assignment detail | User Story plans"),
                           _("Developer")),
            detail_section('qa', 'plan_qa_detail',
                           _("QA assignment detail | QA Activity plans"), _("QA")),
        ], limit)
        payload['legend'] = [
            (_("Grey   0 to <1 h"), PLAN_GREY), (_("Yellow   1 to <6 h"), PLAN_YELLOW),
            (_("Green   6 to 9 h"), PLAN_GREEN), (_("Red   Over 9 h"), PLAN_RED)]
        return payload

    # ------------------------------------------------------------------
    # 9. Timesheet Report (logged hours and approved hours per day)
    # ------------------------------------------------------------------
    @api.model
    def _build_timesheet(self, report_date, company, limit):
        cell, hours_of = self._cell, self._hours
        days = [report_date - timedelta(days=i) for i in range(TIMESHEET_DAYS)]
        index_of = {day: i for i, day in enumerate(days)}
        bucket = self._bucket_of()
        # Every employee with a PMS job position is listed, hours or not.
        employees = self._employees().filtered(lambda e: bucket[e.id])
        logged = {e: [0.0] * len(days) for e in employees}
        approved = {e: [0.0] * len(days) for e in employees}
        managers = defaultdict(set)
        for line in self.env['account.analytic.line'].sudo().search([
                ('project_id', '!=', False), ('employee_id', '!=', False),
                ('date', '>=', days[-1]), ('date', '<=', report_date)]):
            employee = line.employee_id
            if employee not in logged:
                logged[employee] = [0.0] * len(days)
                approved[employee] = [0.0] * len(days)
            hours = line.unit_amount or 0.0
            logged[employee][index_of[line.date]] += hours
            if line.ft_approval_state == 'approved':
                approved[employee][index_of[line.date]] += hours
            if line.project_id.sudo().user_id:
                managers[employee].add(line.project_id.sudo().user_id.name)

        def pm_name(employee):
            # PMs of the projects worked on in the period; else the manager.
            return ', '.join(sorted(managers[employee])) or employee.parent_id.name

        ordered = sorted(logged, key=lambda e: (e.name or '').lower())
        headers = ([_("Employee Name"), _("PM Name")]
                   + [day.strftime('%d %b') for day in days])

        def table(key, title, data, note):
            return self._section(
                key, title, headers,
                [[cell(e.name), cell(pm_name(e))]
                 + [cell(hours_of(h), num=True) for h in data[e]] for e in ordered],
                note=note,
                total=([cell(_("Total hours")), cell('')]
                       + [cell(hours_of(sum(data[e][i] for e in ordered)), num=True)
                          for i in range(len(days))]))

        intro = _(
            "Timesheet hours per employee from %(first)s through %(last)s, "
            "latest date first.", first=format_date(self.env, days[-1]),
            last=format_date(self.env, report_date))
        return self._payload('timesheet', report_date, intro, [
            table('ts_logged', _("Logged timesheet hours"), logged,
                  _("Total hours logged by each employee on each date, whatever "
                    "the approval status. PM Name: Project Manager(s) of the "
                    "projects worked on in the period, else the employee's "
                    "manager.")),
            table('ts_approved', _("Approved timesheet hours"), approved,
                  _("Only the hours of time entries whose Approval Status is "
                    "Approved.")),
        ], limit, cc_users=self._internal(
            self.env['hr.employee'].sudo().search(
                [('user_id', '!=', False)]).user_id))
