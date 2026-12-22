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

from odoo.addons.ft_sprint_management.models.week_utils import week_label

from .daily_report import BUG_FIX_RED_PCT, UTILISATION_MONTHS, month_start

DEV_WINDOW_DAYS = 30
PLAN_WEEKS = 12
WORKING_DAYS = 5
TIMESHEET_DAYS = 15  # working days (Mon-Fri) shown in the Timesheet e-mail, latest first
# PM / TL Recommendation of the weekly trainee review -> points.
RECOMMENDATION_POINTS = {'c1': 100, 'c2': 50, 'c3': 20, 'c4': 0}
# crm.lead.lead_source values that are paid advertising; the rest is organic.
PAID_SOURCES = ('meta', 'google_ads', 'linkedin')
LAKH = 100000.0
# Words of a job position that make it a Sales position.
SALES_WORDS = ('sales', 'business development')
# Resource plan colours (average planned hours per working day).
TOTAL_YELLOW = '#fff2b3'   # per-person total cells / rows
TS_RED = '#f8c4c0'         # Timesheet Report: no hours that day
TS_ORANGE = '#ffe0b3'      # Timesheet Report: below 9 hours
PLAN_GREY, PLAN_YELLOW, PLAN_GREEN, PLAN_RED = '#dfe2e6', '#ffe699', '#c6e9d0', '#f8bcc0'


def monday_of(day):
    return day - timedelta(days=day.weekday())


