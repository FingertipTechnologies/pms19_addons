from odoo import _, api, fields, models
from odoo.exceptions import UserError

CHANNEL_STATES = [
    ('queued', 'Queued'),
    ('sent', 'Sent'),
    ('failed', 'Failed'),
    ('skipped', 'Skipped'),
]
MAX_ATTEMPTS = 3   # automatic sends of one delivery (first try + retries)


class FtCrmFollowupLog(models.Model):
    """One delivery: one content for one customer account, with the result
    of each channel. Also the record the WhatsApp templates apply to. A
    line without content is a run that was skipped, with its reason."""
    _name = 'ft.crm.followup.log'
    _description = 'CRM Follow-up Log'
    _inherit = ['mail.thread']
    _order = 'date desc, id desc'

    date = fields.Date(required=True, index=True, readonly=True)
    account_id = fields.Many2one(
        'res.partner', string='Account', required=True, index=True,
        ondelete='cascade', readonly=True)
    partner_id = fields.Many2one(
        'res.partner', string='Recipient', required=True, ondelete='cascade',
        readonly=True)
    lead_id = fields.Many2one(
        'crm.lead', string='Opportunity', ondelete='set null', readonly=True)
    user_id = fields.Many2one(
        'res.users', string='Salesperson', ondelete='set null', readonly=True)
    content_id = fields.Many2one(
        'ft.crm.followup.content', string='Content',
        ondelete='restrict', index=True, readonly=True)
    content_url = fields.Char(related='content_id.url', string='Content Link')
    subject = fields.Char(compute='_compute_subject')
    content_body = fields.Html(compute='_compute_content_body', string='Message')
    frequency = fields.Selection(
        [('daily', 'Daily'), ('weekly', 'Weekly')], readonly=True)
    state = fields.Selection(
        CHANNEL_STATES, string='Result', compute='_compute_state', store=True)
    skip_reason = fields.Char(string='Reason', readonly=True)
    email_state = fields.Selection(CHANNEL_STATES, string='E-mail', readonly=True)
    email_error = fields.Char(string='E-mail Note', readonly=True)
    mail_id = fields.Many2one('mail.mail', ondelete='set null', readonly=True)
    whatsapp_state = fields.Selection(CHANNEL_STATES, string='WhatsApp', readonly=True)
    whatsapp_error = fields.Char(string='WhatsApp Note', readonly=True)
    whatsapp_message_id = fields.Char(string='WhatsApp Message ID', readonly=True)
    whatsapp_number = fields.Char(readonly=True)
    attempts = fields.Integer(readonly=True)
    last_attempt_date = fields.Date(readonly=True)
    email_activity_done = fields.Boolean(readonly=True)
    whatsapp_activity_done = fields.Boolean(readonly=True)

    # One delivery per customer account and content: also stops two runs
    # at the same moment from sending the same content twice.
    _account_content_uniq = models.Constraint(
        'unique(account_id, content_id)',
        'This content already has a delivery for this customer account.')

    @api.depends('mail_id.body_html', 'content_id.body_html')
    def _compute_content_body(self):
        for log in self:
            log.content_body = log.mail_id.body_html or log.content_id.body_html

    @api.depends('content_id', 'email_state', 'whatsapp_state')
    def _compute_state(self):
        for log in self:
            states = {log.email_state, log.whatsapp_state}
            log.state = (
                'skipped' if not log.content_id
                else 'sent' if 'sent' in states
                else 'queued' if 'queued' in states
                else 'failed' if 'failed' in states
                else 'skipped')

    @api.depends('content_id.email_subject', 'content_id.name')
    def _compute_subject(self):
        for log in self:
            log.subject = log.content_id.email_subject or log.content_id.name

    @api.depends('account_id', 'content_id', 'date')
    def _compute_display_name(self):
        for log in self:
            log.display_name = "%s - %s - %s" % (
                fields.Date.to_string(log.date) if log.date else '',
                log.account_id.name or '', log.content_id.name or _("Skipped"))

    def action_retry(self):
        """Send again the channels that failed (never one already sent)."""
        engine = self.env['ft.crm.followup.engine'].sudo()
        for log in self:
            if not log.content_id or 'failed' not in (log.email_state, log.whatsapp_state):
                raise UserError(_("Only a failed delivery can be retried."))
            if log.account_id.ft_followup_dnd:
                raise UserError(_("The account is on DND: nothing is sent."))
            content = log.content_id.sudo()
            if content.lifecycle != 'ready' or not content.active:
                raise UserError(_("Automatic sending is disabled for this content."))
            engine._send_channels(log.sudo(), fields.Date.context_today(self))
        return True

    def action_followup_run_now(self):
        """List button: run the automated follow-up immediately."""
        return self.env['ft.crm.followup.engine'].action_run_now()
