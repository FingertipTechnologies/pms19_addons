from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """QA e-mail: Ashitha and Shwetha in CC. Sales e-mail: every Sales job
    position in the CC job roles. Nothing already configured is removed."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    configs = env['ft.pms.daily.report.config'].with_context(
        active_test=False).search([])
    configs._add_default_cc_users()
    configs._add_default_jobs()
