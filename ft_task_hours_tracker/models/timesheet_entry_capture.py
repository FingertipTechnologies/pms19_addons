from odoo import api, fields, models


class AccountAnalyticLineEntryCapture(models.Model):
    """Task Type and Task Status of the task AT THE TIME OF ENTRY.

    Captured when the time entry is created (and again only if the entry is
    moved to another task), then left alone: later changes of the task's type
    or stage must not re-classify hours already logged. Shown in the
    Timesheets list; the daily insight e-mails classify hours from them.
    """
    _inherit = 'account.analytic.line'

    ft_entry_task_type = fields.Selection(
        selection='_ft_entry_task_type_selection', string='Task Type',
        readonly=True, copy=False, index=True)
    ft_entry_stage_id = fields.Many2one(
        'project.task.type', string='Task Status',
        copy=False, ondelete='set null')
    # The name is kept as text too: a renamed or deleted stage must not
    # change what was recorded.
    ft_entry_stage_name = fields.Char(
        string='Task Status Name', readonly=True, copy=False)

    @api.model
    def _ft_entry_task_type_selection(self):
        return self.env['project.task']._fields['task_type']._description_selection(self.env)

    @api.model
    def _ft_entry_vals(self, task):
        task = task.sudo()
        return {
            'ft_entry_task_type': task.task_type or False,
            'ft_entry_stage_id': task.stage_id.id,
            'ft_entry_stage_name': task.stage_id.name or False,
        }

    @api.model_create_multi
    def create(self, vals_list):
        Task = self.env['project.task']
        for vals in vals_list:
            if vals.get('task_id') and 'ft_entry_task_type' not in vals:
                vals.update(self._ft_entry_vals(Task.browse(vals['task_id'])))
        return super().create(vals_list)

    def write(self, vals):
        if 'ft_entry_stage_id' in vals and 'ft_entry_stage_name' not in vals:
            # Corrected from the Timesheets list (bulk edit): keep the text copy in step.
            stage = self.env['project.task.type'].browse(vals['ft_entry_stage_id'])
            vals = dict(vals, ft_entry_stage_name=stage.sudo().name or False)
        if vals.get('task_id') and 'ft_entry_task_type' not in vals:
            # Moved to another task: the entry now describes that task.
            moved = self.filtered(lambda l: l.task_id.id != vals['task_id'])
            if moved:
                rest = self - moved
                res = super(AccountAnalyticLineEntryCapture, moved).write(dict(
                    vals, **self._ft_entry_vals(
                        self.env['project.task'].browse(vals['task_id']))))
                return (super(AccountAnalyticLineEntryCapture, rest).write(vals) if rest else res)
        return super().write(vals)
