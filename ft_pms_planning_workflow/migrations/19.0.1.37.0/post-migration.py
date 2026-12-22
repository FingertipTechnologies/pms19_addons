from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['ft.project.lock.request'].search([('state', '=', 'pending')]).write({'state': 'cancelled'})
    env['mail.mail'].search([
        ('state', 'in', ['outgoing', 'exception']), ('email_to', '=', 'info@fingertipplus.com'),
        '|', ('subject', '=like', 'Approval needed: Lock project %'),
        ('subject', '=like', 'Approval needed: Unlock project %'),
    ]).write({'state': 'cancel', 'failure_reason': 'Email approval replaced by Finance actions.'})
