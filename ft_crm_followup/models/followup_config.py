import re

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

ENABLED_PARAM = 'ft_crm_followup.enabled'
WEEKENDS_PARAM = 'ft_crm_followup.send_on_weekends'
WHATSAPP_PARAM = 'ft_crm_followup.whatsapp_enabled'
SENDER_PARAM = 'ft_crm_followup.sender_email'


class ResUsers(models.Model):
    _inherit = 'res.users'

    ft_followup_mobile = fields.Char(
        string='Company Mobile',
        help="The salesperson's company mobile number, shown in the follow-up "
             "e-mails. Customers reply to this number.")
    ft_followup_email = fields.Char(
        string='Company E-mail',
        help="Sender and reply-to address of the follow-up e-mails of this "
             "salesperson. No e-mail is sent while it is empty.")
    ft_followup_gateway_id = fields.Many2one(
        'mail.gateway', string='WhatsApp Number (Gateway)',
        domain=[('gateway_type', '=', 'whatsapp')],
        help="WhatsApp gateway of the salesperson's company mobile number. "
             "Follow-up WhatsApp messages of this salesperson's accounts are "
             "sent from it. No WhatsApp is sent while it is empty.")

    @api.constrains('ft_followup_mobile', 'ft_followup_email')
    def _check_followup_contact_details(self):
        for user in self:
            mobile = (user.ft_followup_mobile or '').strip()
            if mobile:
                digits = re.sub(r'[^0-9]', '', mobile)
                if (not re.fullmatch(r'\+?[0-9 ()-]+', mobile)
                        or not 10 <= len(digits) <= 15):
                    raise ValidationError(_(
                        "Company Mobile must contain 10 to 15 digits, with an optional "
                        "country code (+), spaces, parentheses or hyphens."))
            email = (user.ft_followup_email or '').strip()
            if email and not re.fullmatch(
                    r"[A-Za-z0-9!#$%&'*+/=?^_\x60{|}~-]+"
                    r"(?:\.[A-Za-z0-9!#$%&'*+/=?^_\x60{|}~-]+)*@"
                    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
                    r"[A-Za-z]{2,63}", email):
                raise ValidationError(_("Enter a valid Company E-mail, such as name@example.com."))


class ResPartner(models.Model):
    _inherit = 'res.partner'

    ft_followup_account_log_ids = fields.One2many(
        'ft.crm.followup.log', 'account_id', string='Messaging Notebook',
        domain=[('content_id', '!=', False)], readonly=True)
    ft_followup_contact_log_ids = fields.One2many(
        'ft.crm.followup.log', 'partner_id', string='Messaging Notebook',
        domain=[('content_id', '!=', False)], readonly=True)

    ft_followup_dnd = fields.Boolean(
        string='DND (No Automated Follow-up)', tracking=True, copy=False,
        help="Do Not Disturb: when ticked on the account, no automated "
             "WhatsApp, e-mail or call task is created for it.")
    ft_followup_last_date = fields.Date(
        string='Last Automated Follow-up', readonly=True, copy=False)
    ft_followup_last_call_date = fields.Date(
        string='Last Follow-up Call Task', readonly=True, copy=False)


class CrmStage(models.Model):
    _inherit = 'crm.stage'

    ft_followup_frequency = fields.Selection([
        ('none', 'No automated follow-up'),
        ('daily', 'Daily'),
        ('weekly', 'Weekly'),
    ], string='Automated Follow-up', default='none', required=True,
        help="How often the account of an opportunity in this stage receives "
             "the automated WhatsApp + e-mail follow-up.")


class ResPartnerAccountStatus(models.Model):
    _inherit = 'res.partner.account.status'

    ft_followup_frequency = fields.Selection([
        ('none', 'No automated follow-up'),
        ('weekly', 'Weekly'),
        ('weekly_no_opp', 'Weekly, only without an active opportunity'),
    ], string='Automated Follow-up', default='none', required=True,
        help="Weekly automated WhatsApp + e-mail follow-up of the accounts in "
             "this status.")


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    ft_followup_enabled = fields.Boolean(
        string='Automated Customer Follow-up', config_parameter=ENABLED_PARAM,
        help="Master switch. Nothing is sent while it is off.")
    ft_followup_send_on_weekends = fields.Boolean(
        string='Also Send on Saturday and Sunday', config_parameter=WEEKENDS_PARAM)
    ft_followup_whatsapp_enabled = fields.Boolean(
        string='Also Send by WhatsApp', config_parameter=WHATSAPP_PARAM,
        help="Off: the follow-up is sent by e-mail only.")
    ft_followup_sender_email = fields.Char(
        string='Follow-up Sender E-mail', config_parameter=SENDER_PARAM,
        help="Mailbox every follow-up e-mail is sent from (the support "
             "account of the outgoing mail server). The sender NAME is the "
             "salesperson and replies go to the salesperson's company "
             "e-mail. Empty: the user name of the outgoing mail server, "
             "else the company e-mail.")
