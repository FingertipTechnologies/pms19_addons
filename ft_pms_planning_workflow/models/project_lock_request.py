"""Finance lock actions, notification emails and inactive historical requests."""
import secrets

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import format_datetime

from .project_project_workflow import PWF_STAGE_EMAIL_FROM

LOCK_APPROVAL_EMAIL = 'info@fingertipplus.com'


class ProjectLockRequest(models.Model):
    _name = 'ft.project.lock.request'
    _description = 'Project Lock / Unlock Request'
    _order = 'id desc'
    _rec_name = 'project_id'

    project_id = fields.Many2one('project.project', required=True, readonly=True, index=True, ondelete='cascade')
    lock = fields.Boolean(readonly=True, help='Ticked: lock the project. Not ticked: unlock it.')
    user_id = fields.Many2one('res.users', string='Requested By', required=True, readonly=True)
    state = fields.Selection([('pending', 'Waiting for Approval'), ('approved', 'Approved'), ('cancelled', 'Cancelled')],
                             default='pending', required=True, readonly=True)
    approved_on = fields.Datetime(readonly=True)
    token = fields.Char(required=True, readonly=True, copy=False, groups=fields.NO_ACCESS,
                        default=lambda self: secrets.token_urlsafe(32))

    def _is_open(self):
        # Historical requests remain readable, but old links cannot act.
        return False

    def _approve(self):
        return False

    def _send_mail(self):
        raise UserError(_('Email approval has been replaced by Finance lock actions.'))


class ProjectProject(models.Model):
    _inherit = 'project.project'

    pwf_lock_request_ids = fields.One2many('ft.project.lock.request', 'project_id', groups='base.group_system')
    pwf_lock_pending = fields.Char(compute='_compute_pwf_lock_pending', compute_sudo=True)

    @api.depends('pwf_lock_request_ids.state')
    def _compute_pwf_lock_pending(self):
        for project in self:
            project.pwf_lock_pending = False

    def _pwf_notify_lock_change(self):
        """Queue exactly one notification for each actual lock transition."""
        actor = self.env.user.name
        mails = []
        for project in self.sudo():
            state = _('Locked') if project.pwf_locked else _('Unlocked')
            body = Markup('<p>Project <b>%s</b> is now <b>%s</b>.</p>'
                          '<p>Changed by: %s<br/>Changed on: %s</p>'
                          '<p>This is a notification; no approval is required.</p>') % (
                project.name, state, actor,
                format_datetime(self.env, fields.Datetime.now(), tz='Asia/Kolkata'))
            mails.append({
                'subject': _('Project %(state)s: %(project)s', state=state, project=project.name),
                'body_html': body, 'author_id': False,
                'email_from': PWF_STAGE_EMAIL_FROM, 'reply_to': PWF_STAGE_EMAIL_FROM,
                'email_to': LOCK_APPROVAL_EMAIL, 'email_cc': False,
                'recipient_ids': [], 'auto_delete': False,
            })
        if mails:
            self.env['mail.mail'].sudo().create(mails)
            self.env.ref('mail.ir_cron_mail_scheduler_action').sudo()._trigger()

    def _pwf_check_manage_lock(self):
        self.ensure_one()
        if not self._pwf_can_manage_project_lock():
            raise AccessError(_('Only a Project Lock / Unlock (Finance) group member can directly lock or unlock projects. Administrators must use the approved date-extension flow.'))
        self.check_access('read')

    def _pwf_request_lock(self, locked):
        self._pwf_check_manage_lock()
        project = self.sudo()
        if project.pwf_locked == locked:
            raise UserError(_('The project is already locked.') if locked else _('The project is already unlocked.'))
        project.write({'pwf_locked': locked})
        return _('Project locked. Notification queued to %s.', LOCK_APPROVAL_EMAIL) if locked else _(
            'Project unlocked. Notification queued to %s.', LOCK_APPROVAL_EMAIL)

    def action_pwf_cancel_lock_request(self):
        """Withdraw the waiting request; its link stops working."""
        self._pwf_check_manage_lock()
        self.sudo().pwf_lock_request_ids.filtered(lambda r: r.state == 'pending').state = 'cancelled'
        return True
