from odoo import SUPERUSER_ID, Command, api


def migrate(cr, version):
    """Reopen status on EVERY project that has tasks or a Working status.

    19.0.4.17.0 only looked at projects linked to the shared Working stage
    record; projects running on their own stage rows named Working were
    missed, so their existing tasks did not show Reopen. The status bar of a
    task lists the stages of its project, hence the link per project."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    reopen = env.ref('ft_sprint_management.task_stage_reopen', raise_if_not_found=False)
    if not reopen:
        return
    Stage = env['project.task.type']
    working = Stage.search([('name', '=ilike', 'working'), ('user_id', '=', False)])
    projects = working.project_ids | env['project.project'].with_context(
        active_test=False).search([('type_ids', 'in', working.ids)])
    # a project that already has its own stage named Reopen keeps it
    own = Stage.search([('name', '=ilike', 'reopen'), ('id', '!=', reopen.id)]).project_ids
    missing = projects - reopen.project_ids - own
    if missing:
        reopen.write({'project_ids': [Command.link(pid) for pid in missing.ids]})
