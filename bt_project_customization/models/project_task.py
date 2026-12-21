from datetime import datetime, time, timedelta

import pytz
from markupsafe import Markup

from odoo import models, fields, api, _
from odoo.exceptions import AccessError, ValidationError, UserError
from odoo.tools.misc import format_datetime

# The one list of names the Discovery stage may go by, shared with the Task
# Source band logic so the "Planned" rule below and the automatic default can
# never disagree about which stage Discovery is.
# PM_JOB_NAMES (Project Manager / Project Coordinator) is the job list that may
# reopen a completed task, alongside the project's own PM (project.user_id).
from .project_project import DISCOVERY_STAGE_NAMES, PM_JOB_NAMES

# Minimum number of characters required in a task title.
TASK_TITLE_MIN_LEN = 20

# Job positions (hr.job) allowed to create tasks. Matched on the lower-cased
# job name, mirroring the classification used elsewhere in the PMS.
TASK_CREATE_JOBS = {
    'technical lead',
    'project manager',
    'project coordinator',
    'project cordinator',   # legacy typo present in source data
    'digital marketing manager',
}

# Task stage names that mean the work is delivered even when the Kanban "Folded
# in Kanban" flag was never ticked on the stage.
#
# `fold` is Odoo's own marker for a closed stage and remains the primary test,
# but it cannot be the only one. On the production database every delivery figure
# read zero, because 6,768 active tasks sat across 489 non-folded stages and NOT
# ONE task was in a folded stage — the 200 folded "Done" stages are unused
# per-project defaults. The workflow actually in use is Working / Completed /
# Planned / Testing, of which only Completed is final, and nobody had ticked
# Folded on it.
#
# Matching the name as well makes the metrics correct on a stage set whose fold
# flags were never maintained, while still honouring `fold` wherever it IS set.
# Ticking Folded on a stage therefore remains a supported way to mark it final —
# this is an addition, not a replacement.
COMPLETED_STAGE_NAMES = ('Completed',)

# User Story workflow roles. These are job-position names because that is the
# role source used throughout the PMS (task creation, dashboard role hours and
# timesheet classification). Technical/Testing leads belong to the same working
# role as the people they lead.
DEVELOPER_JOB_NAMES = (
    'software developer',
    'software engineer',
    'trainee software developer',
    'technical lead',
)

# QA roles: the people who sign a User Story off. Every seniority level tests,
# so juniors and leads sit in the same bucket as a Software Tester - the grade
# changes who reviews their work, not whether they may close a story.
#
# Both spellings of the lead position are listed. The PMS elsewhere calls it
# "Testing Lead", but the role is referred to as "Tester Lead" as well, and
# matching is done on the hr.job name: whichever string the job position
# actually carries, the holder is a tester. Carrying both is the same defence
# already used for the 'project cordinator' typo below - cheap, and it fails
# safe instead of silently locking a lead out of their own sign-off.
TESTER_JOB_NAMES = (
    'software tester',
    'junior software tester',
    'trainee software tester',
    'testing lead',
    'tester lead',
    'senior software tester',
    'external tester',
    'quality analyst',
    'senior quality analyst',
    'senior quality analyst (project co-ordinator)',
)

# Project Coordinators run the User Story workflow and may perform any stage
# movement, Testing -> Completed included.
PROJECT_COORDINATOR_JOB_NAMES = (
    'project coordinator',
    'project cordinator',   # legacy typo present in source data
)

# Digital Marketing Managers run the marketing projects end to end: they may
# perform any stage movement, Testing -> Completed included, and reopen a
# completed task.
DIGITAL_MARKETING_MANAGER_JOB_NAMES = (
    'digital marketing manager',
)

# Project Managers keep the same freedom over the workflow EXCEPT the final
# sign-off - see _check_user_story_stage_move.
PROJECT_MANAGER_JOB_NAMES = (
    'project manager',
)
USER_STORY_STAGE_NAMES = ('planned', 'working', 'testing', 'reopen', 'completed')
PLANNED_CREATE_JOB_NAMES = (
    'project manager',
    'technical lead',
    'project coordinator',
    'project cordinator',
    'digital marketing manager',
)
UNPLANNED_REASON_MIN_LEN = 20

# Task Sources that only exist because the customer asked for the work, and so
# have to point at the customer's own ticket. Both are billable additions to an
# agreed scope: a Change Request alters what was signed off, an Enhancement adds
# to what was already delivered. Neither can be taken on the word of whoever
# typed the task in, which is what the portal ticket supplies — a request raised
# by the customer, in their own words, with a date on it.
#
# Planned and Unplanned are deliberately absent. They are internal positions in
# the project's own timeline with no customer request behind them; Unplanned
# carries a written reason instead.
TICKET_REQUIRED_SOURCES = ('change_request', 'enhancement')

# Minimum notice a User Story must be given: hours between the moment it is
# saved and its Deadline.
USER_STORY_MIN_DEADLINE_HOURS = 24

# Task types that keep a free deadline. Every OTHER type (Internal Call,
# External Call, PM Activity, TL Activity, ...) is same-day work: its Deadline
# defaults to today 23:59:59 local time and, on create, must fall on today.
# 'testing' is added to the selection by ft_pms_planning_workflow and runs on a
# one-week cycle of its own, so it is exempt like a User Story.
SAME_DAY_DEADLINE_EXEMPT_TYPES = ('user_story', 'testing')

SINGLE_ASSIGNEE_TASK_TYPES = {
    'user_story': 'User Story',
    'testing': 'Testing',
    'pm_activity': 'PM Activity',
    'tl_activity': 'TL Activity',
}

# Context keys of the "Reopen for Rework" wizard (wizard/task_reopen_wizard.py).
# Honoured by write() ONLY together with env.su: the wizard performs its write
# as sudo after its own permission check, and an RPC client can put anything in
# a context but can never obtain su. A forged key on a plain write therefore
# neither bypasses the reopen block nor forges Worked By.
FT_REOPEN_CTX_KEY = 'ft_reopen_via_wizard'
FT_REAL_UID_CTX_KEY = 'ft_real_uid'
# Read by ft_pms_planning_workflow's deadline change log (task_week_move.py).
FT_DEADLINE_REASON_CTX_KEY = 'ft_deadline_change_reason'