# Project Coordinators listed with the QA in the resource plan (first names).
QA_PLAN_COORDINATORS = ('ashitha', 'shweta')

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
        """Full amount with the Indian digit grouping, e.g. ₹12,50,000."""
        digits = "%d" % round(abs(amount or 0.0))
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while head:
            groups.insert(0, head[-2:])
            head = head[:-2]
        return "%s%s%s" % ('-' if (amount or 0.0) < 0 else '',
                           company.currency_id.symbol or '',
                           ','.join(groups + [tail]))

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
        # projects in the CLOSED stage are included too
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
        # highest Bug fix % first, developers without story hours last
        for data in sorted(dev.values(), key=lambda d: (
                not d['story'], -(d['bug'] / d['story'] if d['story'] else 0),
                d['name'].lower())):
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
                cell(hours_of(data['story'] + data['bug'] + data['internal']
                              + data['external']), num=True, bg=TOTAL_YELLOW),
                cell('%.0f%%' % pct if pct is not None else None,
                     red=(pct or 0) > BUG_FIX_RED_PCT, num=True)])
        dev_section = self._section(
            'developers', _("Developer activity"),
            [_("Developer"), _("User stories"), _("Story hours"), _("Bug fix h"),
             _("Internal h"), _("External h"), _("Reopened issues"),
             _("Reopen h"), _("Total h"), _("Bug fix %")],
            rows,
            note=_("User Story entries created after the task's First Development "
                   "Complete (and dated on or after that day) = bug fix hours; "
                   "all other User Story hours = story hours (matching Bug Fix "
                   "Hours on the task). Internal Call and External Call hours "
                   "are shown separately. Reopen hours are included in the "
                   "logged hours. Total h (yellow) = story + bug fix + internal "
                   "+ external hours. Sorted by Bug fix %% highest first. Bug "
                   "fix %% = bug fix hours ÷ story hours × 100; above %s%% "
                   "appears in red, a zero denominator displays a dash.",
                   BUG_FIX_RED_PCT))

        def lead_section(role, key, title, who, acts, hours):
            """One line per person and project: person A-Z, then the highest
            user story hours first, closed by a yellow total row per person."""
            data = {k: v for k, v in lead[role].items() if v['story'] or v['hours']}
            rows = []
            people = sorted({emp for emp, _p in data},
                            key=lambda e: (e.name or '').lower())
            for emp in people:
                own = sorted(((p, v) for (e, p), v in data.items() if e == emp),
                             key=lambda pv: (-pv[1]['story'], (pv[0].name or '').lower()))
                for project, v in own:
                    rows.append([
                        cell(emp.name), cell(project.name),
                        cell(len(v['stories']), num=True),
                        cell(hours_of(v['story']), num=True),
                        cell(len(v['acts']), num=True),
                        cell(hours_of(v['hours']), num=True),
                        cell(hours_of(v['story'] + v['hours']), num=True)])
                story = sum(v['story'] for _p, v in own)
                act = sum(v['hours'] for _p, v in own)
                rows.append([cell(value, num=True, bg=TOTAL_YELLOW) for value in (
                    _("%s – Total", emp.name), _("%s project(s)", len(own)),
                    sum(len(v['stories']) for _p, v in own), hours_of(story),
                    sum(len(v['acts']) for _p, v in own), hours_of(act),
                    hours_of(story + act))])
            return self._section(
                key, title,
                [who, _("Project name"), _("User stories"), _("User story hours"),
                 acts, hours, _("Total h")],
                rows,
                note=_("Sorted by name, then by user story hours (highest "
                       "first). The yellow row is the total of the person "
                       "across all projects; Total h = user story hours + "
                       "activity hours."))

        tl_section = lead_section('tl', 'tl_activity', _("TL activity"), _("TL name"),
                                  _("TL activities"), _("TL hours"))
        pm_section = lead_section('pm', 'pm_activity', _("PM activity"), _("PM name"),
                                  _("PM activities"), _("PM hours"))
        pm_section['note'] += ' ' + _(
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

        Executed: test cases set to Pass / Fail in the period (Executed By,
        or the Status history before it). Bugs: QA bugs reported.
        Sign-offs: regression (REG) sign-offs stamped on projects."""
        counts = defaultdict(lambda: [0, 0, 0])
        utc_from, utc_to = self._utc_bounds(first_day, last_day, tz)
        TestCase = self.env['qa_testapp.test_case'].sudo()
        executed = {(c.executed_by.id, c.project_id.id, c.id) for c in TestCase.search(
            [('executed_by', '!=', False), ('status', 'in', ('pass', 'fail')),
             ('executed_date', '>=', first_day),
             ('executed_date', '<=', last_day)])}
        # Executed By is stamped only since Nov 2026: earlier runs are read
        # from the Status history (changed to Pass / Fail, by whom, when).
        labels = [label for key, label in TestCase._fields['status'].selection
                  if key in ('pass', 'fail')]
        for value in self.env['mail.tracking.value'].sudo().search([
                ('field_id', '=', self.env['ir.model.fields']._get(
                    'qa_testapp.test_case', 'status').id),
                ('new_value_char', 'in', labels),
                ('mail_message_id.date', '>=', utc_from),
                ('mail_message_id.date', '<', utc_to)]):
            message = value.mail_message_id
            case = TestCase.browse(message.res_id).exists()
            if case and message.create_uid:
                executed.add((message.create_uid.id, case.project_id.id, case.id))
        for uid, pid, _case in executed:
            counts[(uid, pid)][0] += 1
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
    def _qa_testers(self):
        """{user id: name}: QA positions plus the Project Coordinators (they
        also test, raise bugs and execute test cases)."""
        bucket = self._bucket_of()
        return {e.user_id.id: e.name for e in self._employees().filtered(
            lambda e: bucket[e.id] == 'qa' or any(
                w in self._job_name(e)
                for w in ('coordinator', 'cordinator', 'co-ordinator')))}

    @api.model
    def _qa_activity_sections(self, start, report_date, tz, project_ids=None):
        """(QA activity by person, QA activity by person and project) for
        the period, closed projects included. ``project_ids``: only these
        projects (the Support e-mail passes its AMC projects)."""
        cell, hours_of = self._cell, self._hours
        utc_from, utc_to = self._utc_bounds(start, report_date, tz)
        # A coordinator has a row only where there is QA work of theirs.
        name_of = self._qa_testers()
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
                ('employee_id.user_id', 'in', list(name_of)), ('project_id', '!=', False),
                ('date', '>=', start), ('date', '<=', report_date)]):
            if self._line_class(line, tz, developer=False) == 'qa':
                data = rows[(line.employee_id.user_id.id, line.project_id.id)]
                data['hours'] += line.unit_amount or 0.0
                data['acts'].add(line.task_id.id)
        if project_ids is not None:
            keep = set(project_ids)
            rows = {k: v for k, v in rows.items() if k[1] in keep}
        # One line per person: the totals of all their projects.
        person = defaultdict(lambda: {'projects': set(), 'stories': set(),
                                      'acts': set(), 'hours': 0.0,
                                      'counts': [0, 0, 0]})
        for (uid, pid), v in rows.items():
            p = person[uid]
            p['projects'].add(pid)
            p['stories'] |= v['stories']
            p['acts'] |= v['acts']
            p['hours'] += v['hours']
            p['counts'] = [a + b for a, b in zip(p['counts'], v['counts'])]
        person_section = self._section(
            'qa_person', _("QA activity by person"),
            [_("QA name"), _("Projects"), _("User stories"), _("QA activities"),
             _("QA activity hours"), _("Test cases executed"), _("Bugs raised"),
             _("Sign-offs")],
            [[cell(name_of[uid]), cell(len(p['projects']), num=True),
              cell(len(p['stories']), num=True), cell(len(p['acts']), num=True),
              cell(hours_of(p['hours']), num=True)]
             + [cell(v, num=True) for v in p['counts']]
             for uid, p in sorted(person.items(), key=lambda kv: name_of[kv[0]].lower())],
            note=_("Totals of each QA person across all projects (closed "
                   "projects included); the table below breaks them down by "
                   "project."))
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
                   "on the Executed Date. Closed projects are included."))
        return person_section, activity_section

    @api.model
    def _build_qa(self, report_date, company, limit):
        cell = self._cell
        tz = company._ft_daily_report_tz()
        start = report_date - timedelta(days=DEV_WINDOW_DAYS - 1)
        person_section, activity_section = self._qa_activity_sections(
            start, report_date, tz)
        name_of = self._qa_testers()
        months = self._months(report_date)
        per_user = defaultdict(lambda: [[0, 0] for _m in months])
        for index, (first, last, _label) in enumerate(months):
            for (uid, _pid), values in self._qa_counts(first, last, tz).items():
                if uid in name_of:
                    per_user[uid][index][0] += values[0]
                    per_user[uid][index][1] += values[1]
        ordered = sorted(per_user, key=lambda u: name_of[u].lower())
        headers = [_("QA name")] + [label for _f, _l, label in months]

        def month_section(key, title, i, note):
            return self._section(
                key, title, headers,
                [[cell(name_of[uid])] + [cell(v[i], num=True) for v in per_user[uid]]
                 for uid in ordered],
                note=note,
                total=[cell(_("Total"))] + [
                    cell(sum(per_user[u][m][i] for u in ordered), num=True)
                    for m in range(len(months))])

        executed_section = month_section(
            'qa_months_executed', _("Six-month QA performance | Test cases executed"), 0,
            _("Test cases executed (status set to Pass / Fail) per month, "
              "summed across projects (closed projects included). A test case "
              "counts once per tester per month."))
        bugs_section = month_section(
            'qa_months_bugs', _("Six-month QA performance | Bugs raised"), 1,
            _("Bugs raised per month, summed across projects (closed projects "
              "included)."))
        intro = _("Rolling %(days)s days from %(start)s through %(end)s, inclusive.",
                  days=DEV_WINDOW_DAYS, start=format_date(self.env, start),
                  end=format_date(self.env, report_date))
        return self._payload('qa', report_date, intro,
                             [person_section, activity_section,
                              executed_section, bugs_section], limit)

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
        lead_url = lambda l: "%s/odoo/crm/%s" % (self._base_url(), l.id)  # noqa: E731
        exec_name = lambda l: (l.user_id.name or '').lower()  # noqa: E731
        # Later pipeline stages first; inside a stage the earliest expected
        # closing date first (used for the totals of the intro too).
        open_leads = open_leads.sorted(key=lambda l: (
            -(l.stage_id.sequence or 0), l.stage_id.id,
            l.date_deadline or far, l.id))

        def lead_table(key, title, leads, note, red_date=False):
            """Sales executive A-Z, a yellow total row per executive and a
            grand total of the amounts."""
            rows = []
            for user in sorted(set(leads.mapped('user_id')) | (
                    {self.env['res.users']} if leads.filtered(lambda l: not l.user_id) else set()),
                    key=lambda u: (not u, (u.name or '').lower())):
                own = leads.filtered(lambda l: l.user_id == user)
                for l in own:
                    rows.append([
                        cell(l.name, url=lead_url(l)), cell(l.user_id.name),
                        cell(l.stage_id.name),
                        cell(self._lakh(l.expected_revenue, company), num=True),
                        cell(format_date(self.env, l.date_deadline) if l.date_deadline else None,
                             red=red_date and l.date_deadline and l.date_deadline < report_date),
                        cell(l.next_action)])
                rows.append([cell(v, num=n, bg=TOTAL_YELLOW) for v, n in (
                    (_("%s – Total", user.name or _("Unassigned")), False),
                    (_("%s opportunity(ies)", len(own)), False), ('', False),
                    (self._lakh(sum(own.mapped('expected_revenue')), company), True),
                    ('', False), ('', False))])
            return self._section(
                key, title,
                [_("Opportunity name"), _("Sales executive"), _("Status"),
                 _("Amount"), _("Expected closing"), _("Next step")],
                rows, note=note,
                total=[cell(_("Total")), cell(_("%s opportunity(ies)", len(leads))),
                       cell(''),
                       cell(self._lakh(sum(leads.mapped('expected_revenue')), company),
                            num=True),
                       cell(''), cell('')])

        pipeline = lead_table(
            'pipeline', _("Opportunity pipeline"),
            open_leads.sorted(key=lambda l: (
                exec_name(l), -(l.stage_id.sequence or 0), l.stage_id.id,
                l.date_deadline or far, l.id)),
            _("Sorted by sales executive, then stage (later stages first) and "
              "the earliest expected closing date. The yellow row is the total "
              "of the executive."))

        first_day = month_start(report_date)
        last_day = first_day + relativedelta(months=1, days=-1)
        month_name = format_date(self.env, report_date, date_format='MMMM y')
        closing = lead_table(
            'closing_month', _("Expected to close in %s", month_name),
            open_leads.filtered(
                lambda l: l.date_deadline and l.date_deadline <= last_day
            ).sorted(key=lambda l: (exec_name(l), l.date_deadline, l.id)),
            _("Open opportunities whose expected closing date is on or before "
              "%s, by sales executive. A date in red is already overdue. The "
              "yellow row is the total of the executive.",
              format_date(self.env, last_day)),
            red_date=True)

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
             + [cell("%s / %s" % (count, self._lakh(value, company)), num=True)
                for count, value in values]
             for user, values in sorted(
                 per_user.items(), key=lambda kv: (kv[0].name or '').lower())],
            note=_("Each monthly cell shows Closed Won count / value in "
                   "%(currency)s. %(mtd)s = %(first)s – %(last)s; the "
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
        # Per owner: open pipeline expected to close from this month to the
        # end of the 6th month after it (one total, no monthly breakup).
        horizon = first_day + relativedelta(months=7, days=-1)
        window = open_leads.filtered(
            lambda l: l.date_deadline and first_day <= l.date_deadline <= horizon)
        owners = sorted(set(window.mapped('user_id')),
                        key=lambda u: (not u, (u.name or '').lower()))
        owner_total = self._section(
            'pipeline_owner', _("Pipeline value by owner | %(first)s – %(last)s",
                                first=format_date(self.env, first_day, date_format='MMM y'),
                                last=format_date(self.env, horizon, date_format='MMM y')),
            [_("Owner"), _("Opportunities"), _("Pipeline value")],
            [[cell(user.name or _("Unassigned")),
              cell(len(own), num=True),
              cell(self._lakh(sum(own.mapped('expected_revenue')), company), num=True)]
             for user in owners
             for own in [window.filtered(lambda l, u=user: l.user_id == u)]],
            note=_("Open opportunities whose expected closing date falls between "
                   "%(first)s and %(last)s (this month and the next 6 months).",
                   first=format_date(self.env, first_day),
                   last=format_date(self.env, horizon)),
            total=[cell(_("Total")), cell(len(window), num=True),
                   cell(self._lakh(sum(window.mapped('expected_revenue')), company),
                        num=True)])
        return self._payload('sales', report_date, intro,
                             [owner_total, pipeline, closing, won, closures], limit)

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
        # Delivery = Implementation and AMC projects; training = General
        # projects (for trainees only).
        work = {e.id: {'delivery': defaultdict(float), 'training': defaultdict(float)}
                for e in trainees}
        managers = self.env['res.users']
        for employee, project, hours in self.env['account.analytic.line'].sudo()._read_group(
                # project work from the very beginning, not the month only
                [('employee_id', 'in', trainees.ids), ('project_id', '!=', False),
                 ('date', '<=', report_date)],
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
            note=_("All time entries of each trainee from the start, through "
                   "%s. Projects are Implementation and AMC projects; General "
                   "projects are shown as training projects. Hours are summed "
                   "across the projects listed in each category.",
                   format_date(self.env, report_date)))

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
        intro = _("Work hours since the start are split between delivery "
                  "projects and training projects.")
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
        # the last 30 days, today included (not the calendar month)
        first = report_date - timedelta(days=DEV_WINDOW_DAYS - 1)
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
        rate = lambda v: ('%.0f%%' % (v[1] / v[0] * 100.0)) if v[0] else None  # noqa: E731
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
            note=_("Conversion is the share of leads created in the last %(days)s "
                   "days that became an opportunity by %(day)s.",
                   days=DEV_WINDOW_DAYS, day=format_date(self.env, report_date)),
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
            # Only these Project Coordinators are planned as QA.
            if (employee.name or '').strip().lower().split(' ')[0] in QA_PLAN_COORDINATORS:
                return 'qa'
            if role == 'trainee':
                if any(w in job for w in ('tester', 'testing', 'qa', 'quality')):
                    return 'qa'
                if any(w in job for w in ('developer', 'engineer', 'programmer')):
                    return 'dev'
            return 'dev_lead' if role == 'tl' else None

        # External testers / developers (Bug Only groups) are not planned.
        external = set()
        for xmlid in ('qa_testapp.group_qa_bug_only',
                      'qa_testapp.group_qa_external_developer'):
            group = self.env.ref(xmlid, raise_if_not_found=False)
            external |= set(group.sudo().user_ids.ids) if group else set()
        employees, role_of = {}, {}
        for employee in self._employees():
            if employee.user_id.id in external or 'external' in self._job_name(employee):
                continue
            role = plan_role(employee)
            if role:
                employees[employee.user_id.id] = employee
                role_of[employee.user_id.id] = role
        # plan[(user id, project id)][week] = planned hours per working day:
        # the task estimate split equally between its assignees, divided by
        # the Working Days of its week (Weeks menu; 5 when not set).
        week_days = {w.start_date: w.working_days or WORKING_DAYS
                     for w in self.env['qa_testapp.sprint'].sudo().search(
                         [('start_date', 'in', weeks)])}
        plan = defaultdict(lambda: [0.0] * PLAN_WEEKS)
        activities = defaultdict(set)   # (user id, project id) -> task ids
        for task in tasks:
            monday = Planner._pwf_task_monday(task)
            monday = monday_of(monday) if monday else None
            if monday not in weeks:
                continue
            for user in task.user_ids:
                share = ((task.estimated or 0.0) / len(task.user_ids)
                         / week_days.get(monday, WORKING_DAYS))
                if (role_of.get(user.id) == 'dev_lead'
                        and task.task_type == 'user_story'):
                    role_of[user.id] = 'dev'
                if role_type.get(role_of.get(user.id)) == task.task_type:
                    key = (user.id, task.project_id.id)
                    plan[key][weeks.index(monday)] += share
                    activities[key].add(task.id)
        Project = self.env['project.project'].sudo().with_context(active_test=False)
        name = lambda uid: employees[uid].name or ''  # noqa: E731
        pm = lambda pid: (Project.browse(pid).user_id.name or '')  # noqa: E731
        headers = [week_label(week) for week in weeks]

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

        def detail_section(role, key, title, who, project_type=None):
            """Person A-Z, then PM A-Z, then project."""
            keys = [k for k in plan if role_of[k[0]] == role and (
                not project_type
                or Project.browse(k[1]).ft_project_type == project_type)]
            return self._section(
                key, title,
                [who, _("Project"), _("PM"), _("Activity count")] + headers,
                [[cell(name(uid)), cell(Project.browse(pid).name), cell(pm(pid)),
                  cell(len(activities[(uid, pid)]), num=True)]
                 + [self._plan_cell(v) for v in plan[(uid, pid)]]
                 for uid, pid in sorted(keys, key=lambda k: (
                     name(k[0]).lower(), not pm(k[1]), pm(k[1]).lower(),
                     (Project.browse(k[1]).name or '').lower()))])

        project_section = self._section(
            'plan_projects', _("Project average across developers and QA"),
            [_("Project"), _("PM")] + headers,
            [[cell(Project.browse(pid).name), cell(pm(pid))]
             + [self._plan_cell(total / len(people) if people else 0.0)
                for total, people in per_project[pid]]
             for pid in sorted(per_project, key=lambda p: (
                 not pm(p), pm(p).lower(), (Project.browse(p).name or '').lower()))],
            note=_("Cells show the average planned hours per working day: the "
                   "planned hours of the week divided by the Working Days of "
                   "that week (Weeks menu, 5 by default). Only open tasks are "
                   "counted. Project averages are per person assigned to the "
                   "project that week, sorted by PM. Developer plans use "
                   "assigned User Stories; QA plans use Testing (QA Activity) "
                   "tasks. Activity count = tasks planned in the twelve weeks."))
        intro = _("Twelve-week staffing outlook.")
        payload = self._payload('resource_plan', report_date, intro, [
            people_section('dev', 'plan_dev', _("Developer resource analysis | User Story plans"),
                           _("Developer")),
            people_section('qa', 'plan_qa', _("QA resource analysis | QA Activity plans"),
                           _("QA")),
            project_section,
            detail_section('dev', 'plan_dev_detail_impl',
                           _("Developer assignment detail | User Story plans | "
                             "Implementation projects"),
                           _("Developer"), 'implementation'),
            detail_section('dev', 'plan_dev_detail_amc',
                           _("Developer assignment detail | User Story plans | "
                             "AMC projects"),
                           _("Developer"), 'amc'),
            detail_section('qa', 'plan_qa_detail',
                           _("QA assignment detail | QA Activity plans"), _("QA")),
        ], limit)
        payload['legend'] = [
            (_("Grey   0 to <1 h"), PLAN_GREY), (_("Yellow   1 to <6 h"), PLAN_YELLOW),
            (_("Green   6 to 9 h"), PLAN_GREEN), (_("Red   Over 9 h"), PLAN_RED)]
        payload['legend_top'] = True   # colour code above the tables
        return payload

    # ------------------------------------------------------------------
    # 9. Timesheet Report (logged hours and approved hours per day)
    # ------------------------------------------------------------------
    @api.model
    def _build_timesheet(self, report_date, company, limit):
        cell, hours_of = self._cell, self._hours
        # the last TIMESHEET_DAYS working days (Monday to Friday)
        days, day = [], report_date
        while len(days) < TIMESHEET_DAYS:
            if day.weekday() < 5:
                days.append(day)
            day -= timedelta(days=1)
        index_of = {day: i for i, day in enumerate(days)}
        bucket = self._bucket_of()
        # Every employee with a PMS job position is listed, hours or not.
        employees = self._employees().filtered(lambda e: bucket[e.id])
        submitted = {e: [0.0] * len(days) for e in employees}
        approved = {e: [0.0] * len(days) for e in employees}
        by_pm = defaultdict(lambda: [0.0] * len(days))   # (employee, approver)
        for line in self.env['account.analytic.line'].sudo().search([
                ('project_id', '!=', False), ('employee_id', '!=', False),
                ('date', '>=', days[-1]), ('date', '<=', report_date)]):
            employee = line.employee_id
            if line.date not in index_of:   # Saturday / Sunday entry
                continue
            if employee not in submitted:
                submitted[employee] = [0.0] * len(days)
                approved[employee] = [0.0] * len(days)
            if line.ft_approval_state == 'rejected':   # listed, but not counted
                continue
            hours = line.unit_amount or 0.0
            i = index_of[line.date]
            submitted[employee][i] += hours
            if line.ft_approval_state == 'approved':
                approved[employee][i] += hours
                by_pm[(employee, line.ft_approved_by_id)][i] += hours

        # hours:minutes, as Odoo shows time (8.5 -> 8:30)
        def hours_of(h):
            minutes = int(round((h or 0.0) * 60))
            return '%d:%02d' % divmod(minutes, 60)
        # 0 / blank: red; below 9 hours: light orange; 9 and more: no colour
        day_cell = lambda h: cell(hours_of(h), num=True, bg=(  # noqa: E731
            TS_RED if round((h or 0.0) * 60) <= 0 else TS_ORANGE if round(h * 60) < 540 else None))
        ordered = sorted(submitted, key=lambda e: (e.name or '').lower())
        day_headers = [day.strftime('%d') for day in days]

        def table(key, title, data, note):
            return self._section(
                key, title, [_("Employee Name")] + day_headers,
                [[cell(e.name)] + [day_cell(h) for h in data[e]]
                 for e in ordered],
                note=note,
                total=[cell(_("Total hours"))]
                + [cell(hours_of(sum(data[e][i] for e in ordered)), num=True)
                   for i in range(len(days))])

        pm_keys = sorted(by_pm, key=lambda k: (
            (k[0].name or '').lower(), not k[1], (k[1].name or '').lower()))
        pm_section = self._section(
            'ts_approved_pm', _("Approved by PM"),
            [_("Employee Name"), _("PM Name")] + day_headers,
            [[cell(e.name), cell(u.name)] + [day_cell(h) for h in by_pm[(e, u)]]
             for e, u in pm_keys],
            note=_("Approved hours of each employee split by the PM who "
                   "approved them (Reviewed By): one line per employee and PM."),
            total=[cell(_("Total hours")), cell('')]
            + [cell(hours_of(sum(by_pm[k][i] for k in pm_keys)), num=True)
               for i in range(len(days))])

        intro = _(
            "Timesheet hours (hours:minutes) per employee for the last %(count)s working days "
            "(Monday to Friday), %(first)s through %(last)s, latest date "
            "first.", count=len(days), first=format_date(self.env, days[-1]),
            last=format_date(self.env, days[0]))
        payload = self._payload('timesheet', report_date, intro, [
            table('ts_submitted', _("Submitted hours"), submitted,
                  _("Hours submitted by each employee on each date, pending "
                    "and approved. Rejected hours are not counted.")),
            table('ts_approved', _("Approved hours"), approved,
                  _("Only the hours of time entries whose Approval Status is "
                    "Approved.")),
            pm_section,
        ], limit, cc_users=self._internal(
            self.env['hr.employee'].sudo().search(
                [('user_id', '!=', False)]).user_id))
        payload['legend'] = [(_("Red   0 hours / blank"), TS_RED),
                             (_("Light orange   below 9 h"), TS_ORANGE)]
        payload['legend_top'] = True
        return payload
