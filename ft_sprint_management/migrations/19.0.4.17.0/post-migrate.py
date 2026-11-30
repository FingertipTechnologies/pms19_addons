from odoo import SUPERUSER_ID, Command, api


def migrate(cr, version):
    """Give the new Reopen task stage to every project that runs on the PMS
    task stages (the ones that already have Working)."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    working = env.ref('ft_sprint_management.task_stage_working', raise_if_not_found=False)
    reopen = env.ref('ft_sprint_management.task_stage_reopen', raise_if_not_found=False)
    if not working or not reopen:
        return
    projects = env['project.project'].with_context(active_test=False).search(
        [('type_ids', 'in', working.ids)])
    missing = projects - reopen.project_ids
    if missing:
        reopen.write({'project_ids': [Command.link(pid) for pid in missing.ids]})
