from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """CC roles follow the job position only (QA e-mail: QA roles only, ...)
    and the mandatory CC is added by the code: reset the recipient lines."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['ft.pms.daily.report.config'].with_context(
        active_test=False).search([]).action_reset_defaults()
