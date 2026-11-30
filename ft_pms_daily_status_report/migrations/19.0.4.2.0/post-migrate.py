from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Job positions are now recognised by the words of their name too: add
    the newly recognised positions to the CC job roles (nothing is removed)."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['ft.pms.daily.report.config'].with_context(
        active_test=False).search([])._add_default_jobs()
