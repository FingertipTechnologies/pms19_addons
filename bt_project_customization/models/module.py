from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ModuleModule(models.Model):
    _name = 'cus.module'
    _description = 'Project Module'

    name = fields.Char(string="Status Name", required=True)
    description = fields.Text(string="Description")
    task_ids = fields.One2many('project.task', 'module_id', string='Tasks')
    complete_date = fields.Date(string="Completion Date")
    # The modules a project offers are CONFIGURED here (or from the project's
    # own Modules tab, which is the same relation seen from the other side), and
    # this is what the Module field on a task is filtered against.
    #
    # This used to be computed from task_ids.project_id, which made it useless
    # as a filter: a module only appeared under a project once a task had
    # already been given that pairing, so the field could only ever describe
    # choices that had been made, never constrain the next one. The relation
    # table and its columns are pinned so that switching the field from computed
    # to editable REUSES the rows the compute had already written — every
    # project therefore starts out configured with exactly the modules its tasks
    # were using, and nothing has to be re-entered by hand.
    project_ids = fields.Many2many(
        'project.project',
        relation='cus_module_project_project_rel',
        column1='cus_module_id',
        column2='project_project_id',
        string='Projects',
        help='Projects that offer this module. A task can only be given a '
             'module that its project lists here.',
    )

    @api.model
    def _find_existing_by_name(self, name, exclude_ids=None):
        clean_name = (name or '').strip()
        if not clean_name:
            return self.browse()
        domain = [('name', '=ilike', clean_name)]
        if exclude_ids:
            domain.append(('id', 'not in', list(exclude_ids)))
        return self.sudo().search(domain, limit=1)

    @api.model
    def name_create(self, name):
        clean_name = (name or '').strip()
        existing = self._find_existing_by_name(clean_name)
        if existing:
            return existing.id, existing.display_name
        return super().name_create(clean_name)

    @api.model_create_multi
    def create(self, vals_list):
        seen = set()
        for vals in vals_list:
            if 'name' not in vals:
                continue
            clean_name = (vals.get('name') or '').strip()
            vals['name'] = clean_name
            key = clean_name.lower()
            if not clean_name:
                continue
            if key in seen or self._find_existing_by_name(clean_name):
                raise ValidationError(_(
                    "Module '%s' already exists. Duplicate modules are not allowed.",
                    clean_name,
                ))
            seen.add(key)
        return super().create(vals_list)

    def write(self, vals):
        if 'name' in vals:
            clean_name = (vals.get('name') or '').strip()
            vals = dict(vals, name=clean_name)
            if clean_name:
                if len(self) > 1 or self._find_existing_by_name(clean_name, exclude_ids=self.ids):
                    raise ValidationError(_(
                        "Module '%s' already exists. Duplicate modules are not allowed.",
                        clean_name,
                    ))
        return super().write(vals)
