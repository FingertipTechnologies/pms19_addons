import math
import io
import logging
from collections import defaultdict
from datetime import datetime, timedelta

import pytz
from dateutil.relativedelta import relativedelta

from odoo import Command, _, api, fields, models, modules
from odoo.tools.misc import format_date

_logger = logging.getLogger(__name__)

LOG_MODEL = 'ft.pms.daily.report.log'

# One consolidated e-mail per day and report type. Each type has a
# ``_build_<type>`` method returning the payload of ONE consolidated e-mail.
REPORT_TYPES = [
    ('implementation', 'Implementation Project Insights'),
    ('support', 'Support Project Insights'),
    ('development', 'Development Team Insights'),
    ('qa', 'Quality Assurance Insights'),
    ('sales', 'Sales Insights'),
    ('trainee', 'Trainee Performance'),
    ('marketing', 'Marketing Insights'),
    ('resource_plan', 'Resource Plan Analysis'),
    ('timesheet', 'Timesheet Report'),
    ('payment_milestone', 'Payment Milestones (Upcoming & Overdue)'),
]
# Always in CC of every daily e-mail, whatever the recipient configuration.
MANDATORY_CC = ('shebin@fingertipplus.com', 'rashidha@fingertipplus.com',
                'finance@fingertipplus.com')
REPORT_MANDATORY_CC = {
    'payment_milestone': ('naveen.kumar@fingertipplus.com',),
}
CONFIG_MODEL = 'ft.pms.daily.report.config'
BUG_FIX_RED_PCT = 10      # Bug fix % above this is highlighted
UTILISATION_MONTHS = 6    # current month to date + the five before it
QA_WINDOW_DAYS = 30       # QA activity tables of the Support e-mail


def month_start(day):
    return day.replace(day=1)


