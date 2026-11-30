from odoo import api, fields, models, _
from odoo.exceptions import ValidationError, UserError


ROLE_OWNERS = {
    'qa': 'ft_qa_time_owner_id',
    'pm': 'ft_pm_time_owner_id',
    'tl': 'ft_tl_time_owner_id',
}


class ProjectTask(models.Model):
    _inherit = 'project.task'

    ft_qa_time_owner_id = fields.Many2one('hr.employee', string='QA Time Owner', readonly=True, copy=False)
    ft_pm_time_owner_id = fields.Many2one('hr.employee', string='PM Time Owner', readonly=True, copy=False)
    ft_tl_time_owner_id = fields.Many2one('hr.employee', string='TL Time Owner', readonly=True, copy=False)
    ft_code_review_done = fields.Boolean(string='Code Review Done', copy=False, tracking=True)

    @api.constrains('task_type', 'user_ids')
    def _ft_check_story_developer(self):
        for task in self.filtered(lambda t: t.task_type == 'user_story'):
            if len(task.user_ids) != 1:
                raise ValidationError(_('A User Story requires exactly one assigned developer. Create a separate task for another developer.'))
            logged = self.env['account.analytic.line'].sudo().search([('task_id', '=', task.id)])
            if any(task._ft_job_bucket(line.employee_id.job_id) == 'dev'
                   and line.employee_id.user_id not in task.user_ids for line in logged):
                raise ValidationError(_('Dev time already exists for another developer. Create a separate task instead of changing this task’s developer.'))
            employees = task._ft_story_assignee_employees()
            if not employees:
                raise ValidationError(_(
                    'No active employee is linked to %(user)s for this task’s company. '
                    'Check Employee → Settings → Related User and the employee company.',
                    user=task.user_ids.display_name))
            if not any(task._ft_job_bucket(e.job_id) == 'dev' for e in employees):
                raise ValidationError(_(
                    'The employee linked to %(user)s must have a developer Job Position. '
                    'Current position: %(jobs)s. Check the current Work details, not only the resume.',
                    user=task.user_ids.display_name,
                    jobs=', '.join(employees.mapped('job_id.name')) or _('Not set')))

    def _ft_story_assignee_employees(self):
        self.ensure_one()
        domain = [('user_id', 'in', self.user_ids.ids)]
        # Shared projects can have no company; employees always have one.
        # In that case resolve within the caller's allowed companies.
        if self.company_id:
            domain.append(('company_id', '=', self.company_id.id))
        else:
            domain.append(('company_id', 'in', self.env.companies.ids))
        return self.env['hr.employee'].sudo().with_context(version_id=False).search(domain)

    @api.model_create_multi
    def create(self, vals_list):
        if any(set(ROLE_OWNERS.values()).intersection(vals) for vals in vals_list):
            raise UserError(_('Time owners are set automatically by the first timesheet entry.'))
        if any(vals.get('ft_code_review_done') for vals in vals_list):
            raise UserError(_('Save the task before marking code review done.'))
        records = super().create(vals_list)
        records._ft_check_story_developer()
        return records

    def write(self, vals):
        if set(ROLE_OWNERS.values()).intersection(vals):
            raise UserError(_('Time owners are set automatically by the first timesheet entry.'))
        if 'ft_code_review_done' in vals and not self.env.su:
            employee = self.env.user.employee_id
            if self._ft_job_bucket(employee.job_id) != 'tl':
                raise UserError(_('Only a Technical Lead can mark code review done.'))
            for task in self:
                if task.ft_tl_time_owner_id and task.ft_tl_time_owner_id != employee:
                    raise UserError(_('Only this task’s TL time owner can change its code review mark.'))
        return super().write(vals)

    def _ft_check_story_time_owner(self, employee, user=None):
        """Claim a role transactionally; a failed timesheet rolls the claim back."""
        self.ensure_one()
        task = self.sudo()
        employee = employee.sudo()
        role = task._ft_job_bucket(employee.job_id)
        owner_user = employee.user_id or user
        if role == 'dev':
            if len(task.user_ids) != 1 or owner_user not in task.user_ids:
                raise UserError(_('Only the assigned developer can log Dev time. Create a separate task for another developer.'))
            return
        if role in ('ba', 'trainee'):
            # BA has its own bucket; no first-person restriction requested.
            # Trainees (any "Trainee ..." position) log their time in the
            # trainee bucket and never claim a role on the story.
            return
        field = ROLE_OWNERS.get(role)
        if not field:
            raise UserError(_('User Story time requires a Dev, QA, PM, TL or BA job position.'))
        # Serialize competing first entries and batch imports on this task.
        self.env.cr.execute('SELECT id FROM project_task WHERE id = %s FOR UPDATE', [task.id])
        task.invalidate_recordset(list(ROLE_OWNERS.values()))
        first = task[field]
        if not first:
            # Respect the first existing entry when enabling this on old tasks.
            lines = self.env['account.analytic.line'].sudo().search(
                [('task_id', '=', task.id)], order='create_date, id')
            first = next((line.employee_id for line in lines
                          if task._ft_job_bucket(line.employee_id.job_id) == role), employee)
            super(ProjectTask, task).write({field: first.id})
        if first != employee:
            raise UserError(_('%(role)s time belongs to %(person)s on this task. Only that person can add more %(role)s time; create a separate task for someone else.',
                              role=role.upper(), person=first.name))

    @api.depends('project_id', 'task_type')
    def _compute_task_source(self):
        super()._compute_task_source()
        for task in self:
            if task.task_type not in ('user_story', 'testing') and task.task_source == 'unplanned':
                task.task_source = False

    @api.onchange('task_type')
    def _ft_onchange_unplanned_source(self):
        for task in self:
            if task.task_type not in ('user_story', 'testing') and task.task_source == 'unplanned':
                task.task_source = False

    @api.constrains('task_type', 'task_source')
    def _ft_check_unplanned_source(self):
        for task in self:
            if task.task_source == 'unplanned' and task.task_type not in ('user_story', 'testing'):
                raise ValidationError(_('Unplanned is available only for User Story and Testing tasks.'))