class ProjectTask(models.Model):
    _inherit = 'project.task'

    estimated = fields.Float(string='Estimated')
    actual = fields.Float(string='Actual')
    ft_reopen_count = fields.Integer(
        string='Times Reopened',
        default=0,
        readonly=True,
        copy=False,
        tracking=True,
        help="How many times this task was sent back for rework. For User "
             "Stories this is Testing to Working; other task types retain the "
             "Completed-to-open rule, and every task type counts a "
             "'Reopen for Rework' (Completed to Working). Drives the Rework Rate. "
             "Counted from the day this feature was installed onwards, so tasks "
             "reopened before then read 0.",
    )
    ft_rework_hours = fields.Float(
        string='Rework Hours',
        compute='_compute_ft_rework_hours',
        store=True,
        readonly=True,
        help="Time logged after this task was sent back for rework. Zero until "
             "the task is reopened at least once; earlier hours stay "
             "first-round work.",
    )
    ft_reopened_date = fields.Datetime(
        string='Re-Opened Date',
        readonly=True,
        copy=False,
        index=True,
        tracking=True,
        help='The most recent date and time this task was sent back for rework.',
    )
    ft_worked_by_id = fields.Many2one(
        'res.users',
        string='Worked By',
        readonly=True,
        copy=False,
        tracking=True,
        help='User who most recently changed the task\'s status (stage).',
    )
    # First in, last out. The pair is meant to be read together as the span
    # over which this task was worked, so the start is the FIRST time work
    # began on it and the end is the LAST time work finished — not the bounds
    # of whichever cycle happens to be the current one.
    #
    # Both held the most recent cycle before this: every return to Working
    # overwrote the start and blanked the end, so a task reworked three times
    # reported a one-hour span on its final pass and the fortnight it had
    # actually been open was unrecoverable. Rework is exactly the case these
    # dates are looked at for, so it is the case they have to survive.
    #
    # Labelled First Time and Last Time rather than Work Start / Work End: the
    # old names read as "the current stretch of work", which is precisely what
    # they are not, and that reading is what the previous behaviour had wrong.
    # The column names keep the ft_work_*_date spelling — a rename there would
    # mean a migration and would break every reference for a label change.
    ft_work_start_date = fields.Datetime(
        string='First Time',
        readonly=True,
        copy=False,
        tracking=True,
        help='Date and time the task FIRST entered Working. Stamped once and '
             'then left alone, so a return to Working for rework does not '
             'move it.',
    )
    ft_work_end_date = fields.Datetime(
        string='Last Time',
        readonly=True,
        copy=False,
        tracking=True,
        help='Date and time the task LAST entered Completed. Each completion '
             'overwrites it, so after rework it holds the final one.',
    )
    # Drives the "Reopen for Rework" header button. Unstored: it only answers
    # for the record on screen, and _ft_final_stage_ids is the one definition
    # of "final" (folded, or named Completed) shared with every metric.
    ft_is_in_final_stage = fields.Boolean(
        string='In Final Stage',
        compute='_compute_ft_is_in_final_stage',
    )
    ft_completed_by_id = fields.Many2one(
        'res.users',
        string='Completed By',
        readonly=True,
        copy=False,
        tracking=True,
        help='User who most recently moved the task into Completed.',
    )
    ft_completion_date = fields.Datetime(
        string='Completion Date',
        compute='_compute_ft_completion_date',
        store=True,
        index=True,
        readonly=True,
        help="When this task was delivered — the single date every delivery "
             "metric is measured against. Falls back to the last stage change "
             "when Odoo's own date_end is missing, which happens to any task "
             "that entered a stage before that stage was marked Folded (Odoo "
             "clears date_end when the target stage is not folded). Empty while "
             "the task is open.",
    )
    ft_timeline_status = fields.Selection(
        [
            ('on_time', 'On Time'),
            ('overdue', 'Overdue'),
        ],
        string='Timeline Status',
        compute='_compute_ft_timeline_status',
        store=True,
        readonly=True,
        tracking=True,
        help='On Time when completion is on or before the Deadline; Overdue '
             'when completion is after it. Empty until the task is completed.',
    )
    ft_deadline_change_count = fields.Integer(
        string='#Deadline Changes',
        default=0,
        readonly=True,
        copy=False,
        tracking=True,
        help='Number of times an already-set Deadline was changed. Setting the '
             'initial Deadline does not count.',
    )
    module_id = fields.Many2one('cus.module',string="Module",required=True)
    ft_allowed_module_ids = fields.Many2many(
        'cus.module',
        string='Allowed Modules',
        compute='_compute_ft_allowed_module_ids',
        help="The modules this task's project offers. Exists so the Module "
             "field can be filtered against it.",
    )
    wc_id = fields.Char(string='Wc Id')
    assignee_group_id = fields.Many2one(
        'project.task.user.group',
        string='Assignee Group',
        help="Select a predefined user group / team to automatically populate assignees.",
        copy=True,
        tracking=True,
    )

    @api.onchange('assignee_group_id')
    def _onchange_assignee_group_id(self):
        if self.assignee_group_id:
            self.user_ids = self.assignee_group_id.user_ids
        else:
            self.user_ids = False

    @api.onchange('user_ids', 'task_type')
    def _onchange_single_assignee_check(self):
        if self.task_type in SINGLE_ASSIGNEE_TASK_TYPES and len(self.user_ids) > 1:
            type_label = SINGLE_ASSIGNEE_TASK_TYPES[self.task_type]
            return {
                'warning': {
                    'title': _("Single Assignee Required"),
                    'message': _(
                        "A %s can have only one assignee. Please leave only a single assignee.",
                        type_label,
                    ),
                }
            }

    task_type = fields.Selection([
        ('user_story', 'User Story'),
        ('internal_call', 'Internal Call'),
        ('external_call', 'External Call'),
        # Same-day, non-User-Story work like the two call types: free
        # assignee count, no Task Source requirement, no 24-hour notice, and a
        # Deadline defaulted to (and on create held to) today.
        ('pm_activity', 'PM Activity'),
        ('tl_activity', 'TL Activity'),
    ], string='Task Type', default='user_story', required=True)
    # Form only: readonly flag of the Deadline. True for a saved same-day task
    # whose Task Type is unchanged; a change of type unlocks the field so the
    # new Deadline can be chosen (_compute_ft_deadline_locked).
    ft_deadline_locked = fields.Boolean(
        compute='_compute_ft_deadline_locked', string='Deadline Locked')
    # The project's type, on the task, so the form can tell whether the Task
    # Source rules apply to it. Related and unstored: it is read for `required`
    # attributes and for _check_task_source_rules below, never searched or
    # grouped, and storing it would need a migration and would go stale the
    # moment a project was reclassified.
    ft_project_type = fields.Selection(
        related='project_id.ft_project_type',
        string='Project Type',
        readonly=True,
    )
    task_source = fields.Selection([
        ('planned', 'Planned'),
        ('unplanned', 'Unplanned'),
        ('change_request', 'Change Request'),
        # Enhancement is a MANUAL classification only. The other three are
        # positions in the project's timeline and so can be read off the
        # project stage; "this is an improvement rather than a fix" is a
        # judgement about the work itself that no stage can answer, so
        # _ft_task_source never returns it and a person always chooses it.
        # It carries the same Customer Ticket requirement as a Change Request —
        # see TICKET_REQUIRED_SOURCES.
        ('enhancement', 'Enhancement'),
    ], string='Task Source',
        compute='_compute_task_source', store=True, readonly=False, copy=True,
        tracking=True,
        help="Whether this work was scoped up front, came up during the build, "
             "arrived after the client had seen the product, or is an "
             "enhancement to what was already delivered. The first three are "
             "filled in from the project's stage when the project is set; "
             "Enhancement is only ever chosen by hand. All remain editable.\n"
             "Change Request and Enhancement both require a customer Ticket.")

    # Depends on project_id ONLY — deliberately not on project_id.stage_id.
    #
    # The source records where the project stood WHEN THE WORK ARRIVED, so it is
    # stamped once and then left alone. Depending on the stage as well would
    # rewrite the source of every task in a project the moment that project
    # advanced: a whole discovery backlog would silently turn into Change
    # Requests the day the project reached UAT, which is the exact figure
    # change-request billing is argued from.
    #
    # store=True with readonly=False is what makes that a DEFAULT rather than a
    # verdict: Odoo runs the compute on create and whenever the project changes,
    # and otherwise leaves whatever a user typed in place.
    #
    # "Otherwise" is not quite enough on its own. The compute also runs on a
    # record that is still being filled in — the Kanban quick create, where the
    # project is fixed by the column before a single field is touched — and it
    # used to assign unconditionally, so a source chosen BEFORE the title was
    # typed was put back to the project's default by the next pass. Whichever
    # order the fields are filled in, a value somebody picked is theirs: the
    # project only ever fills a blank. The one thing given up is that changing
    # the project of a task that already carries a source no longer re-defaults
    # it, and that is what the stamped-once rule above says should happen
    # anyway.
    @api.depends('project_id', 'task_type')
    def _compute_task_source(self):
        for task in self:
            # Calls and PM / TL activities: no automatic source. A new task
            # is left empty (also when the type is switched away from User
            # Story before saving); a saved task keeps what it has.
            if task.task_type and task.task_type != 'user_story':
                is_new = not task.id and not task._origin.id  # NewId is falsy
                task.task_source = False if is_new else task.task_source
                continue
            if task.task_source:
                continue
            task.task_source = (
                task.project_id._ft_task_source() if task.project_id else False
            )

    @api.depends('project_id', 'project_id.module_ids')
    def _compute_ft_allowed_module_ids(self):
        every_module = None
        for task in self:
            if task.project_id:
                task.ft_allowed_module_ids = task.project_id.module_ids
                continue
            # A task with no project — Odoo's private tasks — has no
            # configuration to filter against, so every module stays on offer.
            # Searched once for the whole batch, not once per record.
            if every_module is None:
                every_module = self.env['cus.module'].search([])
            task.ft_allowed_module_ids = every_module

    @api.onchange('project_id')
    def _onchange_project_id_ft_module(self):
        """Drop a module the newly chosen project does not offer.

        Without this the field keeps the old project's module and simply stops
        showing it in the dropdown, so the form looks filtered while holding a
        value that the filter would have excluded.
        """
        if (self.module_id and self.project_id
                and self.module_id not in self.project_id.module_ids):
            self.module_id = False

    @api.model
    def _ft_resolve_import_project(self, fields, row):
        """Resolve the project.project record referenced by an import row."""
        Project = self.env['project.project'].sudo()
        for col, kind in (('project_id/.id', 'db'), ('project_id/id', 'xml'), ('project_id', 'name')):
            if col not in fields:
                continue
            value = (row[fields.index(col)] or '').strip() if fields.index(col) < len(row) else ''
            if not value:
                continue
            if kind == 'db':
                try:
                    project = Project.browse(int(value)).exists()
                    if project:
                        return project
                except (TypeError, ValueError):
                    pass
            elif kind == 'xml':
                project = self.env.ref(value, raise_if_not_found=False)
                if project and project._name == 'project.project':
                    return project.sudo()
            else:
                project = Project.search([('name', '=ilike', value)], limit=1)
                if project:
                    return project
        return Project.browse()

    @api.model
    def load(self, fields, data):
        """Prefer cus.module linked to the row's project during CSV/Excel import.

        If the project is not linked to any matching module, fall back to an
        unlinked module with the same name, then any matching module.
        """
        fields = list(fields)
        data = [list(row) for row in data]
        if 'module_id' in fields and 'module_id/.id' not in fields:
            mod_idx = fields.index('module_id')
            Module = self.env['cus.module'].sudo()
            errors = []
            for row_idx, row in enumerate(data):
                if mod_idx >= len(row):
                    continue
                mod_name = (row[mod_idx] or '').strip()
                if not mod_name:
                    continue
                project = self._ft_resolve_import_project(fields, row)
                module = Module.browse()
                if project:
                    module = Module.search([
                        ('name', '=ilike', mod_name),
                        ('project_ids', 'in', [project.id]),
                    ], limit=1)
                if not module:
                    module = Module.search([
                        ('name', '=ilike', mod_name),
                        ('project_ids', '=', False),
                    ], limit=1)
                if not module:
                    module = Module.search([('name', '=ilike', mod_name)], limit=1)
                if module:
                    row[mod_idx] = str(module.id)
                else:
                    errors.append({
                        'type': 'error',
                        'rows': {'from': row_idx, 'to': row_idx},
                        'record': row_idx,
                        'field': 'module_id',
                        'field_name': _('Module'),
                        'field_path': ['module_id'],
                        'message': _(
                            "No matching record found for name '%s' in field 'Module'.",
                            mod_name,
                        ),
                    })
            if errors:
                return {'ids': False, 'messages': errors, 'nextrow': False}
            fields[mod_idx] = 'module_id/.id'
        return super().load(fields, data)

    source_ticket_id = fields.Many2one(
        'ft.helpdesk.ticket',
        string='Customer Ticket',
        tracking=True,
        help='Customer-created portal ticket authorising this Change Request '
             'or Enhancement. Required for both.',
    )
    unplanned_reason = fields.Text(
        string='Unplanned Reason',
        tracking=True,
        help='Why this work was not included in the plan (minimum 20 characters).',
    )

    @api.model_create_multi
    def create(self, vals_list):
        # Only a Technical Lead, Project Manager or Project Coordinator may
        # create tasks. Superuser and system administrators bypass the check so
        # data imports, automation and mail-to-task keep working.
        # Exception: an Internal Call may be created by ANYONE, so the check
        # runs below, once each task's type is known, and only when the batch
        # holds something other than an Internal Call.
        needs_create_permission = False
        # Same-day task types (everything but User Story and Testing) default
        # their Deadline to today 23:59:59 local. Copies, so the caller's dicts
        # are not mutated behind its back.
        vals_list = [dict(vals) for vals in vals_list]
        default_type = None
        for vals in vals_list:
            if 'task_type' in vals:
                task_type = vals['task_type']
            else:
                if default_type is None:
                    default_type = self.default_get(['task_type']).get(
                        'task_type') or False
                task_type = default_type
            if task_type != 'internal_call':
                needs_create_permission = True
            if (not vals.get('date_deadline')
                    and self._ft_requires_same_day_deadline(task_type)):
                vals['date_deadline'] = self._ft_today_end_utc()
        if needs_create_permission:
            self._check_task_create_permission()
        tasks = super().create(vals_list)
        # Internal Calls are exempt here too: they usually land in the first
        # (Planned) stage, and holding them to the Planned rule would undo
        # "anyone can create an Internal Call".
        tasks.filtered(
            lambda task: task.task_type != 'internal_call'
        )._check_planned_creation_permission()
        tasks._check_task_source_rules()
        # Explicit checks also cover fields omitted from creation values.
        tasks._check_task_project_required()
        tasks._check_task_source_required()
        # Run the required-field checks explicitly. @api.constrains alone is not
        # enough on create: Odoo validates only the fields PRESENT in the values,
        # so leaving estimated and date_deadline out entirely skipped both — a
        # task with no estimate at all sailed through while one explicitly set to
        # 0 was refused. Both methods still exempt superuser, so imports and
        # automation are unaffected.
        tasks._check_estimated_required()
        tasks._check_deadline_required()
        # Create-only: an existing task's deadline follows the normal rules and
        # the reopen workflow, so this is never re-run by write().
        tasks._check_same_day_deadline()
        # Same reason as the two above: @api.constrains only validates fields
        # PRESENT in the values, so a create that never mentions user_ids would
        # skip this one. It cannot currently produce two assignees without
        # mentioning them, but that is a property of today's callers, not of the
        # rule, and the rule is cheap to state outright.
        tasks._check_user_story_single_assignee()
        # A task raised straight into Completed is finished the moment it
        # exists. write() stamps this on every later stage move; without it
        # here, a task that never moves would sit closed by stage and open by
        # state, which is the split the Open filter reads.
        final_ids = set(tasks._ft_final_stage_ids())
        born_done = tasks.filtered(
            lambda task: task.stage_id.id in final_ids
            # 1_deployed: Deployed, ft_amc_payment_milestone, counts as done
            and task.state not in ('1_done', '1_deployed', '1_canceled')
        )
        if born_done:
            born_done.sudo().write({'state': '1_done'})
        tasks._ft_stamp_born_stage(final_ids)
        tasks._ft_sync_module_to_project()
        return tasks

    def _ft_sync_module_to_project(self):
        """Auto-map each task's module onto its project's module_ids."""
        for task in self:
            if (task.project_id and task.module_id
                    and task.module_id not in task.project_id.module_ids):
                task.project_id.sudo().write({
                    'module_ids': [fields.Command.link(task.module_id.id)],
                })

    def _ft_stamp_born_stage(self, final_ids):
        """Stage audit for tasks CREATED directly in Working/Completed.

        write() stamps these on every stage ENTRY, but creating a task already
        in a stage is an entry that never passes through write()'s stage
        branch, so First Time stayed empty for a task raised straight into
        Working until it happened to leave and re-enter it. Only empty fields
        are filled, so an import that carries its own values keeps them.
        """
        actor = self._ft_actor_id()
        now = fields.Datetime.now()
        for task in self:
            stage_name = (task.stage_id.name or '').strip().lower()
            vals = {}
            if stage_name == 'working':
                if not task.ft_worked_by_id:
                    vals['ft_worked_by_id'] = actor
                if not task.ft_work_start_date:
                    vals['ft_work_start_date'] = now
            elif task.stage_id.id in final_ids and task.state != '1_canceled':
                if not task.ft_completed_by_id:
                    vals['ft_completed_by_id'] = actor
                if not task.ft_work_end_date:
                    vals['ft_work_end_date'] = now
            if vals:
                task.sudo().write(vals)

    def write(self, vals):
        # "Anyone can create an Internal Call" must not become "anyone can
        # create any task": a user who may not create tasks cannot turn an
        # Internal Call into another Task Type afterwards.
        if (vals.get('task_type', 'internal_call') != 'internal_call'
                and not self._ft_can_create_any_task()
                and self.filtered(
                    lambda task: task.task_type == 'internal_call')):
            raise UserError(_(
                "You are not allowed to change the Task Type of an Internal "
                "Call. Only a Technical Lead, Project Manager, Project "
                "Coordinator or Digital Marketing Manager can do that."
            ))
        # Same-day Deadline lock and Task Type change rules. First, before the
        # generic deadline checks below, so a locked same-day deadline is
        # refused with its own message rather than a "must be future" one.
        # ft_sprint_management depends on this module, so its write() wraps
        # this one: a week move (sprint_id) has already had the week's Sunday
        # injected as date_deadline by the time it gets here.
        if self._ft_same_day_rules_apply() and 'task_type' in vals:
            new_type = vals['task_type']
            changing = self.filtered(lambda task: task.task_type != new_type)
            if (changing and changing != self
                    and 'date_deadline' not in vals
                    and self._ft_requires_same_day_deadline(new_type)):
                # The auto-set deadline belongs to the tasks whose type is
                # actually changing; the rest keep theirs. Split the write so
                # each half gets the right values.
                res = (self - changing).write(vals)
                changing.write(vals)
                return res
            prepared = changing._ft_prepare_task_type_change(vals)
            if 'date_deadline' in prepared and 'date_deadline' not in vals:
                # The today deadline was added here, below the overrides that
                # react to a deadline change (ft_sprint_management re-syncs the
                # Week only for a date_deadline in ITS vals). Re-enter through
                # the full write() chain so they see it; the re-entry carries
                # date_deadline, so it does not come back to this branch.
                return self.write(prepared)
            vals = prepared
        if self._ft_same_day_rules_apply() and 'date_deadline' in vals:
            self._ft_check_same_day_deadline_lock(vals)
            self._ft_check_qa_deadline_lock(vals)

        deadline_changed = self.env['project.task']
        if 'date_deadline' in vals:
            new_deadline = (
                fields.Datetime.to_datetime(vals['date_deadline'])
                if vals['date_deadline'] else False
            )
            # Validate before super().write so form edits, imports and combined
            # stage/deadline updates cannot pass through a later sudo path. This
            # includes Administrators: their exemption is only from the 24-hour
            # minimum, never from the basic future-deadline rule. A migration
            # must opt out explicitly instead of inheriting a broad sudo bypass.
            if not self.env.context.get('skip_ft_deadline_validation'):
                if not new_deadline:
                    raise ValidationError(_("Deadline is required."))
                if new_deadline <= fields.Datetime.now():
                    raise ValidationError(_(
                        "Deadline must be a future date and time.\n\n"
                        "Select a Deadline later than the current date and time."
                    ))
            deadline_changed = self.filtered(
                lambda task: bool(task.date_deadline)
                and task.date_deadline != new_deadline
            )
            # A completed task's deadline is the PM's to move, and normally
            # through "Reopen for Rework". Without this, anyone could re-date a
            # delivered task and turn an Overdue completion into On Time.
            self._check_final_stage_deadline_change(new_deadline)

        if 'stage_id' in vals:
            # First, before any other stage rule: leaving a final stage is only
            # possible through the reopen wizard, so the user is pointed at it
            # rather than at a role rule that would not help them.
            self._check_reopen_via_wizard(vals['stage_id'])
            self._check_planned_stage_write(vals['stage_id'])
            self._check_rework_stage_write(vals['stage_id'])
            self._check_user_story_stage_move(vals['stage_id'])

        # Count reopens: a task leaving a delivered stage for an open one is
        # rework. Snapshot which records were in a final stage BEFORE the super()
        # call, because stage_id is what we are about to change.
        #
        # Uses the same _ft_final_stage_ids test as the delivery metrics rather
        # than raw `fold`, or a task moved out of Completed would not be counted
        # as reopened on a stage set whose fold flag is unticked — which is every
        # stage set in this database.
        if 'stage_id' not in vals:
            res = super().write(vals)
            self._ft_validate_written(vals)
            for task in deadline_changed:
                task.sudo().write({
                    'ft_deadline_change_count':
                        task.ft_deadline_change_count + 1,
                })
            return res
        final_ids = set(self._ft_final_stage_ids())
        was_final = {t.id: t.stage_id.id in final_ids for t in self}
        was_working = {
            t.id: (t.stage_id.name or '').strip().lower() == 'working'
            for t in self
        }
        was_testing = {
            t.id: (t.task_type == 'user_story'
                   and (t.stage_id.name or '').strip().lower() == 'testing')
            for t in self
        }
        was_stage = {t.id: t.stage_id.id for t in self}
        via_reopen_wizard = self._ft_is_reopen_wizard_call()
        # The acting user for every audit stamp below. Normally env.user; on
        # the wizard's sudo write, the user who confirmed the wizard.
        actor = self._ft_actor_id()
        res = super().write(vals)
        for task in deadline_changed:
            task.sudo().write({
                'ft_deadline_change_count': task.ft_deadline_change_count + 1,
            })
        now = fields.Datetime.now()
        # Working, or Reopen: the rework stage a task goes to instead of
        # going back to Working.
        moved_to_working = self.filtered(
            lambda t: (t.stage_id.id != was_stage.get(t.id)
                       and (t.stage_id.name or '').strip().lower()
                       in ('working', 'reopen'))
        )
        stage_changed = self.filtered(
            lambda t: t.stage_id.id != was_stage.get(t.id))
        completed = self.filtered(
            lambda t: (not was_final.get(t.id)
                       and t.stage_id.id in final_ids
                       and t.state != '1_canceled')
        )
        reopened = self.filtered(
            lambda t: (
                # User Story rework starts as soon as QA rejects Testing back
                # to Working; it no longer needs an incorrect first completion.
                (was_testing.get(t.id)
                 and (t.stage_id.name or '').strip().lower() == 'working')
                # Every entry into the Reopen stage is a reopen, whatever the
                # task type and wherever it came from (Testing, Completed, a
                # re-opened bug).
                or (t.stage_id.id != was_stage.get(t.id)
                    and (t.stage_id.name or '').strip().lower() == 'reopen')
                # Preserve the existing Completed -> open behaviour for every
                # other task type.
                or (t.task_type != 'user_story'
                    and was_final.get(t.id)
                    and t.stage_id.id not in final_ids)
                # "Reopen for Rework" counts for EVERY task type, User Story
                # included (its Completed -> Working is otherwise not a
                # reopen). A filter, so a non-User-Story task matching both
                # clauses is still counted once.
                or (via_reopen_wizard
                    and was_final.get(t.id)
                    and t.stage_id.id not in final_ids)
            )
        )
        # A return to Working starts a fresh execution/rework cycle. sudo is
        # limited to these readonly audit fields; the actor remains env.user.
        #
        # Worked By and Completed By track the CURRENT cycle — who is on it now,
        # and nobody has completed it again yet — so both are rewritten on every
        # entry to Working. ft_work_start_date does not: it is the first time
        # work began and is written only while it is still empty. Splitting the
        # write in two is what lets the two kinds of field disagree.
        if moved_to_working:
            moved_to_working.sudo().write({
                'ft_worked_by_id': actor,
                'ft_completed_by_id': False,
            })
            # ft_work_end_date is deliberately NOT cleared here. It holds the
            # last time work finished; blanking it on reopen would lose that
            # for as long as the rework ran, and would lose it for good if the
            # task were closed or cancelled instead of completed again.
            first_working = moved_to_working.filtered(
                lambda t: not t.ft_work_start_date)
            if first_working:
                first_working.sudo().write({'ft_work_start_date': now})
        # Worked By names whoever last changed the task's status, on EVERY
        # stage change (Working, Testing, Completed, reopen...), not only on
        # entry to Working.
        if stage_changed:
            stage_changed.sudo().write({'ft_worked_by_id': actor})
        # date_end is Odoo's standard Completed Date. Core only stamps it for
        # folded stages, while this PMS also treats a stage named "Completed"
        # as final, so fill it for those (unfolded) stages too. Capture the same
        # timestamp and actor in the work audit fields.
        if completed:
            completed.sudo().write({
                'date_end': now,
                'ft_completed_by_id': actor,
                'ft_work_end_date': now,
                # Core's `state` is what Odoo means by closed: is_closed, the
                # Open and Closed filters, the subtask counters and the rotting
                # rules all search it, and NOTHING in this PMS ever set it.
                # Worse, _compute_state depends on stage_id and resets an open
                # task to In Progress, so moving a task INTO Completed actively
                # re-stamped it as in progress. The Open filter therefore
                # returned every completed task, and the badge on a finished
                # task read "In Progress".
                #
                # Stamped here, next to date_end, because this is already the
                # one place that knows a task has just been completed by this
                # PMS's own definition (_ft_final_stage_ids — a folded stage or
                # one named Completed), which is the definition core's `fold`
                # flag cannot supply on a stage set where nobody ticked it.
                'state': '1_done',
            })
        # And the way back. _compute_state cannot do this for us: it only
        # reopens a task whose state is NOT already closed, so once state is
        # 1_done it would stay 1_done through every later stage move, and a
        # task dragged out of Completed would stay "closed" for ever.
        # '1_canceled' is left alone deliberately — a cancelled task that is
        # moved about is still cancelled, and is not something to quietly
        # reopen.
        reopened_state = self.filtered(
            lambda t: (was_final.get(t.id)
                       and t.stage_id.id not in final_ids
                       # 1_deployed: Deployed, ft_amc_payment_milestone, counts as done
                       and t.state in ('1_done', '1_deployed'))
        )
        if reopened_state:
            reopened_state.sudo().write({'state': '01_in_progress'})
        for task in reopened:
            # sudo: the counter is readonly to users, and whoever drags the card
            # back may not have write access to a field they never edit directly.
            task.sudo().write({
                'ft_reopen_count': task.ft_reopen_count + 1,
                'ft_reopened_date': now,
            })
        self._ft_validate_written(vals)
        if 'project_id' in vals or 'module_id' in vals:
            self._ft_sync_module_to_project()
        return res

    # ------------------------------------------------------------------
    # Same-day deadline (every type except User Story and Testing)
    # ------------------------------------------------------------------
    @api.model
    def _ft_requires_same_day_deadline(self, task_type):
        """Whether ``task_type`` is same-day work (deadline = today)."""
        return bool(task_type) and task_type not in SAME_DAY_DEADLINE_EXEMPT_TYPES

    @api.model
    def _ft_user_tz(self):
        try:
            return pytz.timezone(
                self.env.context.get('tz') or self.env.user.tz or 'UTC')
        except pytz.UnknownTimeZoneError:
            return pytz.utc

    @api.model
    def _ft_today_end_utc(self):
        """Today 23:59:59 in the user's timezone, as a naive UTC datetime.

        The same conversion as ft_sprint_management's week_utils
        .local_day_bounds(end_of_day=True), restated here because this module
        cannot depend on that one. "Today" is the user's local day, the same
        calendar _ft_local_date judges deadlines by.
        """
        tz = self._ft_user_tz()
        today = datetime.now(pytz.utc).astimezone(tz).date()
        return tz.localize(datetime.combine(today, time(23, 59, 59))).astimezone(
            pytz.utc).replace(tzinfo=None)

    @api.model
    def _ft_type_label(self, task_type):
        return dict(
            self._fields['task_type']._description_selection(self.env)
        ).get(task_type, task_type or '')

    def _ft_task_type_label(self):
        self.ensure_one()
        return self._ft_type_label(self.task_type)

    def _ft_same_day_rules_apply(self):
        """Whether write() enforces the same-day lock / type-change rules.

        Superuser is exempt (crons, migrations, the reopen wizard's sudo write,
        which validates its own deadline in _ft_validate_reopen_deadline), as
        is an explicit skip_ft_deadline_validation context.
        """
        return not (self.env.su
                    or self.env.context.get('skip_ft_deadline_validation'))

    @staticmethod
    def _ft_deadline_value(value):
        """A date_deadline write value as a naive datetime, seconds precision."""
        value = fields.Datetime.to_datetime(value) if value else False
        return value.replace(microsecond=0) if value else False

    def _ft_check_same_day_deadline_lock(self, vals):
        """A same-day task's Deadline is fixed once the task exists.

        Applies to every task whose RESULTING type (the type in ``vals``, else
        its current one) is same-day, unless the write also changes its type:
        a change of type is governed by _ft_prepare_task_type_change instead.
        This also refuses a week move (ft_sprint_management injects the week's
        Sunday as the deadline), which is intended: same-day work does not
        move between weeks.
        """
        new_deadline = self._ft_deadline_value(vals['date_deadline'])
        for task in self:
            resulting_type = vals.get('task_type', task.task_type)
            if not self._ft_requires_same_day_deadline(resulting_type):
                continue
            if 'task_type' in vals and vals['task_type'] != task.task_type:
                continue
            if new_deadline != self._ft_deadline_value(task.date_deadline):
                raise UserError(_(
                    "%(type)s tasks are due on the day they are created; the "
                    "deadline cannot be changed.\n\nTask: %(task)s\n\n"
                    "This also means a %(type)s task cannot be moved to "
                    "another week.",
                    type=self._ft_type_label(resulting_type),
                    task=task.name or '',
                ))

    @api.model
    def _ft_is_qa_deadline_restricted(self):
        """QA Group members (Administrators aside) may not move a Deadline."""
        user = self.env.user
        return (not self.env.su
                and user.has_group('bt_project_customization.group_qa_group')
                and not user.has_group('base.group_system'))

    def _ft_check_qa_deadline_lock(self, vals):
        """Refuse a QA Group member changing an existing task's Deadline.

        Setting the first Deadline of a task that has none is allowed, and so
        is the new Deadline a change of Task Type asks for
        (_ft_prepare_task_type_change governs that one).
        """
        if not self._ft_is_qa_deadline_restricted():
            return
        new_deadline = self._ft_deadline_value(vals['date_deadline'])
        for task in self:
            if not task.date_deadline:
                continue
            if 'task_type' in vals and vals['task_type'] != task.task_type:
                continue
            if new_deadline != self._ft_deadline_value(task.date_deadline):
                raise UserError(_(
                    "QA users are not allowed to change the deadline of a "
                    "task.\n\nTask: %(task)s\n\nPlease ask the Project "
                    "Manager to update it.",
                    task=task.name or '',
                ))

    def _ft_prepare_task_type_change(self, vals):
        """Validate (and complete) ``vals`` for tasks whose Task Type changes.

        ``self`` is only the tasks whose type actually changes, so an unrelated
        edit that merely repeats the current type checks nothing. Runs BEFORE
        super().write(), so a refused change leaves nothing half-saved.
        Returns the values to write (a copy when a deadline is added).

        - To a same-day type: no deadline in ``vals`` -> today 23:59:59 local
          is set (refused for a completed task, whose deadline is the PM's and
          moves only through "Reopen for Rework"); a deadline in ``vals`` must
          fall on today (local).
        - To User Story: the resulting deadline (``vals`` or current) must be
          in the future and, for a non-Administrator, at least
          USER_STORY_MIN_DEADLINE_HOURS ahead.
        - Testing keeps ft_pms_planning_workflow's own week rules only.

        The form (_onchange_task_type_ft_deadline) clears the Deadline on any
        change of type and has the user choose it, so from the form ``vals``
        normally carries date_deadline; the today default here is for RPC
        callers that change only the type.
        """
        if not self:
            return vals
        new_type = vals['task_type']
        type_label = self._ft_type_label(new_type)
        if self._ft_requires_same_day_deadline(new_type):
            if 'date_deadline' not in vals:
                final_ids = set(self._ft_final_stage_ids())
                completed = self.filtered(
                    lambda task: task.stage_id.id in final_ids)
                if completed:
                    raise UserError(_(
                        "%(type)s tasks are due on the day they are created, "
                        "so changing a task to %(type)s sets its Deadline to "
                        "today. A completed task's deadline cannot be moved: "
                        "use 'Reopen for Rework' first.\n\nTask: %(task)s",
                        type=type_label, task=completed[0].name or '',
                    ))
                return dict(vals, date_deadline=self._ft_today_end_utc())
            new_deadline = self._ft_deadline_value(vals['date_deadline'])
            today = self._ft_local_date(fields.Datetime.now())
            if not new_deadline or self._ft_local_date(new_deadline) != today:
                raise UserError(_(
                    "%(type)s tasks are due on the day they are created. When "
                    "changing the Task Type to %(type)s, the Deadline must be "
                    "today.",
                    type=type_label,
                ))
            return vals
        if new_type == 'user_story':
            now = fields.Datetime.now()
            is_admin = self.env.user.has_group('base.group_system')
            minimum = now + timedelta(hours=USER_STORY_MIN_DEADLINE_HOURS)
            for task in self:
                deadline = (self._ft_deadline_value(vals['date_deadline'])
                            if 'date_deadline' in vals else task.date_deadline)
                if (not deadline or deadline <= now
                        or (not is_admin and deadline < minimum)):
                    raise UserError(_(
                        "User Story tasks need a deadline at least %(hours)s "
                        "hours ahead. Set a new Deadline when changing the "
                        "Task Type to User Story.\n\nTask: %(task)s",
                        hours=USER_STORY_MIN_DEADLINE_HOURS,
                        task=task.name or '',
                    ))
        return vals

    def _check_same_day_deadline(self):
        """On CREATE, a same-day task's Deadline must fall on today (local).

        Called from create() only. After create the deadline is locked by
        write() (_ft_check_same_day_deadline_lock), and a change of Task Type
        is checked by _ft_prepare_task_type_change. Superuser (imports,
        automation) is exempt.
        """
        if self.env.su:
            return
        today = self._ft_local_date(fields.Datetime.now())
        for task in self:
            if not self._ft_requires_same_day_deadline(task.task_type):
                continue
            if (not task.date_deadline
                    or self._ft_local_date(task.date_deadline) != today):
                raise UserError(_("%s tasks must be due today.")
                                % task._ft_task_type_label())

    @api.depends('task_type')
    def _compute_ft_deadline_locked(self):
        """Whether the form's Deadline is readonly (see the form view).

        A saved same-day task's Deadline is locked by write()
        (_ft_check_same_day_deadline_lock) for as long as its Task Type stays
        what was saved. A change of Task Type unlocks it: the onchange below
        clears the Deadline and the user chooses the new one, which
        _ft_prepare_task_type_change validates (today for a same-day type).
        ``_origin`` is the saved record both inside an onchange (where ``id``
        is a NewId) and outside it (where it is the record itself).
        """
        # QA Group members cannot move the Deadline of a saved task at all
        # (_ft_check_qa_deadline_lock enforces it in write()).
        qa_restricted = self._ft_is_qa_deadline_restricted()
        for task in self:
            origin = task._origin
            unchanged_type = origin.task_type == task.task_type
            task.ft_deadline_locked = bool(
                origin.id and unchanged_type
                and (self._ft_requires_same_day_deadline(task.task_type)
                     or (qa_restricted and origin.date_deadline)))

    @api.model
    def _ft_new_deadline_hint(self, task_type):
        """The rule the new Deadline must satisfy for ``task_type``, as text."""
        type_label = self._ft_type_label(task_type)
        if self._ft_requires_same_day_deadline(task_type):
            return _(
                "%(type)s tasks are due today: choose a Deadline later today "
                "(by 23:59).", type=type_label)
        if task_type == 'user_story':
            return _(
                "Choose a Deadline at least %(hours)s hours ahead for a "
                "User Story.", hours=USER_STORY_MIN_DEADLINE_HOURS)
        return _("Choose a new Deadline for %(type)s.", type=type_label)

    @api.onchange('task_type')
    def _onchange_task_type_ft_deadline(self):
        """Keep the form's Deadline in step with the Task Type.

        On a SAVED task, EVERY change of Task Type clears the Deadline and asks
        for a new one (ft_deadline_locked unlocks the field for it): onto a
        same-day type a time later today, onto User Story at least 24 hours
        ahead, onto Testing its own week rules. write() validates the choice
        in _ft_prepare_task_type_change. Choosing the saved type again
        restores the saved deadline, the locked one for a same-day type.

        On a NEW task a same-day type prefills today 23:59:59 local, and moving
        off a same-day type clears that default so a real deadline is chosen.

        A COMPLETED task is left alone: its Deadline is readonly in the form
        and moves only through "Reopen for Rework"; write() rules on the type
        change itself.
        """
        if self._origin.id:
            if (self._origin.task_type == self.task_type
                    or self._origin.ft_is_in_final_stage):
                self.date_deadline = self._origin.date_deadline
                return
            self.date_deadline = False
            return {'warning': {
                'title': _("Choose a new Deadline"),
                'message': self._ft_new_deadline_hint(self.task_type),
            }}
        if self._ft_requires_same_day_deadline(self.task_type):
            today_end = self._ft_today_end_utc()
            if self.date_deadline != today_end:
                self.date_deadline = today_end
            return
        from_same_day = bool(self.date_deadline) and (
            self._ft_deadline_value(self.date_deadline)
            == self._ft_today_end_utc())
        if not from_same_day:
            return
        self.date_deadline = False
        return {'warning': {
            'title': _("Choose a new Deadline"),
            'message': self._ft_new_deadline_hint(self.task_type),
        }}

    # ------------------------------------------------------------------
    # Reopen for Rework
    # ------------------------------------------------------------------
    @api.depends('stage_id', 'stage_id.fold', 'stage_id.name')
    def _compute_ft_is_in_final_stage(self):
        final_ids = set(self._ft_final_stage_ids())
        for task in self:
            task.ft_is_in_final_stage = task.stage_id.id in final_ids

    def _ft_is_reopen_wizard_call(self):
        """True only for the reopen wizard's own (sudo) write."""
        return bool(self.env.su and self.env.context.get(FT_REOPEN_CTX_KEY))

    def _ft_actor_id(self):
        """The user to stamp in the Worked By / Testing / Completed audit.

        env.user, unless this is a sudo write that names the real user in its
        context (the reopen wizard). Ignored without su so that a client
        cannot put somebody else's name on a stage move.
        """
        real_uid = self.env.context.get(FT_REAL_UID_CTX_KEY)
        if real_uid and self.env.su:
            return int(real_uid)
        return self.env.user.id

    def _ft_user_can_reopen(self, user=None):
        """The project's PM, a PM / Project Coordinator / Digital Marketing
        Manager job, or an admin.

        project.user_id counts on its own, so a PM by project who carries no
        Project Manager job title is still the PM for this purpose.
        """
        self.ensure_one()
        user = user or self.env.user
        if user.has_group('base.group_system'):
            return True
        if self.project_id and self.project_id.sudo().user_id == user:
            return True
        employee = user.sudo().employee_id
        job_name = (employee.job_id.name or '').strip().lower() if employee else ''
        return job_name in PM_JOB_NAMES + DIGITAL_MARKETING_MANAGER_JOB_NAMES

    def _ft_check_reopen_permission(self):
        for task in self:
            if not task._ft_user_can_reopen():
                raise AccessError(_(
                    "Only the Project Manager can reopen a completed task and "
                    "set its new deadline."
                ))

    def _check_reopen_via_wizard(self, target_stage_id):
        """Block every move out of a final stage except the reopen wizard's.

        Moving INTO a final stage is untouched (ft_task_hours_tracker's
        auto-complete cron, ordinary completions). Superuser is exempt: the
        wizard writes as sudo after its own permission and deadline checks,
        and system code relies on the same exemption everywhere else here.
        """
        if self.env.su:
            return
        final_ids = set(self._ft_final_stage_ids())
        if target_stage_id and target_stage_id in final_ids:
            return
        if any(task.stage_id.id in final_ids for task in self):
            # A completed task is reopened by moving it to the Reopen status:
            # testers, the Project Manager / Coordinator and administrators.
            target = self.env['project.task.type'].browse(target_stage_id).exists()
            if (target.name or '').strip().lower() == 'reopen':
                employee = self.env.user.sudo().employee_id
                job_name = (employee.job_id.name or '').strip().lower() if employee else ''
                if (job_name in TESTER_JOB_NAMES
                        or all(task._ft_user_can_reopen() for task in self)):
                    return
                raise UserError(_(
                    "Only a Tester, the Project Manager, a Project "
                    "Coordinator or a Digital Marketing Manager can reopen "
                    "a completed task."))
            raise UserError(_(
                "A completed task can only be moved to the Reopen status."))

    def _check_final_stage_deadline_change(self, new_deadline):
        """Only the PM may change the deadline of a task in a final stage."""
        if self.env.su:
            return
        final_ids = set(self._ft_final_stage_ids())
        for task in self:
            if (task.stage_id.id in final_ids
                    and task.date_deadline != new_deadline
                    and not task._ft_user_can_reopen()):
                raise UserError(_(
                    "Only the Project Manager can change the deadline of a "
                    "completed task. Use 'Reopen for Rework' to send it back "
                    "with a new deadline."
                ))

    def _ft_validate_reopen_deadline(self, new_deadline):
        """The reopen wizard's deadline rules, checked before anything is written.

        The same rules as _check_deadline_required, which the wizard's sudo
        write would otherwise skip: a future date and time, for a same-day
        type a time later TODAY (local), and for a User Story the 24-hour
        notice unless the user is an Administrator.
        """
        self.ensure_one()
        new_deadline = fields.Datetime.to_datetime(new_deadline)
        now = fields.Datetime.now()
        if not new_deadline:
            raise UserError(_("A new deadline is required to reopen the task."))
        if new_deadline <= now:
            raise UserError(_(
                "The new deadline must be a future date and time.\n\n"
                "Select a Deadline later than the current date and time."
            ))
        # A same-day type is reopened for TODAY: its deadline is otherwise
        # locked to the day it was created, and a reopen must not be a way
        # to push it to another day.
        if (self._ft_requires_same_day_deadline(self.task_type)
                and self._ft_local_date(new_deadline)
                != self._ft_local_date(now)):
            raise UserError(_(
                "%(type)s tasks are due on the day they are worked on: the new "
                "deadline must be later today (by 23:59).\n\nTask: %(task)s",
                type=self._ft_task_type_label(), task=self.name or '',
            ))
        if (self.task_type == 'user_story'
                and not self.env.user.has_group('base.group_system')
                and new_deadline < now + timedelta(
                    hours=USER_STORY_MIN_DEADLINE_HOURS)):
            raise UserError(_(
                "Deadline must be at least %s hours from the current time "
                "for User Story tasks.\n\nTask: %s"
            ) % (USER_STORY_MIN_DEADLINE_HOURS, self.name or ''))

    def _ft_working_stage(self):
        """The Working stage the task is reopened into.

        The stage named Working linked to the task's project, falling back to
        ft_sprint_management's shared Working stage when that module is
        installed.
        """
        self.ensure_one()
        Stage = self.env['project.task.type'].sudo()
        stage = Stage.browse()
        if self.project_id:
            stage = Stage.search([
                ('project_ids', 'in', self.project_id.id),
                ('name', '=ilike', 'working'),
            ], order='sequence, id', limit=1)
        if not stage:
            stage = self.env.ref('ft_sprint_management.task_stage_working',
                                 raise_if_not_found=False) or Stage.browse()
            stage = stage.sudo().exists()
        return stage

    def _ft_reopen_stage(self):
        """The Reopen (rework) stage of the task's project, falling back to
        ft_sprint_management's shared Reopen stage."""
        self.ensure_one()
        Stage = self.env['project.task.type'].sudo()
        stage = Stage.browse()
        if self.project_id:
            stage = Stage.search([
                ('project_ids', 'in', self.project_id.id),
                ('name', '=ilike', 'reopen'),
            ], order='sequence, id', limit=1)
        if not stage:
            stage = self.env.ref('ft_sprint_management.task_stage_reopen',
                                 raise_if_not_found=False) or Stage.browse()
            stage = stage.sudo().exists()
        return stage

    def _ft_reopen_for_bug(self, bug_name=None):
        """A bug of the task was re-opened: a task in Testing or Completed
        goes to Reopen by itself. Planned / Working / Reopen tasks, and
        cancelled ones, are left where they are. The deadline is not touched."""
        final_ids = set(self._ft_final_stage_ids())
        for task in self.sudo():
            stage_name = (task.stage_id.name or '').strip().lower()
            if task.state == '1_canceled' or not (
                    stage_name == 'testing' or task.stage_id.id in final_ids):
                continue
            reopen = task._ft_reopen_stage()
            if not reopen:
                continue
            task.with_context(**{
                FT_REOPEN_CTX_KEY: True,
                FT_REAL_UID_CTX_KEY: self.env.uid,
            }).write({'stage_id': reopen.id})
            task.message_post(
                body=_("Moved to Reopen: bug %s was re-opened.", bug_name or ''),
                author_id=self.env.user.partner_id.id,
                message_type='comment', subtype_xmlid='mail.mt_note')
        return True

    def action_ft_open_reopen_wizard(self):
        """Header button: open "Reopen for Rework" for a completed task."""
        self.ensure_one()
        self._ft_check_reopen_permission()
        if not self.ft_is_in_final_stage:
            raise UserError(_("Only a completed task can be reopened."))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Reopen for Rework'),
            'res_model': 'ft.task.reopen.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_task_id': self.id},
        }

    def _ft_reopen_for_rework(self, new_deadline, reason=None):
        """Reopen this completed task into Reopen with a new deadline.

        Permission and deadline are checked first, so nothing is written on
        failure. The write itself is ONE sudo write of stage + deadline:
        the user-story role rules are not what governs a reopen (the PM rule
        above is), and a PM must not meet a "Testers only" error halfway.
        The real user is carried in the context for the audit stamps.
        ``reason`` is optional (the wizard no longer asks for one); when
        given it is logged in the chatter note and the deadline change log.
        """
        self.ensure_one()
        self._ft_check_reopen_permission()
        if not self.ft_is_in_final_stage:
            raise UserError(_("Only a completed task can be reopened."))
        reason = (reason or '').strip()
        self._ft_validate_reopen_deadline(new_deadline)
        working = self._ft_reopen_stage()
        if not working:
            raise UserError(_(
                "No Reopen stage was found for project %s.") % (
                self.project_id.display_name or ''))
        log_reason = 'Reopened for rework'
        if reason:
            log_reason = '%s: %s' % (log_reason, reason)
        self.sudo().with_context(**{
            FT_REOPEN_CTX_KEY: True,
            FT_REAL_UID_CTX_KEY: self.env.uid,
            FT_DEADLINE_REASON_CTX_KEY: log_reason,
        }).write({
            'stage_id': working.id,
            'date_deadline': new_deadline,
        })
        body = Markup('<p><b>%s</b></p><p>%s: %s</p>') % (
            _('Reopened for rework'),
            _('New deadline'),
            format_datetime(self.env, new_deadline),
        )
        if reason:
            body += Markup('<p>%s: %s</p>') % (_('Reason'), reason)
        self.sudo().message_post(
            body=body,
            author_id=self.env.user.partner_id.id,
            message_type='comment',
            subtype_xmlid='mail.mt_note',
        )
        return True

    def _ft_validate_written(self, vals):
        """Re-run the required-field rules for whatever this write touched.

        These rules cannot be left to their @api.constrains decorators alone,
        for a reason that is easy to miss and silently disables them:
        _validate_fields() runs EVERY constraint method as sudo
        (odoo/orm/models.py, "run constrains just as sudoed computed-stored
        fields"). Each of these checks opens with `if self.env.su: return` so
        that imports and migrations are not blocked — which means that whenever
        the ORM is the caller, the guard sees su and the check returns without
        doing anything.

        create() already worked around this by calling the checks outright. Only
        create() did, so the rules held on a new task and then evaporated: an
        existing task's Estimated could be edited back to 0 and saved. Calling
        them here, from the user's own environment rather than the sudoed one
        the ORM would have handed them, is what makes them hold for an edit too.

        Keyed on what is actually in `vals`, so editing a description or moving
        a stage still does not drag the whole legacy backlog through validation.
        """
        if 'estimated' in vals or 'project_id' in vals:
            self._check_estimated_required()
        if 'user_ids' in vals or 'task_type' in vals:
            self._check_user_story_single_assignee()
        # NOT keyed on task_source. _check_deadline_required never reads it —
        # only date_deadline and task_type — so re-running it because somebody
        # classified the work validated a field the edit had not touched, and
        # any task whose deadline had already passed could no longer be saved
        # at all. Classifying a task and moving it to Completed is exactly that
        # edit, and it was refused with "Deadline must be a future date and
        # time" about a deadline nobody was changing. task_type stays: the
        # User Story minimum below is keyed on it.
        if any(field in vals for field in ('date_deadline', 'task_type')):
            self._check_deadline_required()
        if any(field in vals for field in (
                'task_type', 'task_source', 'project_id',
                'source_ticket_id', 'unplanned_reason')):
            self._check_task_source_rules()

    @api.constrains(
        'task_type', 'task_source', 'project_id',
        'source_ticket_id', 'unplanned_reason',
    )
    def _check_task_source_rules(self):
        """Validate Task Source and its conditional supporting evidence.

        IMPLEMENTATION PROJECTS ONLY. Task Source describes a position in the
        Implementation delivery timeline — scoped up front (Planned), came up
        during the build (Unplanned), or asked for after the client had signed
        the delivery off (Change Request / Enhancement). AMC and General run
        Started -> Working -> Completed, where no stage answers "was this
        scoped up front" and there is no signed-off delivery for a change to
        be a change TO.

        Applied to all three types the rules were not merely irrelevant, they
        were unsatisfiable. _ft_task_source stamps a General project's tasks
        'planned', and the Planned rule below demands the project be in
        Discovery — a stage General does not have — so no task in a General
        project could be saved at all. AMC is stamped False, which the User
        Story rule rejects as a missing Task Source, with nothing in the
        project to fill it in from.

        The field itself stays on the form for every type: a person may still
        classify AMC or General work by hand, and Change Request or
        Enhancement chosen deliberately is worth recording. It is only the
        enforcement that is Implementation's.
        """
        for task in self:
            # Tested per task rather than once for the recordset: a single
            # write may span tasks in projects of different types. A task with
            # no project at all keeps the rules — it has no type to exempt it,
            # and Task Source is still the only record of where the work came
            # from.
            if (task.project_id
                    and task.project_id.ft_project_type != 'implementation'):
                continue

            if task.project_id.ft_project_type == 'implementation':
                stage_name = (
                    task.project_id.stage_id.with_context(lang='en_US').name or ''
                ).strip().lower()
                in_discovery = stage_name in DISCOVERY_STAGE_NAMES
                if in_discovery and task.task_source in ('unplanned', 'change_request', 'enhancement'):
                    raise ValidationError(_(
                        "Only Planned Task Source is allowed when the Implementation "
                        "project is in Discovery."
                    ))
                if (not in_discovery
                        and task.task_source == 'planned'
                        and task.task_type in ('user_story', 'testing')):
                    raise ValidationError(_(
                        "Planned Task Source is allowed only when the Implementation "
                        "project is in Discovery."
                    ))

            if task.task_source in TICKET_REQUIRED_SOURCES:
                # The label rather than the stored key, so the message reads
                # "Change Request" / "Enhancement" and stays right if either is
                # ever renamed.
                source_label = dict(
                    task._fields['task_source']._description_selection(task.env)
                ).get(task.task_source, task.task_source)
                if not task.source_ticket_id:
                    raise ValidationError(_(
                        "A customer-created Ticket is required when Task Source "
                        "is %s."
                    ) % source_label)
                ticket = task.source_ticket_id
                if ticket.channel != 'portal':
                    raise ValidationError(_(
                        "The %s Ticket must be a customer-created portal "
                        "ticket."
                    ) % source_label)
                if task.project_id and ticket.project_id != task.project_id:
                    raise ValidationError(_(
                        "The selected customer Ticket must belong to the same "
                        "project as the task."
                    ))

            if task.task_source == 'unplanned':
                reason = (task.unplanned_reason or '').strip()
                if len(reason) < UNPLANNED_REASON_MIN_LEN:
                    raise ValidationError(_(
                        "Unplanned Reason is required and must contain at least "
                        "%s characters."
                    ) % UNPLANNED_REASON_MIN_LEN)

    @api.constrains('project_id')
    def _check_task_project_required(self):
        if self.env.su:
            return
        for task in self:
            if not task.project_id:
                raise ValidationError(_(
                    "Select a Project before saving the task. Private tasks are not allowed."
                ))

    @api.constrains('task_type', 'task_source')
    def _check_task_source_required(self):
        """Require a source for User Story and Testing, including imports."""
        if self.env.su:
            return
        for task in self:
            if task.task_type in ('user_story', 'testing') and not task.task_source:
                raise ValidationError(_(
                    "Task Source is required for User Story and Testing tasks."
                ))

    def _check_planned_creation_permission(self):
        """Planned is an initial status reserved for PM, TL and Admin."""
        planned_tasks = self.filtered(
            lambda task: (task.stage_id.name or '').strip().lower() == 'planned'
        )
        if not planned_tasks or self.env.su \
                or self.env.user.has_group('base.group_system'):
            return
        employee = self.env.user.employee_id
        job_name = (
            (employee.sudo().job_id.name or '').strip().lower()
            if employee else ''
        )
        if job_name not in PLANNED_CREATE_JOB_NAMES:
            raise UserError(_(
                "Only a Project Manager, Project Coordinator, Technical Lead, "
                "Digital Marketing Manager or Administrator can create a task in Planned status."
            ))

    def _check_planned_stage_write(self, target_stage_id):
        """Never allow an existing task to be moved back into Planned."""
        if self.env.su:
            return
        target = self.env['project.task.type'].browse(target_stage_id).exists()
        if not target or (target.name or '').strip().lower() != 'planned':
            return
        moved_tasks = self.filtered(
            lambda task: (task.stage_id.name or '').strip().lower() != 'planned'
        )
        if moved_tasks:
            raise UserError(_(
                "Planned status can be assigned only during task creation. "
                "An existing task cannot be moved back to Planned."
            ))

    def _check_rework_stage_write(self, target_stage_id):
        """Working is entered once, from Planned; rework goes to Reopen.

        * Working: only from Planned. A task that has left Working never
          goes back to it.
        * Reopen: only from Testing, or from Completed through "Reopen for
          Rework" (a sudo write, exempt like every system write here).
        Every task type and every user; superuser is exempt.
        """
        if self.env.su:
            return
        target = self.env['project.task.type'].browse(target_stage_id).exists()
        target_name = (target.name or '').strip().lower() if target else ''
        if target_name not in ('working', 'reopen'):
            return
        for task in self:
            source_name = (task.stage_id.name or '').strip().lower()
            if source_name == target_name or not task.stage_id:
                continue
            if target_name == 'working' and source_name != 'planned':
                raise UserError(_(
                    "A task cannot be moved back to Working. Use the Reopen "
                    "status for rework: Testing → Reopen → Testing → "
                    "Completed.\n\nTask: %s", task.name or ''))
            if (target_name == 'reopen' and source_name != 'testing'
                    and not task.ft_is_in_final_stage):
                raise UserError(_(
                    "Only a task in Testing or Completed can be moved to "
                    "Reopen.\n\nTask: %s", task.name or ''))

    def _check_user_story_stage_move(self, target_stage_id):
        """Enforce the User Story workflow and its developer/tester ownership.

        This is server-side deliberately: Kanban drag/drop, the form statusbar,
        imports and direct RPC writes must all obey the same rule.
        """
        if self.env.su or self.env.user.has_group('base.group_system'):
            return

        target = self.env['project.task.type'].browse(target_stage_id).exists()
        if not target:
            raise ValidationError(_("The selected task stage does not exist."))
        target_name = (target.name or '').strip().lower()
        employee = self.env.user.employee_id
        job_name = (
            (employee.sudo().job_id.name or '').strip().lower()
            if employee else ''
        )

        # Project Coordinators and Digital Marketing Managers own the workflow
        # and may perform any stage movement, including Testing -> Completed.
        # The separate Planned-stage guard runs before this method, so even
        # master access cannot move an existing task back to Planned.
        if job_name in (PROJECT_COORDINATOR_JOB_NAMES
                        + DIGITAL_MARKETING_MANAGER_JOB_NAMES):
            return

        # Project Managers keep that same freedom over every OTHER transition,
        # but not over the final sign-off. Testing -> Completed is the point at
        # which work is declared delivered, and it is reserved for QA and the
        # Project Coordinator so that the person accountable for the schedule
        # cannot also be the person who declares the work finished.
        #
        # Falling through rather than raising here leaves the per-task loop to
        # decide: it skips tasks that are not User Stories and tasks already in
        # the target stage, so a PM is only ever stopped on a real User Story
        # sign-off. `role` stays None for them, and the `not role` test below
        # short-circuits before allowed_by_role is indexed.
        if job_name in PROJECT_MANAGER_JOB_NAMES and target_name != 'completed':
            return

        allowed_by_role = {
            'developer': {('planned', 'working'), ('working', 'testing'),
                          ('reopen', 'testing')},
            'tester': {('testing', 'reopen'), ('testing', 'completed'),
                       ('completed', 'reopen')},
        }
        if job_name in DEVELOPER_JOB_NAMES:
            role = 'developer'
        elif job_name in TESTER_JOB_NAMES:
            role = 'tester'
        else:
            role = None

        for task in self.filtered(lambda item: item.task_type == 'user_story'):
            source_name = (task.stage_id.name or '').strip().lower()
            if source_name == target_name:
                continue
            if (source_name not in USER_STORY_STAGE_NAMES
                    or target_name not in USER_STORY_STAGE_NAMES):
                raise ValidationError(_(
                    "User Story tasks must use this status flow: "
                    "Planned → Working → Testing → Completed, with "
                    "Testing → Reopen → Testing for rework."
                ))

            transition = (source_name, target_name)
            # Any assigned user may start work, regardless of their job role.
            if transition == ('planned', 'working') and self.env.user in task.user_ids:
                continue
            if role == 'developer' and self.env.user not in task.user_ids:
                raise UserError(_(
                    "Only a developer assigned to this User Story can move it "
                    "from Planned to Working, or from Working / Reopen to "
                    "Testing."
                ))
            if not role or transition not in allowed_by_role[role]:
                if target_name == 'completed':
                    raise UserError(_(
                        "Only a Software Tester, Junior Software Tester, "
                        "Tester Lead, Project Coordinator or Digital Marketing Manager can move a User "
                        "Story from Testing to Completed."
                    ))
                if role == 'developer':
                    raise UserError(_(
                        "Developers can move an assigned User Story only from "
                        "Planned to Working, or from Working / Reopen to "
                        "Testing. They cannot skip Testing or move it backwards."
                    ))
                if role == 'tester':
                    raise UserError(_(
                        "Testers can move a User Story only from Testing to "
                        "Completed, or from Testing / Completed to Reopen "
                        "for rework."
                    ))
                raise UserError(_(
                    "Only an assigned Developer, a Tester or a Project "
                    "Coordinator can change the status of a User Story."
                ))

    def _ft_can_create_any_task(self):
        """Whether the current user may create tasks of every Task Type."""
        if self.env.su or self.env.user.has_group('base.group_system'):
            return True
        employee = self.env.user.employee_id
        job_name = (
            (employee.sudo().job_id.name or '').strip().lower()
            if employee else ''
        )
        return job_name in TASK_CREATE_JOBS

    def _check_task_create_permission(self):
        if not self._ft_can_create_any_task():
            raise UserError(_(
                "You are not allowed to create tasks. Only a Technical Lead, "
                "Project Manager, Project Coordinator or Digital Marketing Manager can create tasks."
            ))

    # Estimate and deadline are required on every task from here on. They are
    # enforced as constraints rather than with `required=True` on the fields,
    # for two reasons that both matter:
    #
    #   estimated is a Float, so it is never NULL — it defaults to 0.0 and
    #       `required=True` would be satisfied by a zero, enforcing nothing. The
    #       real rule is "> 0", which only a constraint can express.
    #   date_deadline would take a NOT NULL column, and 6,936 of the 7,029 active
    #       tasks have no deadline — the upgrade would simply fail.
    #
    # A constraint also limits the blast radius on that legacy data: it fires on
    # create, and on write only when the field itself is being changed. Editing
    # an old task's description or moving its stage does not trip it, so the
    # backlog stays workable while everything new is complete.
    @api.constrains('estimated')
    def _check_estimated_required(self):
        # Superuser only: imports, migrations and scheduled jobs must not be
        # blocked. A plain administrator IS held to it, like task creation.
        if self.env.su:
            return
        for task in self:
            # Only tasks that belong to a project. A task with no project is a
            # private to-do that no project metric reads, so demanding an
            # estimate on it blocks the user for nothing.
            if task.project_id and task.estimated <= 0:
                raise ValidationError(_(
                    "Estimated time is required.\n\n"
                    "Task: %s\n\n"
                    "Enter how long this task is expected to take. Without it "
                    "the task cannot be counted in Delivery Efficiency, and it "
                    "lands in the Not Estimated figure on the dashboard."
                ) % (task.name or ''))

    @api.constrains('date_deadline', 'task_type')
    def _check_deadline_required(self):
        if self.env.su:
            return
        now = fields.Datetime.now()
        minimum_user_story_deadline = now + timedelta(
            hours=USER_STORY_MIN_DEADLINE_HOURS)
        is_admin = self.env.user.has_group('base.group_system')
        for task in self:
            if not task.date_deadline:
                raise ValidationError(_(
                    "Deadline is required.\n\n"
                    "Task: %s\n\n"
                    "Set the date this task is due. Without it the task can "
                    "never be judged on time or late — it is excluded from "
                    "On-Time Delivery and counted as Delivered Without Deadline."
                ) % (task.name or ''))
            if task.date_deadline <= now:
                raise ValidationError(_(
                    "Deadline must be a future date and time.\n\n"
                    "Task: %s\n\n"
                    "Select a Deadline later than the current date and time."
                ) % (task.name or ''))
            # Keyed on the task TYPE, not on where the work came from. The
            # rule is about the size of the unit of work: a User Story is a
            # planned piece of delivery that somebody has to pick up, estimate
            # against and schedule, so it cannot be dropped on them due the
            # same afternoon. Internal and external calls are the opposite —
            # interruptions, frequently same-day by their nature — and holding
            # them to a day's notice only pushed people into faking deadlines.
            #
            # This replaces the earlier Planned/Unplanned test, which cut
            # across the grain: it exempted every Change Request and
            # Enhancement User Story while catching same-day calls.
            if (task.task_type == 'user_story'
                    and not is_admin
                    and task.date_deadline < minimum_user_story_deadline):
                raise ValidationError(_(
                    "Deadline must be at least %s hours from the current time "
                    "for User Story tasks.\n\n"
                    "Task: %s"
                ) % (USER_STORY_MIN_DEADLINE_HOURS, task.name or ''))

    @api.constrains('task_type', 'user_ids')
    def _check_user_story_single_assignee(self):
        """A User Story, Testing, PM Activity, or TL Activity task can have only one assignee.

        Internal and external calls are routinely worked by multiple people and are exempt.
        """
        if self.env.context.get('install_mode') or self.env.context.get('import_file'):
            return
        for task in self:
            if task.task_type in SINGLE_ASSIGNEE_TASK_TYPES and len(task.user_ids) > 1:
                type_label = SINGLE_ASSIGNEE_TASK_TYPES.get(task.task_type, 'Task')
                raise ValidationError(_(
                    "A %(type_label)s can have only one assignee.\n\n"
                    "Task: %(name)s\n"
                    "Currently assigned to: %(assignees)s\n\n"
                    "Please leave a single assignee, or change the Task Type if this work is shared."
                ) % {
                    'type_label': type_label,
                    'name': task.name or '',
                    'assignees': ', '.join(task.user_ids.mapped('name')),
                })

    @api.constrains('name', 'project_id')
    def _check_task_title_length(self):
        # #2 - Task title must be at least TASK_TITLE_MIN_LEN characters.
        # Apply only to tasks belonging to a project: personal To-dos,
        # including the user onboarding to-do, are excluded.
        for task in self:
            if not task.project_id:
                continue
            if task.name and len(task.name.strip()) < TASK_TITLE_MIN_LEN:
                raise ValidationError(_(
                    "Task title must be at least %s characters long."
                ) % TASK_TITLE_MIN_LEN)

    @api.depends('timesheet_ids.ft_is_rework', 'timesheet_ids.unit_amount')
    def _compute_ft_rework_hours(self):
        for task in self:
            task.ft_rework_hours = round(sum(
                line.unit_amount for line in task.timesheet_ids
                if line.ft_is_rework
            ), 2)

    @api.model
    def ft_get_final_stage_ids(self):
        """Public wrapper so the web client can ask which stages are final.

        The status-bar confirmation needs this: it used to decide "is this a
        completion?" from the item's own ``isFolded`` flag, which is False on
        every stage in this database, so the dialog never once appeared. Odoo
        refuses RPC to names beginning with an underscore, hence the wrapper
        rather than exposing _ft_final_stage_ids directly.
        """
        return self._ft_final_stage_ids()

    @api.model
    def _ft_final_stage_ids(self):
        """Ids of every task stage that counts as DELIVERED.

        THE single answer to "is this stage finished" for the whole PMS: folded
        stages, plus any stage named in COMPLETED_STAGE_NAMES whether or not
        somebody remembered to tick Folded.

        Resolved to ids rather than filtering on ``stage_id.name`` inside each
        domain, because the stage name is a translated (jsonb) column — comparing
        it in a domain is slower and answers differently per language, and the
        same reasoning already governs the project-stage lookups in
        ft_project_dashboard.

        Archived stages are included: a task can still sit in one, and leaving
        them out would make that work vanish from delivered and open alike.
        """
        return self.env['project.task.type'].with_context(
            active_test=False
        ).search([
            '|',
            ('fold', '=', True),
            ('name', 'in', list(COMPLETED_STAGE_NAMES)),
        ]).ids

    # stage_id.name is in the depends because the set of final stages now turns
    # on the name too: renaming a stage to or from "Completed" has to recompute
    # the tasks sitting in it, or their completion date would silently disagree
    # with what the metrics count.
    @api.depends('date_end', 'date_last_stage_update',
                 'stage_id.fold', 'stage_id.name')
    def _compute_ft_completion_date(self):
        """The delivery date, with a fallback for a missing ``date_end``.

        Odoo stamps ``date_end`` in ``update_date_end()`` only when ``stage_id``
        is written, and writes False whenever the target stage is not folded. So
        a task that entered Completed while that stage was still unfolded — the
        flag being ticked afterwards — sits in a folded stage forever with an
        empty date_end. Filtering delivery on date_end dropped exactly those
        tasks: not counted as delivered, and not counted as open either, because
        their stage IS folded. Silently invisible in both directions.

        ``date_last_stage_update`` is written by the same core code path on every
        stage change, so for those tasks it holds the moment they were completed.
        It is the fallback, not the primary: a reopened-then-reclosed task can
        have a later stage change than its date_end, and date_end is the more
        precise answer whenever it exists.

        Stored so it can be searched and date-ranged, and so that upgrading this
        module backfills every historical task in one recompute.
        """
        # Resolved once for the whole recordset: this compute runs over every
        # task in the database on upgrade.
        final_ids = set(self._ft_final_stage_ids())
        for task in self:
            task.ft_completion_date = (
                (task.date_end or task.date_last_stage_update)
                if task.stage_id.id in final_ids else False
            )

    @api.depends('ft_completion_date', 'date_deadline')
    def _compute_ft_timeline_status(self):
        """Classify completed tasks using the PMS's calendar-day deadline rule."""
        for task in self:
            if not task.ft_completion_date or not task.date_deadline:
                task.ft_timeline_status = False
            elif (task._ft_local_date(task.ft_completion_date)
                  <= task._ft_local_date(task.date_deadline)):
                task.ft_timeline_status = 'on_time'
            else:
                task.ft_timeline_status = 'overdue'

    # ------------------------------------------------------------------
    # On-Time Delivery
    #
    # THE single definition of "delivered" and "on time" for the whole PMS.
    # The project fields (project.project) and the dashboard both call these,
    # so an all-time figure on a project and a date-filtered figure on the
    # dashboard can never disagree about what they are counting.
    # ------------------------------------------------------------------
    @api.model
    def _ft_delivery_domain(self, extra=None, date_from=None, date_to=None):
        """Domain for DELIVERED tasks.

        Delivered = sits in a folded stage (Completed) and carries a completion
        date. A task reopened and closed again counts by its latest completion.

        Completion is read from ``ft_completion_date``, NOT raw ``date_end``:
        Odoo leaves date_end empty on any task that entered a stage before that
        stage was marked Folded, and filtering on it made those tasks vanish from
        the delivered count while their folded stage also kept them out of the
        open count. See ``_compute_ft_completion_date``.

        Keyed off the STAGE, not `state`. Stages do not set state in Odoo 18
        (see the note in views/project_task_views.xml), so counting state
        '1_done' would miss almost everything this DB actually completes.

        Cancelled work is excluded: "Cancelled" is a folded stage in some stage
        sets, and a cancelled task is not a delivery. `state` is only ever set to
        '1_canceled' deliberately, so it is safe as an exclusion even though it
        is unreliable as an inclusion.

        The date range filters on the completion date — i.e. what was DELIVERED
        in the period, not what was created in it.
        """
        dom = [
            ('stage_id', 'in', self._ft_final_stage_ids()),
            ('state', '!=', '1_canceled'),
            ('ft_completion_date', '!=', False),
        ]
        if date_from:
            dom.append(('ft_completion_date', '>=', str(date_from)))
        if date_to:
            # ft_completion_date is a Datetime; span the whole closing day.
            dom.append(('ft_completion_date', '<=', str(date_to) + ' 23:59:59'))
        return dom + (extra or [])

    @api.model
    def _ft_local_date(self, value):
        """A stored UTC value as a calendar date in the reader's timezone.

        Both the completion date and ``date_deadline`` are Datetimes held in UTC, so
        taking ``.date()`` straight off them would bucket work by the UTC day.
        For anything finished late in the local evening that is the WRONG day
        (20:00 UTC is already tomorrow in IST), which would mark on-time work
        late. Converting first puts both sides on the user's calendar.
        """
        if not value:
            return None
        if isinstance(value, datetime):
            return fields.Datetime.context_timestamp(self, value).date()
        return value

    @api.model
    def _ft_on_time_aggregate(self, tasks):
        """Aggregate a recordset of DELIVERED tasks into on-time figures.

        Tasks with no deadline cannot be judged, so they are excluded from the
        denominator and reported separately as ``no_deadline`` — counting them
        as on-time would hand a perfect score to any project that simply never
        sets deadlines.

        On time is judged by CALENDAR DAY, not to the minute. ``date_deadline``
        is a Datetime, so a deadline entered as a day is stored carrying a
        time-of-day; comparing the raw timestamps made a task finished at 13:12
        on its own due date "late" against a 13:00 stamp nobody chose. A
        deadline of the 23rd means end of the 23rd, so any completion on that
        date counts as on time.

        ``rate`` is None (not 0.0) when nothing measurable was delivered, so the
        UI shows "N/A" instead of a 0% that reads as a failure.
        """
        split = self._ft_on_time_split(tasks)
        on_time = len(split['on_time'])
        late = len(split['late'])
        completed = len(tasks)
        measurable = on_time + late
        return {
            'completed': completed,
            'measurable': measurable,
            'no_deadline': completed - measurable,
            'on_time': on_time,
            'late': late,
            'rate': round(on_time / measurable * 100, 2) if measurable else None,
        }

    @api.model
    def _ft_on_time_split(self, tasks):
        """DELIVERED tasks split into on-time and late ids.

        The judgement itself, factored out of ``_ft_on_time_aggregate`` so a
        dashboard card can open exactly the tasks behind its number. Counting
        and listing therefore run the same comparison — a drill-down cannot
        show a different set from the figure that was clicked.

        Tasks with no deadline appear in neither list: they cannot be judged.
        """
        on_time, late = [], []
        for task in tasks:
            if not task.date_deadline:
                continue
            if self._ft_local_date(task.ft_completion_date) <= self._ft_local_date(task.date_deadline):
                on_time.append(task.id)
            else:
                late.append(task.id)
        return {'on_time': on_time, 'late': late}

    @api.model
    def _ft_efficiency_aggregate(self, tasks):
        """Delivery Efficiency for a recordset of DELIVERED tasks.

        (Estimated / Actual) x 100. Target 90-110%: under 90 means the work took
        materially longer than estimated, over 110 means the estimate was padded.

        Only tasks carrying BOTH an estimate and logged time are counted. A task
        estimated at 8h with no timesheet would otherwise divide by zero, and a
        task with time logged but no estimate would drag the ratio toward zero
        while saying nothing about estimation quality. ``unestimated`` reports
        how much work was skipped, so a flattering ratio drawn from three tasks
        out of two hundred is visible rather than trusted.

        Estimated is the custom ``estimated`` field, NOT core ``allocated_hours``.
        ft_task_hours_tracker hides the core Allocated Time block from the task
        form, so ``allocated_hours`` is unreachable in this workflow and reading
        it made the whole metric permanently unmeasurable. ``estimated`` is the
        field the task form actually exposes. Actual stays ``effective_hours``
        (the stored sum of timesheet lines).
        """
        measurable = tasks.filtered(
            lambda t: t.estimated > 0 and t.effective_hours > 0
        )
        estimated = sum(measurable.mapped('estimated'))
        actual = sum(measurable.mapped('effective_hours'))
        return {
            'estimated_hours': round(estimated, 2),
            'actual_hours': round(actual, 2),
            'measurable': len(measurable),
            'unestimated': len(tasks) - len(measurable),
            # None, not 0.0, when nothing is measurable: 0% efficiency reads as
            # catastrophic, while the truth is that nobody estimated anything.
            'rate': round(estimated / actual * 100, 2) if actual else None,
        }

    @api.model
    def _ft_rework_aggregate(self, tasks):
        """Rework figures for a recordset of DELIVERED tasks.

        Two complementary measures, because "how often" and "how expensive" are
        different questions and a team can score well on one while failing the
        other:

          rate       (Tasks reopened / Total delivered) x 100. Target 10% or
                     below. Counts TASKS reopened at least once, not reopen
                     events, so one task bounced five times cannot push it past
                     100%.
          hours_rate (Rework hours / Total hours) x 100 — the share of effort
                     that went into redoing delivered work. A single task
                     reopened once but costing eighty hours barely moves the
                     count rate while dominating this one.

        Rework hours come from the per-line ft_is_rework flag, stamped when the
        time was entered, so they measure the effort that followed a reopen
        rather than everything ever logged on a task that was reopened later.
        """
        completed = len(tasks)
        reworked = len(tasks.filtered(lambda t: t.ft_reopen_count > 0))
        rework_hours = sum(tasks.mapped('ft_rework_hours'))
        total_hours = sum(tasks.mapped('effective_hours'))
        return {
            'completed': completed,
            'reworked': reworked,
            'rate': round(reworked / completed * 100, 2) if completed else None,
            'rework_hours': round(rework_hours, 2),
            # None rather than 0 when nothing was logged: 0% would read as "no
            # rework" when the truth is that there is nothing to measure.
            'hours_rate': (round(rework_hours / total_hours * 100, 2)
                           if total_hours else None),
        }

    @api.model
    def _ft_open_domain(self, extra=None):
        """Domain for OPEN tasks — the complement of ``_ft_delivery_domain``.

        Open = not in a folded stage, i.e. still somewhere in Planned / Working /
        Testing. Keyed off the stage for the same reason delivery is: stages do
        not set `state`, so "not in a closed state" would call almost everything
        open, including finished work.
        """
        # Written as the explicit complement of _ft_final_stage_ids rather than
        # `stage_id.fold = False`, so open and delivered stay exact opposites of
        # one another and no task can fall into both or neither.
        #
        # The stageless leaf is deliberate: a task with no stage at all used to be
        # counted as neither open nor delivered, because traversing an empty
        # many2one matches nothing — 173 active tasks were invisible to both
        # figures on the production restore. It is certainly not delivered, so it
        # is open.
        return [
            '|',
            ('stage_id', '=', False),
            ('stage_id', 'not in', self._ft_final_stage_ids()),
        ] + (extra or [])

    @api.model
    def _ft_overdue_open_domain(self, extra=None):
        """Domain for open tasks already past their deadline.

        The companion to the on-time rate, and the reason to trust it. The rate
        only looks at work that finished, so a task six months late and still
        open never appears in it — a team could score 100% by never closing its
        late work. This is what stops that hiding. It is a snapshot of now, so
        it is deliberately NOT filtered by the report's date range.
        """
        return self._ft_open_domain([
            ('date_deadline', '!=', False),
            ('date_deadline', '<', fields.Datetime.now()),
        ] + (extra or []))

    @api.model
    def _ft_overdue_open_count(self, extra=None):
        """Count of open, past-deadline tasks. See ``_ft_overdue_open_domain``."""
        return self.search_count(self._ft_overdue_open_domain(extra))

    @api.model
    def _ft_delivery_kpis(self, tasks):
        """All three delivery KPIs for one recordset of DELIVERED tasks.

        One place to add a fourth. Efficiency and rework keys are prefixed so
        they cannot collide with the on-time keys they are merged into.
        """
        stats = self._ft_on_time_aggregate(tasks)
        efficiency = self._ft_efficiency_aggregate(tasks)
        rework = self._ft_rework_aggregate(tasks)
        stats.update({
            'efficiency_rate': efficiency['rate'],
            'estimated_hours': efficiency['estimated_hours'],
            'actual_hours': efficiency['actual_hours'],
            'unestimated': efficiency['unestimated'],
            'rework_rate': rework['rate'],
            'reworked': rework['reworked'],
            'rework_hours': rework['rework_hours'],
            'rework_hours_rate': rework['hours_rate'],
        })
        return stats

    @api.model
    def _ft_on_time_stats(self, extra=None, date_from=None, date_to=None):
        """All delivery KPIs for any scope. See ``_ft_delivery_domain``."""
        tasks = self.search(self._ft_delivery_domain(extra, date_from, date_to))
        stats = self._ft_delivery_kpis(tasks)
        stats['overdue_open'] = self._ft_overdue_open_count(extra)
        return stats

    @api.model
    def _ft_on_time_stats_by_project(self, project_ids, date_from=None, date_to=None):
        """``{project_id: stats}`` — one search for the whole set, not one each."""
        tasks = self.search(self._ft_delivery_domain(
            [('project_id', 'in', list(project_ids))], date_from, date_to))
        # Group ids and browse once per project: repeatedly unioning recordsets
        # (recs |= task) rebuilds the set on every step.
        ids_by_project = {}
        for task in tasks:
            ids_by_project.setdefault(task.project_id.id, []).append(task.id)
        return {
            pid: self._ft_delivery_kpis(self.browse(ids))
            for pid, ids in ids_by_project.items()
        }

    @api.model
    def _ft_overdue_open_count_by_project(self, project_ids):
        """``{project_id: count}`` of open, past-deadline tasks. One query."""
        groups = self.read_group(
            self._ft_overdue_open_domain([('project_id', 'in', list(project_ids))]),
            ['id'], ['project_id'], lazy=False,
        )
        return {
            g['project_id'][0]: g['__count']
            for g in groups if g.get('project_id')
        }