class FtPmsDailyReport(models.AbstractModel):
    """Builds and sends the daily PMS e-mails (see REPORT_TYPES).

    Every e-mail is a list of tables built here and rendered by the single
    generic ``email_body`` template. The Implementation stage figures come
    from ft.project.stage.line.get_dashboard_matrix and the AMC task rows
    from ft.amc.overdue.dashboard.get_dashboard_data, both with their
    dashboard defaults (closed projects / completed tasks excluded), so the
    e-mails agree with the boards. Everything runs under sudo so the content
    never depends on who triggers the send (the cron runs as OdooBot).
    """
    _name = 'ft.pms.daily.report'
    _description = 'PMS Daily Insight E-mails'

    # ------------------------------------------------------------------
    # Context helpers
    # ------------------------------------------------------------------
    @api.model
    def _report_company(self):
        return (self.env.ref('base.main_company', raise_if_not_found=False)
                or self.env.company)

    @api.model
    def _report_date(self, company=None):
        company = company or self._report_company()
        return datetime.now(company._ft_daily_report_tz()).date()

    @api.model
    def _base_url(self):
        return (self.env['ir.config_parameter'].sudo().get_param('web.base.url')
                or '').rstrip('/')

    @api.model
    def _project_url(self, project_id):
        return "%s/odoo/project/%s" % (self._base_url(), project_id)

    @api.model
    def _task_url(self, project_id, task_id):
        return "%s/odoo/project/%s/tasks/%s" % (self._base_url(), project_id, task_id)

    # ------------------------------------------------------------------
    # Data (reused from the dashboards)
    # ------------------------------------------------------------------
    @api.model
    def _collect_implementation(self):
        """{project.project: row} for every live Implementation project."""
        matrix = self.env['ft.project.stage.line'].sudo().get_dashboard_matrix(
            {'include_closed': False})
        stage_name = {str(s['id']): s['name'] for s in matrix['stages']}
        stage_seq = {str(s['id']): s['sequence'] for s in matrix['stages']}
        Project = self.env['project.project'].sudo().with_context(active_test=False)
        projects = Project.browse([p['project_id'] for p in matrix['projects']])
        projects.fetch(['name', 'user_id', 'technical_lead_id', 'stage_id'])
        # only Implementation projects that are not in the CLOSED stage
        closed = {stage.id: stage._ft_stage_key() == 'closed'
                  for stage in projects.stage_id}
        keep = set(projects.filtered(
            lambda p: p.ft_project_type == 'implementation'
            and not closed.get(p.stage_id.id)).ids)
        matrix['projects'] = [p for p in matrix['projects']
                              if p['project_id'] in keep]
        # Red = CURRENTLY overdue only: a stage the project has not reached
        # yet whose planned date (extensions included) has passed. A stage
        # that was late in the past, or whose date has since been moved to a
        # future day, still counts in Overdue Days but is not highlighted.
        # Stages before the current one that were skipped are not overdue.
        today = self._report_date()
        rows = {}
        for data in matrix['projects']:
            project = Project.browse(data['project_id'])
            current_seq = stage_seq.get(str(data['current_stage_id'] or ''))
            overdue_cells = []
            for key, cell in data['cells'].items():
                planned = fields.Date.to_date(cell.get('planned_date') or False)
                if (planned and planned < today
                        and not cell.get('actual_entry_date')
                        and (current_seq is None
                             or stage_seq.get(key, 0) > current_seq)):
                    overdue_cells.append((key, (today - planned).days))
            overdue_cells.sort(key=lambda kc: (stage_seq.get(kc[0], 0), kc[0]))
            current_key = (str(data['current_stage_id'])
                           if data['current_stage_id'] else '')
            # Next Target Date: planned date of the first stage after the
            # current one that the project has not reached yet.
            upcoming = sorted(
                (stage_seq.get(key, 0), cell['planned_date'])
                for key, cell in data['cells'].items()
                if cell.get('planned_date') and not cell.get('reached')
                and not cell.get('actual_entry_date')
                and (current_seq is None or stage_seq.get(key, 0) > current_seq))
            next_target = fields.Date.to_date(upcoming[0][1]) if upcoming else None
            rows[project] = {
                'project_id': project.id,
                'name': data['project_name'],
                'url': self._project_url(project.id),
                'manager': project.user_id.name or '',
                'tech_lead': project.technical_lead_id.name or '',
                'current_stage': (stage_name.get(current_key)
                                  or project.stage_id.name or ''),
                'next_target': (format_date(self.env, next_target)
                                if next_target else ''),
                'total_days_worked': data['total_days_worked'],
                # Overdue Days: the dashboard figure (delay of the stages
                # already worked) or, when later, how long the project has
                # been behind its plan - the days since the oldest planned
                # date of a stage it has not reached. Never 0 next to a
                # list of overdue stages.
                'total_overdue_days': max(
                    [data['total_overdue_days'] or 0]
                    + [days for _key, days in overdue_cells]),
                'is_overdue': bool(overdue_cells),
                'overdue_stages': ', '.join(
                    "%s · %s days" % (stage_name.get(key, key), days)
                    for key, days in overdue_cells),
            }
        return rows

    @api.model
    def _collect_amc(self):
        """{project.project: [task rows]} for every open task of a live AMC
        project, in the dashboard's order (most overdue first)."""
        data = self.env['ft.amc.overdue.dashboard'].sudo().get_dashboard_data(
            {'include_closed': False, 'overdue_only': False})
        # Red = CURRENTLY overdue only: the task's CURRENT deadline has
        # passed. The dashboard counts from the ORIGINAL deadline, so a task
        # whose deadline was moved to a future day stayed red there; here it
        # is on track again. Overdue Days are counted from the current
        # deadline for the same reason.
        today = self._report_date()
        by_project_id = defaultdict(list)
        for row in data['rows']:
            row = dict(row)
            row['project_url'] = self._project_url(row['project_id'])
            row['task_url'] = self._task_url(row['project_id'], row['id'])
            deadline = fields.Date.to_date(row.get('deadline'))
            row['is_overdue'] = bool(deadline) and deadline < today
            row['overdue_days'] = (today - deadline).days if row['is_overdue'] else None
            by_project_id[row['project_id']].append(row)
        Project = self.env['project.project'].sudo()
        projects = Project.browse(list(by_project_id))
        projects.fetch(['name', 'user_id', 'technical_lead_id'])
        return {project: by_project_id[project.id] for project in projects}

    # ------------------------------------------------------------------
    # Generic table helpers (every e-mail is a list of sections, each one a
    # table of cells, rendered by the single ``email_body`` template)
    # ------------------------------------------------------------------
    @api.model
    def _cell(self, value, red=False, url=None, num=False, bg=None):
        if value is None or value is False or value == '':
            value = '—'
        elif isinstance(value, float):   # whole numbers (Timesheet passes text)
            value = self._hours(value)
        return {'v': value if isinstance(value, str) else str(value),
                'red': bool(red), 'url': url, 'num': num, 'bg': bg}

    @api.model
    def _hours(self, value):
        """Rounded to a whole number, half up: 12.46 -> '12', 12.5 -> '13'.
        Only the Timesheet Report keeps decimals (its own format)."""
        value = value or 0.0
        return '%d' % (math.floor(abs(value) + 0.5) * (1 if value >= 0 else -1))

    @api.model
    def _section(self, key, title, headers, rows, note=None, total=None,
                 row_red=None):
        """``rows``/``total``: lists of _cell dicts; ``row_red``: one bool
        per row (whole line highlighted)."""
        return {'key': key, 'title': title, 'headers': headers, 'rows': rows,
                'note': note, 'total': total,
                'row_red': row_red or [False] * len(rows), 'attach': False}

    @api.model
    def _payload(self, report_type, report_date, intro, sections, limit,
                 counts=None, cc_users=None):
        """One consolidated e-mail. ``cc_users``: people of the report itself
        (the Project Managers of the projects listed) put in CC on top of
        the configured job roles."""
        return {
            'user_name': _("Team"),
            'report_type': report_type,
            'title': dict(REPORT_TYPES)[report_type],
            'report_date': report_date,
            'date_str': format_date(self.env, report_date),
            'intro': intro,
            'sections': sections,  # empty tables are shown as "No records."
            'row_limit': limit,
            'counts': counts or {},
            'cc_users': cc_users or self.env['res.users'],
            'legend': [],  # [(label, colour)] shown under the tables
            'legend_top': False,  # True: the legend is shown above the tables
            # rounded table corners everywhere except the Timesheet grid
            'rounded': report_type != 'timesheet',
        }

    @api.model
    def _internal(self, users):
        return users.filtered(lambda u: u.active and not u.share)

    # ------------------------------------------------------------------
    # Hours classification (Task Type / Task Status saved on the time entry)
    # ------------------------------------------------------------------
    @api.model
    def _line_class(self, line, tz, developer=True):
        """'story' / 'bug' / 'internal' / 'external' / 'pm' / 'tl' / 'qa' /
        'other' for one time entry.

        User Story (developers only): matches project.task.ft_bug_fix_hours —
        entries created after the task's First Development Complete (and dated
        on or after that local day) are bug fix hours; all other developer
        User Story hours are story hours. Other roles' time on a user story
        is always story time."""
        task = line.task_id
        task_type = line.ft_entry_task_type or (task.task_type if task else False)
        if task_type == 'user_story':
            if not developer:
                return 'story'
            cutoff = task.ft_first_development_complete if task else False
            if (cutoff and line.create_date and line.create_date > cutoff
                    and line.date and line.date >= (
                        pytz.utc.localize(cutoff).astimezone(tz).date())):
                return 'bug'
            return 'story'
        return {'internal_call': 'internal', 'external_call': 'external',
                'pm_activity': 'pm', 'tl_activity': 'tl',
                'testing': 'qa'}.get(task_type, 'other')

    @api.model
    def _developer_employee_ids(self):
        return set(self.env['hr.employee'].sudo().with_context(active_test=False).search(
            []).filtered(lambda e: self._job_bucket(
                e.job_id, self._job_name(e)) == 'dev').ids)

    # ------------------------------------------------------------------
    # 1. Implementation Project Insights (every live Implementation project)
    # ------------------------------------------------------------------
    @api.model
    def _collect_project_hours(self, projects, tz):
        """{project.id: hours dict}, project to date. Every time entry is
        counted once, in the class of _line_class."""
        keys = ('story', 'bug', 'internal', 'external', 'other')
        result = {p.id: dict({k: 0.0 for k in keys},
                             estimated=p.estimated or 0.0, actual=0.0)
                  for p in projects}
        if not projects:
            return result
        developers = self._developer_employee_ids()
        lines = self.env['account.analytic.line'].sudo().search(
            [('project_id', 'in', projects.ids)])
        for line in lines:
            data = result[line.project_id.id]
            hours = line.unit_amount or 0.0
            kind = self._line_class(line, tz, line.employee_id.id in developers)
            data['actual'] += hours
            data[kind if kind in keys else 'other'] += hours
        for data in result.values():
            data['balance'] = data['estimated'] - data['actual']
            data['bug_pct'] = (data['bug'] / data['story'] * 100.0
                               if data['story'] else None)
        return result

    @api.model
    def _collect_open_tickets(self, projects, today, tz):
        """{project.id: [ticket rows]}: helpdesk tickets not yet resolved,
        closed or cancelled."""
        rows = defaultdict(list)
        if not projects:
            return rows
        Ticket = self.env['ft.helpdesk.ticket'].sudo()
        states = dict(Ticket._fields['state']._description_selection(self.env))
        tickets = Ticket.search([
            ('project_id', 'in', projects.ids),
            ('state', 'not in', ('resolved', 'closed', 'cancelled')),
        ])
        for ticket in tickets:
            due = (pytz.utc.localize(ticket.due_date).astimezone(tz).date()
                   if ticket.due_date else None)
            overdue = (today - due).days if due and due < today else 0
            created = (pytz.utc.localize(ticket.create_date).astimezone(tz).date()
                       if ticket.create_date else today)
            rows[ticket.project_id.id].append({
                'no': ticket.ticket_no or str(ticket.id),
                'project': ticket.project_id.name,
                'name': ticket.name or '',
                'assignee': ticket.assigned_user_id.name or '',
                'state': states.get(ticket.state, ticket.state or ''),
                'due': format_date(self.env, due) if due else '',
                'overdue': overdue,
                'age': max((today - created).days, 0),
            })
        return rows

    @api.model
    def _build_implementation(self, report_date, company, limit):
        cell, hours_of = self._cell, self._hours
        tz = company._ft_daily_report_tz()
        impl = self._collect_implementation()
        Project = self.env['project.project'].sudo().with_context(active_test=False)
        projects = Project.browse([p.id for p in impl])
        hours = self._collect_project_hours(projects, tz)
        tickets = self._collect_open_tickets(projects, report_date, tz)

        # Project Manager A-Z, then the most overdue project first
        rows = sorted(impl.values(), key=lambda r: (
            not r['manager'], r['manager'].lower(),
            -r['total_overdue_days'], r['name'].lower()))
        # Project hours: highest Bug fix % first, projects without one last
        hour_rows = sorted(rows, key=lambda r: (
            hours[r['project_id']]['bug_pct'] is None,
            -(hours[r['project_id']]['bug_pct'] or 0), r['name'].lower()))
        ticket_rows = sorted(
            (t for r in rows for t in tickets.get(r['project_id'], [])),
            key=lambda t: (-t['overdue'], t['project'].lower(), t['no']))
        overdue_projects = [r for r in rows if r['is_overdue']]
        overdue_tickets = [t for t in ticket_rows if t['overdue']]
        sections = [
            self._section(
                'implementation', _("Implementation projects"),
                [_("Project"), _("Project manager"), _("Technical lead"),
                 _("Current stage"), _("Next Target Date"), _("Days worked"),
                 _("Overdue days"), _("Overdue stages")],
                [[cell(r['name'], url=r['url']), cell(r['manager']),
                  cell(r['tech_lead']), cell(r['current_stage']),
                  cell(r['next_target']),
                  cell(r['total_days_worked'], num=True),
                  cell(r['total_overdue_days'], red=r['is_overdue'], num=True),
                  cell(r['overdue_stages'], red=r['is_overdue'])]
                 for r in rows]),
            self._section(
                'hours', _("Project hours"),
                [_("Project"), _("Estimated h"), _("Actual h"), _("Balance h"),
                 _("User story h"), _("Bug fix h"), _("Internal h"),
                 _("External h"), _("Bug fix %")],
                [[cell(r['name'], url=r['url']),
                  cell(hours_of(h['estimated']), num=True),
                  cell(hours_of(h['actual']), num=True),
                  cell(hours_of(h['balance']), red=h['balance'] < 0, num=True),
                  cell(hours_of(h['story']), num=True),
                  cell(hours_of(h['bug']), num=True),
                  cell(hours_of(h['internal']), num=True),
                  cell(hours_of(h['external']), num=True),
                  cell('%.0f%%' % h['bug_pct'] if h['bug_pct'] is not None else None,
                       red=(h['bug_pct'] or 0) > BUG_FIX_RED_PCT, num=True)]
                 for r in hour_rows for h in [hours[r['project_id']]]],
                note=_("Project-to-date actuals sum employee timesheets once "
                       "per task, including bug fixes. Balance = estimate less "
                       "actual hours. Bug fix %% = bug fix hours ÷ user story "
                       "hours × 100; values above %s%% appear in red.",
                       BUG_FIX_RED_PCT)),
            self._section(
                'tickets', _("Open tickets"),
                [_("Ticket"), _("Project"), _("Summary"), _("Assignee"),
                 _("Status"), _("Due date"), _("Overdue days")],
                [[cell(t['no']), cell(t['project']), cell(t['name']),
                  cell(t['assignee']), cell(t['state']), cell(t['due']),
                  cell(t['overdue'], red=bool(t['overdue']), num=True)]
                 for t in ticket_rows]),
        ]
        intro = _(
            "%(projects)s implementation project(s): %(stages)s with an "
            "overdue stage and %(tickets)s overdue ticket(s) out of %(open)s "
            "open.",
            projects=len(rows), stages=len(overdue_projects),
            tickets=len(overdue_tickets), open=len(ticket_rows))
        return self._payload(
            'implementation', report_date, intro, sections, limit,
            {'implementation_count': len(rows)},
            cc_users=self._internal(projects.user_id))

    # ------------------------------------------------------------------
    # 2. Support Project Insights (PMs and Technical Leads of AMC projects)
    # ------------------------------------------------------------------
    @api.model
    def _open_amc_projects(self):
        """Every active AMC project, closed-stage projects included (the
        Support e-mail reports them too)."""
        return self.env['project.project'].sudo().search(
            [('ft_project_type', '=', 'amc')])

    @api.model
    def _support_summary_section(self, projects, amc, tickets, report_date):
        """First table of the Support e-mail: one line per AMC project."""
        cell, hours_of = self._cell, self._hours
        first = month_start(report_date)
        Line = self.env['account.analytic.line'].sudo()
        base = [('project_id', 'in', projects.ids), ('employee_id', '!=', False),
                ('date', '>=', first), ('date', '<=', report_date)]
        submitted = {p.id: h for p, h in Line._read_group(
            base, ['project_id'], ['unit_amount:sum'])}
        approved = {p.id: h for p, h in Line._read_group(
            base + [('ft_approval_state', '=', 'approved')],
            ['project_id'], ['unit_amount:sum'])}
        # Last month billed: the AMC monthly report of the previous month
        # (fixed for the whole month).
        billed = {}
        if 'ft.amc.monthly.report' in self.env:
            for p, h in self.env['ft.amc.monthly.report'].sudo()._read_group(
                    [('project_id', 'in', projects.ids),
                     ('period_start', '=', first - relativedelta(months=1)),
                     ('state', '!=', 'failed')],
                    ['project_id'], ['total_hours:sum']):
                billed[p.id] = h or 0.0
        rows = []
        for p in projects.sorted(lambda p: ((p.user_id.name or '').lower(),
                                            (p.name or '').lower())):
            rows.append([
                cell(p.name, url=self._project_url(p.id)), cell(p.user_id.name),
                cell(sum(1 for r in amc.get(p, []) if r['is_overdue']), num=True),
                cell(sum(1 for t in tickets.get(p.id, []) if t['overdue']), num=True),
                cell(hours_of(approved.get(p.id, 0.0)), num=True),
                cell(hours_of(submitted.get(p.id, 0.0)), num=True),
                cell(hours_of(billed[p.id]) if p.id in billed else None, num=True)])
        return self._section(
            'support_summary', _("Support projects overview"),
            [_("Project"), _("Project manager"), _("Tasks overdue"),
             _("Tickets overdue"), _("Approved h (MTD)"), _("Submitted h (MTD)"),
             _("Last month billed h")],
            rows,
            note=_("Approved and submitted hours: time entries dated %(first)s – "
                   "%(last)s (submitted = every hour logged, whatever the "
                   "approval status). Last month billed h: total hours of the "
                   "AMC monthly report of %(month)s; it stays the same all "
                   "month.", first=format_date(self.env, first),
                   last=format_date(self.env, report_date),
                   month=(first - relativedelta(months=1)).strftime('%B')),
            total=[cell(_("Total")), cell('')]
            + [cell(sum(int(r[i]['v']) for r in rows), num=True) for i in (2, 3)]
            + [cell(hours_of(sum(d.values())), num=True)
               for d in (approved, submitted, billed)])

    @api.model
    def _collect_support_utilisation(self, report_date):
        """(month labels, rows, totals): actual timesheet hours of every
        active AMC project for the current month to date and the five
        months before it. EVERY AMC project of the project master is
        listed, with zero for a month without time entries, so that inactive
        AMC projects are visible."""
        months = [month_start(report_date) - relativedelta(months=i)
                  for i in range(UTILISATION_MONTHS)]
        labels = [m.strftime('%b') for m in months]
        labels[0] = _("%s MTD", labels[0])
        projects = self._open_amc_projects()
        Line = self.env['account.analytic.line'].sudo()
        per_project = defaultdict(lambda: [0.0] * len(months))
        for index, start in enumerate(months):
            end = min(start + relativedelta(months=1, days=-1), report_date)
            for project, hours in Line._read_group(
                    [('project_id', 'in', projects.ids),
                     ('date', '>=', start), ('date', '<=', end)],
                    ['project_id'], ['unit_amount:sum']):
                per_project[project.id][index] = hours or 0.0
        rows = [{'name': p.name, 'url': self._project_url(p.id),
                 'manager': p.user_id.name or '', 'hours': per_project[p.id]}
                for p in projects.sorted(lambda p: (p.name or '').lower())]
        totals = [sum(r['hours'][i] for r in rows) for i in range(len(months))]
        return months, labels, rows, totals

    @api.model
    def _build_support(self, report_date, company, limit):
        cell, hours_of = self._cell, self._hours
        months, labels, util_rows, totals = self._collect_support_utilisation(report_date)
        amc = self._collect_amc()
        amc_projects = self._open_amc_projects()
        amc = {p: rows for p, rows in amc.items() if p in amc_projects}

        idle = [not any(r['hours']) for r in util_rows]
        util_section = self._section(
            'utilisation', _("Support utilisation"),
            [_("Project"), _("PM")] + labels,
            [[cell(r['name'], url=r['url']), cell(r['manager'])]
             + [cell(hours_of(h), num=True) for h in r['hours']]
             for r in util_rows],
            note=_("Actual hours logged per support project. Every AMC project "
                   "is listed; a project without any hour in the six months "
                   "is highlighted."),
            total=([cell(_("Total hours")), cell('')]
                   + [cell(hours_of(h), num=True) for h in totals]),
            row_red=idle)
        intro = _(
            "Support utilisation covers %(first)s through %(last)s. %(last)s "
            "includes hours logged through %(day)s. %(idle)s of %(all)s AMC "
            "project(s) have no hours in the period.",
            first=months[-1].strftime('%B'), last=months[0].strftime('%B'),
            day=format_date(self.env, report_date), idle=sum(idle),
            all=len(util_rows))

        task_rows = sorted(
            (r for rows in amc.values() for r in rows), key=lambda r: (
                not r['is_overdue'], -(r['overdue_days'] or 0),
                r['project_name'].lower(), r['task_name'].lower()))
        overdue = [r for r in task_rows if r['is_overdue']]

        def nice_date(value):
            # same readable date format as the rest of the e-mails
            try:
                day = fields.Date.to_date(value)
            except (TypeError, ValueError):
                return value
            return format_date(self.env, day) if day else None

        tasks_section = self._section(
            'amc', _("Open AMC tasks"),
            [_("Project"), _("Task"), _("Assignee"), _("Stage"),
             _("Original deadline"), _("Current deadline"), _("Task age (days)"),
             _("Overdue days")],
            [[cell(r['project_name'], url=r['project_url']),
              cell(r['task_name'], url=r['task_url']), cell(r['assignees']),
              cell(r['stage']), cell(nice_date(r['original_deadline'])),
              cell(nice_date(r['deadline'])), cell(r['total_days'], num=True),
              cell(r['overdue_days'] or 0, red=r['is_overdue'], num=True)]
             for r in task_rows],
            note=_(
                "%(tasks)s open task(s) in %(projects)s AMC project(s) · "
                "%(overdue)s overdue · %(days)s overdue day(s) in total. "
                "Task age = days since the task was created; overdue days "
                "are measured against the current deadline.",
                tasks=len(task_rows),
                projects=len({r['project_id'] for r in task_rows}),
                overdue=len(overdue),
                days=sum(r['overdue_days'] or 0 for r in overdue)),
            row_red=[r['is_overdue'] for r in task_rows])
        tickets = self._collect_open_tickets(
            amc_projects, report_date, company._ft_daily_report_tz())
        ticket_rows = sorted(
            (ticket for rows in tickets.values() for ticket in rows),
            key=lambda ticket: (-ticket['age'], ticket['project'].lower(), ticket['no']))
        tickets_section = self._section(
            'tickets', _("Open AMC tickets"),
            [_("Ticket"), _("Project"), _("Summary"), _("Assignee"),
             _("Status"), _("Due date"), _("Ticket age (days)"), _("Overdue days")],
            [[cell(ticket['no']), cell(ticket['project']), cell(ticket['name']),
              cell(ticket['assignee']), cell(ticket['state']),
              cell(ticket['due'], red=bool(ticket['overdue'])),
              cell(ticket['age'], num=True),
              cell(ticket['overdue'], red=bool(ticket['overdue']), num=True)]
             for ticket in ticket_rows],
            note=_("Ticket age = days since the ticket was created, oldest "
                   "first. Overdue days = days since the due date; red = the "
                   "due date has passed."))
        summary_section = self._support_summary_section(
            amc_projects, amc, tickets, report_date)
        qa_person, qa_project = self._qa_activity_sections(
            report_date - timedelta(days=QA_WINDOW_DAYS - 1), report_date,
            company._ft_daily_report_tz(), project_ids=amc_projects.ids)
        return self._payload(
            'support', report_date, intro,
            [summary_section, util_section, tasks_section, tickets_section,
             qa_person, qa_project], limit,
            {'amc_task_count': len(task_rows)},
            cc_users=self._internal(
                amc_projects.user_id | amc_projects.technical_lead_id))

    # ------------------------------------------------------------------
    # Payloads
    # ------------------------------------------------------------------
    @api.model
    def _build_payloads(self, report_date=None, company=None, report_types=None):
        """{report type: payload}: ONE consolidated e-mail per report type,
        with every project / employee in it (never filtered by recipient)."""
        company = company or self._report_company()
        report_date = report_date or self._report_date(company)
        this = self.with_context(tz=company._ft_daily_report_tz().zone)
        limit = 0  # tables are always in full in the e-mail and its PDF
        return {
            report_type: getattr(this, '_build_%s' % report_type)(
                report_date, company, limit)
            for report_type, _label in REPORT_TYPES
            if not report_types or report_type in report_types
        }

    # ------------------------------------------------------------------
    # Recipients (Project > Configuration > Daily E-mail Recipients)
    # ------------------------------------------------------------------
    @api.model
    def _recipients(self, payload, company, config):
        """(To addresses, CC addresses). To = the configured To users, else
        the sender address. CC = every employee of the configured job roles,
        the extra CC users / addresses and, when ticked, the Project Managers
        of the projects in the report."""
        to_users = config.to_user_ids.filtered(lambda u: u.active and u.email)
        cc_users = config._cc_users()
        if config.cc_project_managers:
            cc_users |= config._filter_cc_users(payload['cc_users'])
        to = [u.email_formatted for u in to_users] or [
            company._ft_daily_report_email_from()]
        cc = [u.email_formatted for u in (cc_users - to_users) if u.email]
        cc += [e.strip() for e in (config.extra_cc or '').replace(';', ',').split(',')
               if e.strip()]
        # the mandatory CC is in every report, once
        known = ' '.join(to + cc).lower()
        extra_mandatory = MANDATORY_CC + REPORT_MANDATORY_CC.get(config.report_type, ())
        cc += [e for e in extra_mandatory if e.lower() not in known]
        return to, list(dict.fromkeys(cc))

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------
    @api.model
    def _subject(self, payload):
        return "%s – %s" % (payload['title'], payload['date_str'])

    @api.model
    def _render_body(self, payload):
        return str(self.env['ir.qweb'].sudo()._render(
            'ft_pms_daily_status_report.email_body', dict(payload)))

    @api.model
    def _pdf_bytes(self, payload):
        """The report as a landscape A4 PDF, drawn with reportlab (an Odoo
        requirement) so it does not depend on wkhtmltopdf. Same colours as
        the e-mail body; every table in full."""
        from xml.sax.saxutils import escape
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import (
            HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle)

        font, bold = 'Helvetica', 'Helvetica-Bold'
        try:  # DejaVu covers the rupee sign and other non Latin-1 characters
            folder = '/usr/share/fonts/truetype/dejavu/'
            pdfmetrics.registerFont(TTFont('FtDejaVu', folder + 'DejaVuSans.ttf'))
            pdfmetrics.registerFont(TTFont('FtDejaVu-Bold', folder + 'DejaVuSans-Bold.ttf'))
            font, bold = 'FtDejaVu', 'FtDejaVu-Bold'
        except Exception:  # noqa: BLE001 - fall back to the built-in font
            pass

        blue, navy, grey = '#2a5298', '#1b2f52', '#5b6b7b'

        def style(name, size, color='#1f2933', face=font, **kw):
            return ParagraphStyle(name, fontName=face, fontSize=size,
                                  leading=size * 1.35, textColor=colors.HexColor(color), **kw)

        st_top = style('top', 8, blue, bold)
        st_top_r = style('topr', 8, grey, bold, alignment=2)
        st_title = style('title', 18, navy, bold, spaceBefore=6, spaceAfter=8)
        st_p = style('p', 9.5, spaceAfter=4)
        st_h = style('h', 12, blue, bold, spaceBefore=12, spaceAfter=3)
        st_note = style('note', 7.5, grey, spaceAfter=4)
        st_th = style('th', 8, navy, bold)
        st_td = style('td', 8)
        st_red = style('red', 8, '#b00020', bold)
        st_b = style('b', 8, face=bold)

        def text(value):
            return escape('' if value is None else str(value))

        page = landscape(A4)
        margin = 28
        width = page[0] - 2 * margin
        story = [
            HRFlowable(width='100%', thickness=4, color=colors.HexColor(blue), spaceAfter=8),
            Table([[Paragraph('FINGERTIP &nbsp;/&nbsp; PMS', st_top),
                    Paragraph('%s &nbsp;·&nbsp; DAILY EMAIL' % text(payload['date_str']), st_top_r)]],
                  colWidths=[width / 2, width / 2],
                  style=TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0),
                                    ('RIGHTPADDING', (0, 0), (-1, -1), 0)])),
            Paragraph(text(payload['title']), st_title),
            Paragraph('Dear %s,' % text(payload['user_name']), st_p),
            Paragraph(text(payload['intro']), st_p),
        ]

        def legend_table():
            legend = payload['legend']
            return Table(
                [[Paragraph(text(item[0]), st_b) for item in legend]],
                colWidths=[width / len(legend)] * len(legend),
                style=TableStyle(
                    [('BACKGROUND', (i, 0), (i, 0), colors.HexColor(item[1]))
                     for i, item in enumerate(legend)]
                    + [('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6)]))

        if payload['legend'] and payload.get('legend_top'):
            story.extend([legend_table(), Spacer(1, 6)])
        for section in payload['sections']:
            story.append(Paragraph(text(section['title']), st_h))
            if section['note']:
                story.append(Paragraph(text(section['note']), st_note))
            headers, rows = section['headers'], section['rows']
            if not rows:
                story.append(Paragraph(text(_("No records.")), st_note))
                continue
            # column widths follow the longest text of each column
            sizes = [min(40, max([len(str(h))] + [len(str(r[i]['v'])) for r in rows
                                                   if i < len(r)]) + 2)
                     for i, h in enumerate(headers)]
            col_widths = [width * size / sum(sizes) for size in sizes]
            data = [[Paragraph(text(h), st_th) for h in headers]]
            cmds = [
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e6eef8')),
                ('LINEBELOW', (0, 0), (-1, -1), 0.5, colors.HexColor('#d5dbe3')),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 2.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 2.5),
                ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor('#c9d3e0')),
            ]
            for line, row in enumerate(rows, start=1):
                if section['row_red'][line - 1]:
                    cmds.append(('BACKGROUND', (0, line), (-1, line), colors.HexColor('#fdecea')))
                elif not line % 2:
                    cmds.append(('BACKGROUND', (0, line), (-1, line), colors.HexColor('#f4f7fa')))
                cells = []
                for col, value in enumerate(row):
                    if value['bg']:
                        cmds.append(('BACKGROUND', (col, line), (col, line),
                                     colors.HexColor(value['bg'])))
                    elif value['red']:
                        cmds.append(('BACKGROUND', (col, line), (col, line),
                                     colors.HexColor('#fdecea')))
                    cells.append(Paragraph(text(value['v']), st_red if value['red'] else st_td))
                data.append(cells)
            if section['total']:
                data.append([Paragraph(text(v['v'] if v['v'] != '—' else ''), st_b)
                             for v in section['total']])
            table_kw = dict(colWidths=col_widths, repeatRows=1, style=TableStyle(cmds))
            try:
                if payload.get('rounded'):
                    table_kw['cornerRadii'] = [6, 6, 6, 6]
                story.append(Table(data, **table_kw))
            except TypeError:  # older reportlab: no rounded corners
                table_kw.pop('cornerRadii', None)
                story.append(Table(data, **table_kw))
        if payload['legend'] and not payload.get('legend_top'):
            story.extend([Spacer(1, 10), legend_table()])
        buffer = io.BytesIO()
        SimpleDocTemplate(buffer, pagesize=page, leftMargin=margin, rightMargin=margin,
                          topMargin=margin, bottomMargin=margin,
                          title=payload['title']).build(story)
        return buffer.getvalue()

    @api.model
    def _pdf_attachment(self, payload, log):
        """The same report as a PDF. Returns an empty recordset when the PDF
        cannot be produced: the e-mail still goes out."""
        Attachment = self.env['ir.attachment'].sudo()
        try:
            pdf = self._pdf_bytes(payload)
        except Exception:  # noqa: BLE001 - the PDF is a convenience copy
            _logger.exception("Daily report %s: PDF could not be generated.",
                              payload['report_type'])
            return Attachment
        return Attachment.create({
            'name': '%s_%s.pdf' % (payload['title'].replace(' ', '_'),
                                   fields.Date.to_string(payload['report_date'])),
            'raw': pdf,
            'mimetype': 'application/pdf',
            'res_model': LOG_MODEL,
            'res_id': log.id,
        })

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------
    @api.model
    def _send_one(self, log, payload, company, email_to, email_cc):
        """Build the e-mail of one log and put it in the mail queue."""
        email_from = company._ft_daily_report_email_from()
        old_mail = log.mail_id.sudo()
        if old_mail and old_mail.state == 'exception':
            old_mail.cancel()
        log.attachment_ids.sudo().unlink()
        mail = self.env['mail.mail'].sudo().create({
            'subject': self._subject(payload),
            'body_html': self._render_body(payload),
            'email_from': email_from,
            'reply_to': email_from,
            'email_to': ', '.join(email_to),
            'email_cc': ', '.join(email_cc),
            'author_id': self.env.user.partner_id.id,
            'model': LOG_MODEL,
            'res_id': log.id,
            'auto_delete': False,
        })
        log.write({
            'mail_id': mail.id,
            'state': 'queued',
            'error': False,
            'sent_on': False,
            'email_to': ', '.join(email_to),
            'email_cc': ', '.join(email_cc),
            'implementation_count': payload['counts'].get('implementation_count', 0),
            'amc_task_count': payload['counts'].get('amc_task_count', 0),
        })
        return mail

    @api.model
    def send_daily_reports(self, users=None, force=False, report_date=None,
                           force_send=False, report_types=None):
        """Send today's e-mails: ONE consolidated e-mail per report type
        (every type unless ``report_types``). Returns the logs touched.

        * recipients: the report's line in Daily E-mail Recipients; with
          ``users`` (wizard test) the e-mail goes to those users only, no CC;
        * a report whose line is not ticked "Send" is skipped unless it is
          asked for by name (``report_types``);
        * dedupe: a (day, report type) already queued or sent is skipped
          unless ``force``; a failed one is rebuilt and resent;
        * ``force_send``: deliver immediately (wizard / retry). The daily
          cron delivers through ``_deliver_now`` instead.
        """
        company = self._report_company()
        report_date = report_date or self._report_date(company)
        Log = self.env[LOG_MODEL].sudo()
        Config = self.env[CONFIG_MODEL].sudo()
        logs = Log
        mails = self.env['mail.mail'].sudo()
        wanted = [t for t, _label in REPORT_TYPES
                  if (t in report_types if report_types else Config._for_type(t).active)]
        if not wanted:
            return logs
        is_test = bool(users)
        for report_type in wanted:
            # one report failing to build must not stop the other reports
            try:
                with self.env.cr.savepoint():
                    payload = self._build_payloads(
                        report_date=report_date, company=company,
                        report_types=[report_type]).get(report_type)
            except Exception as exc:  # noqa: BLE001 - logged on the record
                _logger.exception("Daily report %s (%s) could not be built.",
                                  report_type, report_date)
                log = Log.search([('report_date', '=', report_date),
                                  ('report_type', '=', report_type),
                                  ('is_test', '=', is_test)], limit=1)
                if not log:
                    log = Log.create({'report_date': report_date,
                                      'report_type': report_type,
                                      'is_test': is_test})
                if log.state not in ('queued', 'sent'):
                    log.write({'state': 'failed', 'mail_id': False,
                               'error': str(exc)})
                    logs |= log
                continue
            # Every table empty: no e-mail at all. A single empty table is
            # shown as "No records.".
            if not payload or not any(s['rows'] for s in payload['sections']):
                _logger.info("Daily report %s: nothing to report (%s), skipped.",
                             report_type, report_date)
                continue
            # a wizard test send has its own log line, so it never stops
            # the real e-mail of the day from going out
            log = Log.search([('report_date', '=', report_date),
                              ('report_type', '=', report_type),
                              ('is_test', '=', is_test)], limit=1)
            if log and log.state in ('queued', 'sent') and not force:
                continue
            if not log:
                log = Log.create({'report_date': report_date,
                                  'report_type': report_type,
                                  'is_test': is_test})
            logs |= log
            if users:
                email_to = [u.email_formatted for u in users if u.email]
                email_cc = []
            else:
                email_to, email_cc = self._recipients(
                    payload, company, Config._for_type(report_type))
            if not email_to:
                log.write({'state': 'failed', 'mail_id': False,
                           'error': _("No recipient with an e-mail address.")})
                continue
            try:
                with self.env.cr.savepoint():
                    mails |= self._send_one(log, payload, company, email_to, email_cc)
            except Exception as exc:  # noqa: BLE001 - logged on the record
                _logger.exception("Daily report %s (%s) failed.",
                                  report_type, report_date)
                log.write({'state': 'failed', 'mail_id': False, 'error': str(exc)})
        if force_send and mails:
            mails.send(raise_exception=False)
            logs._sync_mail_state()
        return logs

    # ------------------------------------------------------------------
    # Cron
    # ------------------------------------------------------------------
    @api.model
    def _deliver_now(self, logs):
        """Send the queued e-mails of ``logs`` right away instead of waiting
        for the mail queue cron, which only runs once an hour. Cron only: it
        commits.

        The e-mails are committed before the delivery, so when the mail
        server drops the connection they are still in the queue, and each one
        is committed once sent, so a later error never sends it twice.
        """
        mails = logs.mail_id.sudo().filtered(lambda m: m.state == 'outgoing')
        if not mails:
            return
        auto_commit = not modules.module.current_test
        if auto_commit:
            self.env.cr.commit()
        try:
            mails.send(auto_commit=auto_commit, raise_exception=False)
        except Exception:  # noqa: BLE001 - the mail queue takes over
            if not auto_commit:
                raise
            self.env.cr.rollback()
            _logger.exception("Daily reports: immediate delivery interrupted, "
                              "the remaining e-mails are left to the mail queue.")
            self.env.ref('mail.ir_cron_mail_scheduler_action').sudo()._trigger()
        logs._sync_mail_state()

    @api.model
    def _cron_send_daily_reports(self):
        """PMS: Send Daily Implementation and AMC Reports (daily, at the
        company's send hour)."""
        Log = self.env[LOG_MODEL].sudo()
        Log.search([('state', '=', 'queued')])._sync_mail_state()
        # Days Worked / Overdue Days of the current stage grow daily; make
        # sure the stored lines are today's before reading them.
        self.env['ft.project.stage.line'].sudo()._rebuild_for_projects()
        logs = self.send_daily_reports()
        self._deliver_now(logs)
        _logger.info("Daily status report: %s e-mail(s) processed.", len(logs))
        return True

    # ------------------------------------------------------------------
    # Payment Milestones (Upcoming & Overdue)
    # ------------------------------------------------------------------
    @api.model
    def _build_payment_milestone(self, report_date, company, limit):
        cell = self._cell
        raw_days = self.env['ir.config_parameter'].sudo().get_param(
            'ft_pms_daily_status_report.milestone_upcoming_days', '30'
        )
        try:
            upcoming_days = max(int(raw_days), 1)
        except (TypeError, ValueError):
            upcoming_days = 30
        horizon = report_date + timedelta(days=upcoming_days)
        Milestone = self.env['project.custom.milestone'].sudo().with_context(active_test=False)
        milestones = Milestone.search([
            ('due_date', '!=', False),
            ('status', 'in', ('invoice_raised', 'partially_paid')),
            ('due_date', '<=', horizon),
        ], order='due_date asc, id asc')

        status_labels = dict(
            Milestone._fields['status']._description_selection(self.env)
        )
        type_labels = dict(
            self.env['project.project']._fields['ft_project_type']._description_selection(self.env)
        )

        def fmt_amt(val):
            return '{:,.2f}'.format(val or 0.0)

        def build_rows(recs, overdue=False):
            rows = []
            tot_amt = tot_paid = tot_pending = 0.0
            for m in recs:
                proj = m.project_id
                amt = m.amount or 0.0
                paid = m.paid_amount or 0.0
                pending = amt - paid
                tot_amt += amt
                tot_paid += paid
                tot_pending += pending
                days = (report_date - m.due_date).days if overdue else (m.due_date - report_date).days
                rows.append([
                    cell(proj.name or '—'),
                    cell(type_labels.get(proj.ft_project_type, proj.ft_project_type or '—')),
                    cell(proj.user_id.name or '—'),
                    cell(m.name or '—'),
                    cell(status_labels.get(m.status, m.status or '—')),
                    cell(format_date(self.env, m.due_date), red=overdue),
                    cell(days, red=overdue, num=True),
                    cell(fmt_amt(amt), num=True),
                    cell(fmt_amt(paid), num=True),
                    cell(fmt_amt(pending), red=overdue, num=True),
                ])
            total = [
                cell(_("Total")), cell(''), cell(''), cell(''), cell(''), cell(''), cell(''),
                cell(fmt_amt(tot_amt), num=True),
                cell(fmt_amt(tot_paid), num=True),
                cell(fmt_amt(tot_pending), num=True),
            ] if rows else None
            return rows, total

        overdue_recs = milestones.filtered(lambda m: m.due_date < report_date)
        upcoming_recs = milestones.filtered(lambda m: report_date <= m.due_date <= horizon)

        overdue_rows, overdue_total = build_rows(overdue_recs, overdue=True)
        upcoming_rows, upcoming_total = build_rows(upcoming_recs, overdue=False)

        overdue_headers = [
            _("Project"), _("Project Type"), _("PM"), _("Milestone"), _("Status"),
            _("Due Date"), _("Days Overdue"), _("Amount"), _("Paid Amount"), _("Pending Amount"),
        ]
        upcoming_headers = [
            _("Project"), _("Project Type"), _("PM"), _("Milestone"), _("Status"),
            _("Due Date"), _("Days Remaining"), _("Amount"), _("Paid Amount"), _("Pending Amount"),
        ]

        sections = [
            self._section(
                'pm_overdue',
                _("Overdue Payment Milestones (%s)") % len(overdue_recs),
                overdue_headers,
                overdue_rows,
                note=_("Invoice Raised / Part Paid milestones with Due Date before %s (all projects).")
                % format_date(self.env, report_date),
                total=overdue_total,
                row_red=[True] * len(overdue_rows),
            ),
            self._section(
                'pm_upcoming',
                _("Upcoming Payment Milestones – Next %s Days (%s)") % (upcoming_days, len(upcoming_recs)),
                upcoming_headers,
                upcoming_rows,
                note=_("Invoice Raised / Part Paid milestones due from %s through %s (all projects).")
                % (format_date(self.env, report_date), format_date(self.env, horizon)),
                total=upcoming_total,
            ),
        ]
        intro = _(
            "Payment milestones in Invoice Raised / Part Paid status across all projects: "
            "%s overdue and %s upcoming in the next %s days.",
            len(overdue_recs), len(upcoming_recs), upcoming_days,
        )
        return self._payload(
            'payment_milestone', report_date, intro, sections, limit,
            cc_users=self._internal(milestones.project_id.user_id),
        )
