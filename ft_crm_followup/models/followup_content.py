import logging
import re

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import html2plaintext, is_html_empty

_logger = logging.getLogger(__name__)

MANAGER_GROUPS = ('sales_team.group_sale_manager', 'base.group_system')

LOG_MODEL = 'ft.crm.followup.log'


class FtCrmFollowupContent(models.Model):
    """One piece of content prepared by Marketing (text, files, link).

    A customer account receives a content at most once. The accounts are
    found automatically: the content is matched on Technology, Industry,
    Channel and Account Status ("Any" matches everything). A content with
    a Specific Date is only sent on that date, whatever the Technology
    and Industry."""
    _name = 'ft.crm.followup.content'
    _description = 'CRM Follow-up Content'
    _order = 'sequence, id'

    name = fields.Char(string='Content Name', required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    # Storing a content is separate from sending it. There is deliberately
    # no "Sent" state: one content has many recipients, see the deliveries.
    lifecycle = fields.Selection([
        ('library', 'Draft / Library'),
        ('ready', 'Ready to Send'),
        ('archived', 'Archived'),
    ], string='Status', default='library', required=True, copy=False, tracking=False,
        help="Draft / Library: stored only, never sent. Ready to Send: "
             "eligible for the scheduled follow-up. Archived: excluded from "
             "new sending.")
    automatic_sending = fields.Boolean(
        string='Enable Automatic Sending',
        compute='_compute_automatic_sending', inverse='_inverse_automatic_sending',
        help="Off: store in the library only. On: eligible for automatic follow-up. "
             "Switching off does not cancel e-mails already queued.")

    @api.depends('lifecycle', 'active')
    def _compute_automatic_sending(self):
        for content in self:
            content.automatic_sending = content.active and content.lifecycle == 'ready'

    def _inverse_automatic_sending(self):
        for content in self:
            if content.automatic_sending:
                content.write({'lifecycle': 'ready', 'active': True})
            elif content.lifecycle == 'ready':
                content.write({'lifecycle': 'library'})

    category = fields.Selection([
        ('salesforce', 'Salesforce'),
        ('odoo', 'Odoo'),
        ('custom', 'Custom'),
        ('any', 'Any'),
    ], string='Technology', default='any',
        help="Matched with the Technology of the account's opportunity. "
             "Custom: any other technology. Any (or empty): every account.")
    industry_id = fields.Many2one(
        'res.partner.industry', string='Industry', ondelete='restrict',
        help="Only accounts of this industry. Empty: any industry.")
    specific_date = fields.Date(
        string='Date', copy=False,
        help="The content is sent only on this date (a festival, an event), "
             "instead of the regular content of that day and whatever the "
             "Technology and Industry. Empty: regular content.")
    channel = fields.Selection([
        ('whatsapp', 'WhatsApp'),
        ('email', 'Email'),
        ('any', 'Any'),
    ], default='any', required=True,
        help="Any: sent through both e-mail and WhatsApp.")
    account_status = fields.Selection([
        ('customer', 'Customer'),
        ('opportunity', 'Opportunity'),
        ('any', 'Any'),
    ], default='any', required=True,
        help="Customer: accounts followed up by their account status. "
             "Opportunity: accounts followed up by an opportunity stage.")
    # Kept for the history only: the audience is not chosen by hand any more.
    all_customers = fields.Boolean(
        string='All Eligible Customers',
        help="Ticked: every customer on the follow-up schedule receives this "
             "content. Unticked: only the Applicable Customers.")
    available_from = fields.Date(
        default=fields.Date.context_today,
        help="Earliest date the content can be sent. It stays available "
             "after that date until it is archived.")
    partner_ids = fields.Many2many(
        'res.partner', 'ft_crm_followup_content_partner_rel',
        'content_id', 'partner_id', string='Applicable Customers',
        domain=[('is_company', '=', True)],
        help="Customer accounts that receive this content.")
    email_subject = fields.Char(
        string='Subject', help="E-mail subject. Required before enabling automatic sending.")
    body_html = fields.Html(
        string='Body (Optional)', sanitize_style=True,
        help="Optional custom message. When blank, email uses an automatic introduction. "
             "For WhatsApp this remains the caption / message text. The "
             "greeting and the salesperson's signature are added to the "
             "e-mail automatically.")
    url = fields.Char(string='Link')
    attachment_ids = fields.Many2many(
        'ir.attachment', 'ft_crm_followup_content_attachment_rel',
        'content_id', 'attachment_id', string='Attachments',
        help="Images, videos, PDFs, presentations... attached to the e-mail "
             "and sent as WhatsApp media with the Body as caption.")
    whatsapp_template_ids = fields.Many2many(
        'mail.whatsapp.template', 'ft_crm_followup_content_wa_template_rel',
        'content_id', 'template_id', string='WhatsApp Templates',
        domain=[('state', '=', 'approved'), ('model', '=', LOG_MODEL)],
        help="Approved WhatsApp template of this content: one per "
             "salesperson gateway (a template belongs to one WhatsApp "
             "number). Templates must apply to 'CRM Follow-up Log'; their "
             "variables are field paths of the log, e.g. partner_id.name, "
             "content_id.name, content_url, user_id.name.")
    log_count = fields.Integer(compute='_compute_log_count', string='Deliveries')

    def _compute_log_count(self):
        groups = dict(self.env[LOG_MODEL].sudo()._read_group(
            [('content_id', 'in', self.ids)], ['content_id'], ['__count']))
        for content in self:
            content.log_count = groups.get(content, 0)

    def _is_manager(self):
        return self.env.su or any(self.env.user.has_group(g) for g in MANAGER_GROUPS)

    def _ready_problems(self):
        """What is still missing before the content may be sent."""
        self.ensure_one()
        problems = []
        if not (self.email_subject or '').strip():
            problems.append(_("a subject"))
        if is_html_empty(self.body_html) and not self.attachment_ids:
            problems.append(_("a body or an attachment"))
        return problems

    @api.constrains('lifecycle', 'body_html', 'attachment_ids', 'email_subject')
    def _check_ready(self):
        for content in self.filtered(lambda c: c.lifecycle == 'ready'):
            problems = content._ready_problems()
            if problems:
                raise ValidationError(_(
                    "\"%(name)s\" cannot enable automatic sending. Missing: %(what)s.",
                    name=content.name, what='; '.join(problems)))

    def write(self, vals):
        if vals.get('lifecycle') == 'ready' and not self._is_manager():
            raise UserError(_("Only a CRM manager can enable automatic sending."))
        if 'active' in vals and 'lifecycle' not in vals:
            # the standard Archive / Unarchive follows the status
            if not vals['active']:
                vals = dict(vals, lifecycle='archived')
            elif any(c.lifecycle == 'archived' for c in self):
                vals = dict(vals, lifecycle='library')
        res = super().write(vals)
        if {'body_html', 'lifecycle', 'channel', 'active'} & set(vals):
            self._ft_create_wa_templates()
        return res

    @api.model_create_multi
    def create(self, vals_list):
        if not self._is_manager():  # new content always starts in the library
            vals_list = [dict(vals, lifecycle='library') for vals in vals_list]
        contents = super().create(vals_list)
        contents._ft_create_wa_templates()
        return contents

    # ------------------------------------------------------------------
    # WhatsApp template made from the Body (Meta only delivers templates
    # to customers who have not written in the last 24 hours)
    # ------------------------------------------------------------------
    def _ft_wa_body(self):
        """Template text: greeting {{1}} = customer, signature {{2}} =
        salesperson. Meta: plain text, at most 1024 characters, no variable
        at the very start or end."""
        text = html2plaintext(self.body_html or '').strip()
        text = re.sub(r'\n{3,}', '\n\n', text)[:900].strip()
        return text and "Hello {{1}},\n\n%s\n\n- {{2}}, Fingertip" % text

    def _ft_create_wa_templates(self):
        """One template per salesperson WhatsApp gateway for each Ready
        content, sent to Meta for approval; a new version when the Body
        changes. The approved one is used by the follow-up."""
        gateways = self.env['res.users'].sudo().search(
            [('ft_followup_gateway_id', '!=', False)]).ft_followup_gateway_id.filtered(
            lambda g: g.whatsapp_account_id and g.token)
        Template = self.env['mail.whatsapp.template'].sudo()
        for content in self.sudo().filtered(
                lambda c: c.active and c.lifecycle == 'ready' and c.channel != 'email'):
            body = content._ft_wa_body()
            if not body:
                continue
            for gateway in gateways:
                own = content.whatsapp_template_ids.filtered(
                    lambda t: t.gateway_id == gateway)
                if own.filtered(lambda t: t.body == body
                                and t.state not in ('rejected', 'deleted', 'disabled')):
                    continue
                version = Template.with_context(active_test=False).search_count([
                    ('gateway_id', '=', gateway.id),
                    # Meta keeps a used name: never reuse one (sync renames
                    # the template, so count on the technical name)
                    ('template_name', '=ilike', 'followup_content_%s_v%%' % content.id)]) + 1
                template = Template.create({
                    'name': 'followup content %s v%s' % (content.id, version),
                    'category': 'marketing', 'language': 'en_US',
                    'gateway_id': gateway.id,
                    'model_id': self.env['ir.model']._get_id(LOG_MODEL),
                    'body': body,
                    'variable_ids': [
                        Command.create({'name': '{{1}}', 'line_type': 'body',
                                        'field_name': 'partner_id.name',
                                        'sample_value': 'Customer'}),
                        Command.create({'name': '{{2}}', 'line_type': 'body',
                                        'field_name': 'user_id.name',
                                        'sample_value': 'Salesperson'})],
                })
                content.whatsapp_template_ids = [Command.link(template.id)]
                try:
                    template.button_export_template()
                except Exception as err:  # noqa: BLE001 - stays Draft, export by hand
                    _logger.warning("Follow-up template %s export failed: %s",
                                    template.template_name, err)

    @api.model
    def _ft_sync_wa_templates(self):
        """Fetch Meta's decision for the templates still pending."""
        for template in self.search([]).whatsapp_template_ids.filtered(
                lambda t: t.state in ('pending', 'in_appeal') and t.template_uid):
            try:
                template.sudo().button_sync_template()
            except Exception as err:  # noqa: BLE001
                _logger.warning("Follow-up template sync failed: %s", err)

    def action_ready(self):
        self.write({'lifecycle': 'ready', 'active': True})

    def action_library(self):
        self.write({'lifecycle': 'library', 'active': True})

    def action_archive_content(self):
        self.write({'lifecycle': 'archived', 'active': False})

    def action_open_logs(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _("Deliveries"),
            'res_model': LOG_MODEL, 'view_mode': 'list,form',
            'domain': [('content_id', '=', self.id)],
        }

    def action_followup_run_now(self):
        """List button: run the automated follow-up immediately."""
        return self.env['ft.crm.followup.engine'].action_run_now()
