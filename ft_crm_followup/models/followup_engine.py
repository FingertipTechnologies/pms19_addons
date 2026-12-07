import logging
import re
from lxml import html as html_parser
from datetime import datetime

import pytz
from markupsafe import Markup

from odoo import _, api, fields, models, Command
from odoo.tools import config, formataddr, html2plaintext, is_html_empty

from .followup_config import (
    ENABLED_PARAM, SENDER_PARAM, WEEKENDS_PARAM, WHATSAPP_PARAM)
from .followup_log import MAX_ATTEMPTS
from .followup_content import LOG_MODEL

_logger = logging.getLogger(__name__)

SEND_HOURS = (10, 18)     # local send window: 10:00 to 17:59
WEEKLY_DAYS = 7
CUSTOMER_WEEKDAY = 2      # customer accounts: every Wednesday
CAPTION_CONTEXT = 'ft_followup_caption'
CAPTION_KINDS = ('image', 'video', 'document')   # WhatsApp media with a caption
CAPTION_MAX = 1024
CALL_DAYS = 30            # "monthly" call task
BATCH = 200               # accounts contacted per cron run
FORCE_CONTEXT = 'ft_followup_force'


class MailGatewayWhatsapp(models.AbstractModel):
    """Follow-up only: the Body goes as the caption of the first media
    instead of a separate text message. Nothing changes without the
    follow-up context key."""
    _inherit = 'mail.gateway.whatsapp'

    def _send_payload(self, channel, body=False, media_id=False, media_type=False,
                      media_name=False):
        payload = super()._send_payload(
            channel, body=body, media_id=media_id, media_type=media_type,
            media_name=media_name)
        caption = self.env.context.get(CAPTION_CONTEXT)
        if (caption and caption.get('text') and media_id
                and media_type in CAPTION_KINDS and payload):
            payload[media_type]['caption'] = caption.pop('text')
            caption['used'] = True
        return payload

    def _get_message_body(self, record):
        caption = self.env.context.get(CAPTION_CONTEXT)
        if caption and caption.get('used'):
            return False   # already sent as the caption
        return super()._get_message_body(record)


class FtCrmFollowupEngine(models.AbstractModel):
    """Automated customer follow-up.

    A touch is per ACCOUNT (company): the next content the account has not
    received yet is sent by e-mail and WhatsApp from the salesperson's own
    address and number, at most once a day (daily accounts) or once every
    seven days (weekly accounts). Independently, a call activity is created
    for the account owner once every 30 days.
    """
    _name = 'ft.crm.followup.engine'
    _description = 'CRM Automated Follow-up Engine'

    # ------------------------------------------------------------------
    # Who gets what
    # ------------------------------------------------------------------
    @api.model
    def _account_of(self, lead):
        account = lead.account_id if 'account_id' in lead._fields else False
        return account or lead.partner_id.commercial_partner_id

    @api.model
    def _targets(self):
        """{account: {'frequency', 'lead', 'user', 'kind'}}; daily wins
        over weekly and the most recent opportunity over older ones. kind is
        'opportunity' (stage frequency) or 'customer' (every Wednesday)."""
        Lead = self.env['crm.lead'].sudo()
        targets = {}

        def add(account, frequency, lead, user):
            if account and account not in targets:
                targets[account] = {
                    'frequency': frequency, 'lead': lead, 'user': user,
                    'kind': 'opportunity' if lead else 'customer'}

        open_domain = [('type', '=', 'opportunity'), ('probability', '<', 100)]
        for lead in Lead.search(
                open_domain + [('stage_id.ft_followup_frequency', '=', 'daily')],
                order='id desc'):
            add(self._account_of(lead), 'daily', lead, lead.user_id)
        # Cold / nurture stages, and lost opportunities (archived, 0 %).
        for lead in Lead.with_context(active_test=False).search(
                [('type', '=', 'opportunity'),
                 '|', '&', ('active', '=', True),
                 ('stage_id.ft_followup_frequency', '=', 'weekly'),
                 '&', ('active', '=', False), ('probability', '=', 0)],
                order='id desc'):
            add(self._account_of(lead), 'weekly', lead, lead.user_id)
        with_open = {self._account_of(lead).id for lead in Lead.search(open_domain)}
        for account in self.env['res.partner'].sudo().search([
                ('is_company', '=', True),
                ('account_status_id.ft_followup_frequency', 'in',
                 ('weekly', 'weekly_no_opp'))]):
            if (account.account_status_id.ft_followup_frequency == 'weekly_no_opp'
                    and account.id in with_open):
                continue
            add(account, 'weekly', Lead, account.user_id)
        return targets

    @api.model
    def _technology_key(self, account, target):
        """odoo / salesforce / custom from the Technology of the account's
        opportunity; False when no technology is known (only "Any" matches)."""
        lead = target['lead']
        if not (lead and lead.technology_id):
            lead = self.env['crm.lead'].sudo().with_context(active_test=False).search([
                ('partner_id', 'child_of', account.id),
                ('technology_id', '!=', False)], order='id desc', limit=1)
        name = (lead.technology_id.name or '').lower()
        if not name:
            return False
        return next((key for key in ('odoo', 'salesforce') if key in name), 'custom')

    @api.model
    def _next_content(self, account, target, today, due):
        """(content, reason). Content of today's Specific Date comes first
        and alone (Technology and Industry ignored, schedule ignored); else,
        when the account is due, the next regular content matching its
        Technology, Industry, Channel and Account Status, in Sequence order.
        An account never receives the same content twice."""
        Content = self.env['ft.crm.followup.content'].sudo()
        Log = self.env[LOG_MODEL].sudo()
        channels = ['any', 'email'] + (['whatsapp'] if self._whatsapp_enabled() else [])
        base = [
            ('lifecycle', '=', 'ready'),
            '|', ('available_from', '=', False), ('available_from', '<=', today),
            ('channel', 'in', channels),
            ('account_status', 'in', ('any', target.get('kind') or 'customer')),
        ]

        def unused(contents):
            return contents - Log.search([
                ('account_id', '=', account.id), ('content_id', 'in', contents.ids),
            ]).content_id

        dated = Content.search(base + [('specific_date', '=', today)])
        if dated:  # no regular content on that day, even once it is sent
            return unused(dated)[:1], False
        if not due:
            return Content, False
        technology = self._technology_key(account, target)
        eligible = Content.search(base + [
            ('specific_date', '=', False),
            '|', ('category', '=', False),
            ('category', 'in', ['any'] + ([technology] if technology else [])),
            '|', ('industry_id', '=', False),
            ('industry_id', '=', account.industry_id.id),
        ])
        if not eligible:
            return eligible, _("No matching content: no content enabled for automatic sending matches "
                               "the Technology, Industry, Channel and Account Status "
                               "of this account.")
        rest = unused(eligible)
        if not rest:
            return rest, _("No unused content: this account already received "
                           "all the matching content.")
        return rest[0], False

    @api.model
    def _is_due(self, account, target, today):
        """Customer accounts: every Wednesday. Opportunities: the daily /
        weekly frequency of their stage."""
        last = account.ft_followup_last_date
        if target.get('kind') == 'customer':
            return today.weekday() == CUSTOMER_WEEKDAY and not (last and last >= today)
        if not last:
            return True
        if target['frequency'] == 'daily':
            return last < today
        return (today - last).days >= WEEKLY_DAYS

    # ------------------------------------------------------------------
    # Activities
    # ------------------------------------------------------------------
    @api.model
    def _activity_vals(self, account, target, recipient, type_xmlid, summary, user,
                       note=None):
        record = target['lead'] or account
        vals = {
            'res_model_id': self.env['ir.model']._get_id(record._name),
            'res_id': record.id,
            'activity_type_id': self.env.ref(type_xmlid).id,
            'summary': summary,
            'note': note or False,
            'user_id': user.id,
            'date_deadline': fields.Date.context_today(self),
        }
        Activity = self.env['mail.activity']
        if 'parent_partner_id' in Activity._fields and account.is_company:
            vals['parent_partner_id'] = account.id
            if recipient != account and recipient.parent_id == account:
                vals['child_partner_id'] = recipient.id
        return vals

    @api.model
    def _log_completed_activity(self, account, target, recipient, summary, type_xmlid,
                                note=None):
        """A Completed activity owned by System (OdooBot) for one send."""
        try:
            with self.env.cr.savepoint():
                activity = self.env['mail.activity'].sudo().create(self._activity_vals(
                    account, target, recipient, type_xmlid, summary,
                    self.env.ref('base.user_root'), note))
                activity.action_done()
        except Exception:  # noqa: BLE001 - the send itself already happened
            _logger.exception("Follow-up: could not log the '%s' activity for %s",
                              summary, account.display_name)

    @api.model
    def _ensure_call_task(self, account, target, today):
        """Monthly call activity for the account owner (made manually)."""
        last = account.ft_followup_last_call_date
        if last and (today - last).days < CALL_DAYS:
            return False
        owner = account.user_id or target['user']
        if not owner:
            return False
        try:
            with self.env.cr.savepoint():
                self.env['mail.activity'].sudo().create(self._activity_vals(
                    account, target, account, 'mail.mail_activity_data_call',
                    _("Follow-up call"), owner))
                account.write({'ft_followup_last_call_date': today})
        except Exception:  # noqa: BLE001
            _logger.exception("Follow-up: could not create the call task for %s",
                              account.display_name)
            return False
        return True

    # ------------------------------------------------------------------
    # Channels
    # ------------------------------------------------------------------
    @api.model
    def _email_message_copy(self, value):
        """Remove standalone pasted salutations/signatures from reusable copy."""
        if is_html_empty(value):
            return ''
        root = html_parser.fragment_fromstring(value, create_parent='div')
        blocks = root.xpath('.//*[self::p or self::div][not(.//p or .//div)]')
        signature = False
        first = True
        for block in blocks:
            text = ' '.join(block.text_content().split())
            if not text:
                block.drop_tree()
                continue
            if first and re.fullmatch(r'(?:hello|hi|dear)\s+[^,!.:]{1,100}[,!]?', text, re.I):
                block.drop_tree()
                continue
            first = False
            if re.fullmatch(r'(?:kind regards|best regards|regards|sincerely|best wishes)[,.!]?', text, re.I):
                signature = True
            if signature:
                block.drop_tree()
        return (root.text or '') + ''.join(
            html_parser.tostring(child, encoding='unicode') for child in root)

    @api.model
    def _render_email_body(self, log):
        """Generate concise targeted email copy; preserve dated announcements."""
        content, partner, user = log.content_id, log.partner_id, log.user_id
        account = log.account_id
        body = Markup('<div style="font-family:Arial,sans-serif;font-size:14px;'
                      'line-height:1.6;color:#263238;max-width:640px">')
        body += Markup('<p>%s</p>') % (_("Hello %s,", partner.name)
                                     if partner.name else _("Hello,"))
        technology = (dict(odoo='Odoo', salesforce='Salesforce',
                           custom='custom solutions').get(content.category)
                      if not content.specific_date else False)
        industry = content.industry_id.name if not content.specific_date else False
        customer = account.name or partner.name or _("your team")
        focus = {
            'odoo': _("connecting sales, inventory and accounting with Odoo"),
            'salesforce': _("managing customer relationships and sales follow-ups with Salesforce"),
            'custom': _("building software around your business workflows"),
        }.get(content.category) if technology else False
        if focus and industry:
            intro = _("For %(customer)s in the %(industry)s industry, "
                      "we can help with %(focus)s.", customer=customer,
                      industry=industry, focus=focus)
        elif focus:
            intro = _("We can help %(customer)s with %(focus)s.",
                      customer=customer, focus=focus)
        elif industry:
            intro = _("We can help %(customer)s simplify business workflows "
                      "in the %(industry)s industry.", customer=customer, industry=industry)
        else:
            intro = _("I’m sharing %(content)s with %(customer)s for review.",
                      content=content.name, customer=customer)
        body += Markup('<p>%s</p>') % intro
        # Regular email copy is generated from targeting metadata. Do not
        # append a shared sales pitch or pasted personal signature.
        # Dated announcements retain their specific Marketing message.
        if content.specific_date:
            message = self._email_message_copy(content.body_html)
            if message:
                body += Markup(message)
        elif technology or industry:
            body += Markup('<p>%s</p>') % _(
                "I’m sharing %(content)s for your review.", content=content.name)
        if content.url:
            body += Markup('<p><a href="%s">%s</a></p>') % (content.url, _("View resource"))
        body += Markup('<p>%s</p>') % _(
            "Would you like a brief discussion?")
        body += Markup('<p>%s<br/><strong>%s</strong>') % (_("Regards,"), user.name)
        if user.ft_followup_mobile:
            body += Markup('<br/>%s') % user.ft_followup_mobile
        if user.ft_followup_email:
            body += Markup('<br/>%s') % user.ft_followup_email
        body += Markup('</p></div>')
        return body

    @api.model
    def _send_email(self, log, email_to):
        user, content, partner = log.user_id, log.content_id, log.partner_id
        if not (content.email_subject or '').strip():
            return log.write({'email_state': 'skipped', 'email_error': _(
                "Content subject is required before sending.")})
        if not user.ft_followup_email:
            return log.write({'email_state': 'skipped', 'email_error': _(
                "Salesperson Company E-mail missing.")})
        if not email_to:
            return log.write({'email_state': 'skipped', 'email_error': _(
                "Recipient e-mail missing.")})
        body = self._render_email_body(log)
        # Sent through the shared support mailbox, under the salesperson's
        # name; the customer's reply goes to the salesperson.
        mailbox = self._sender_mailbox()
        if not mailbox:
            return log.write({'email_state': 'skipped', 'email_error': _(
                "Follow-up Sender E-mail missing in the CRM settings.")})
        sender = formataddr((user.name, mailbox))
        reply_to = formataddr((user.name, user.ft_followup_email))
        subject = content.email_subject.strip()
        mail = self.env['mail.mail'].sudo().create({
            'subject': subject,
            'body_html': body,
            'email_from': sender,
            'reply_to': reply_to,
            'email_to': email_to,
            'author_id': user.partner_id.id,
            'model': LOG_MODEL,
            'res_id': log.id,
            'auto_delete': False,
            'attachment_ids': [Command.set(content.attachment_ids.ids)],
        })
        log.write({'email_state': 'queued', 'email_error': False, 'mail_id': mail.id})
        mail.send(raise_exception=False)
        return self._sync_email(log)

    @api.model
    def _sync_email(self, log):
        """Copy the real result of the e-mail on the log: Sent only once
        the mail server accepted it, Failed with its error, else Queued."""
        mail = log.mail_id.sudo().exists()
        if not mail or mail.state == 'sent':
            return log.write({'email_state': 'sent', 'email_error': False})
        if mail.state in ('exception', 'cancel'):
            return log.write({'email_state': 'failed', 'email_error': (
                mail.failure_reason or _("The e-mail could not be sent."))[:500]})
        return log.write({'email_state': 'queued'})

    @api.model
    def _sender_mailbox(self):
        """The support mailbox the follow-up e-mails leave from."""
        mailbox = self.env['ir.config_parameter'].sudo().get_param(SENDER_PARAM)
        if not mailbox:
            server = self.env['ir.mail_server'].sudo().search([], order='sequence', limit=1)
            mailbox = (server.smtp_user if '@' in (server.smtp_user or '') else False
                       ) or self.env.company.email
        return (mailbox or '').strip()

    @api.model
    def _whatsapp_number(self, partner):
        for fname in ('mobile', 'phone'):
            if fname in partner._fields and partner[fname]:
                number = partner._phone_format(fname=fname)
                if number:
                    return fname, number
        return False, False

    @api.model
    def _send_whatsapp(self, log):
        """Send the content through the salesperson's WhatsApp gateway: the
        attachments as media with the Body as caption, or the Body as a
        text message when there is no attachment (synchronous)."""
        skip = lambda reason: log.write(  # noqa: E731
            {'whatsapp_state': 'skipped', 'whatsapp_error': reason})
        partner = log.partner_id.sudo()
        content = log.content_id.sudo()
        gateway = log.user_id.sudo().ft_followup_gateway_id
        if not gateway:
            return skip(_("The salesperson has no WhatsApp number (gateway)."))
        kinds = self.env['mail.gateway.whatsapp']._get_whatsapp_mimetype_kind()
        files = content.attachment_ids.filtered(lambda a: a.mimetype in kinds)
        left_out = len(content.attachment_ids) - len(files)
        text = html2plaintext(content.body_html or '').strip()
        if not files and not text:
            return skip(_("Nothing WhatsApp can send: no body and no supported file."))
        fname, number = self._whatsapp_number(partner)
        if not number:
            return skip(_("The recipient has no valid mobile number."))
        log.write({'whatsapp_number': number})
        partner._whatsapp_get_channel(fname, gateway)
        channel = self.env['res.partner.gateway.channel'].sudo().search([
            ('partner_id', '=', partner.id), ('gateway_id', '=', gateway.id),
            ('gateway_token', '=', number.replace('+', ''))], limit=1)
        if not channel:
            return log.write({'whatsapp_state': 'failed', 'whatsapp_error': _(
                "The WhatsApp channel of the recipient could not be created.")})
        context = {'res_id': log.id, 'default_res_id': log.id}
        # The approved template of the content (newest version) reaches every
        # customer; without one, the Body / files only reach customers who
        # wrote in the last 24 hours (Meta rule).
        template = content.whatsapp_template_ids.filtered(
            lambda t: t.gateway_id == gateway and t.state == 'approved').sorted('id')[-1:]
        if template:
            context['whatsapp_template_id'] = template.id
            left_out, files = len(content.attachment_ids), files.browse()
        elif (text and len(text) <= CAPTION_MAX
                and any(kinds[a.mimetype] in CAPTION_KINDS for a in files)):
            context[CAPTION_CONTEXT] = {'text': text}
        message = log.sudo().with_context(**context).message_post(
            body=(content.body_html or template.body) if (text or template) else '',
            attachment_ids=files.ids,
            subtype_xmlid='mail.mt_comment', message_type='comment',
            gateway_notifications=[{
                'channel_type': 'gateway',
                'gateway_channel_id': channel.id,
                'partner_id': partner.id,
            }])
        notifications = self.env['mail.notification'].sudo().search([
            ('mail_message_id', '=', message.id),
            ('notification_type', '=', 'gateway')], order='id desc')
        failed = notifications.filtered(lambda n: n.notification_status == 'exception')[:1]
        if failed or not notifications[:1].gateway_message_id:
            return log.write({'whatsapp_state': 'failed', 'whatsapp_error': (
                failed.failure_reason
                or _("The WhatsApp gateway did not confirm the message."))[:500]})
        return log.write({
            'whatsapp_state': 'sent',
            'whatsapp_error': (
                _("Sent as template %s; attachments go by e-mail only.",
                  template.template_name) if template
                else _("%s file(s) of a type WhatsApp does not accept "
                       "were left out.", left_out) if left_out else False),
            'whatsapp_message_id': notifications[:1].gateway_message_id})

    # ------------------------------------------------------------------
    # One account
    # ------------------------------------------------------------------
    @api.model
    def _whatsapp_enabled(self):
        return bool(self.env['ir.config_parameter'].sudo().get_param(WHATSAPP_PARAM))

    @api.model
    def _email_of(self, log):
        return log.partner_id.sudo().email or log.lead_id.sudo().email_from

    @api.model
    def _record_sent(self, log):
        """Completed "Mail" / "Message" activity (owner System) and message
        tracking, once per channel, only after a confirmed send."""
        account = log.account_id
        target = {'lead': log.lead_id, 'user': log.user_id}
        for channel, label, xmlid in (
                ('email', _("Mail"), 'mail.mail_activity_data_email'),
                ('whatsapp', _("Message"), 'mail.mail_activity_data_todo')):
            if log['%s_state' % channel] != 'sent' or log['%s_activity_done' % channel]:
                continue
            note = _("Content: %(content)s · Customer: %(customer)s · "
                     "Opportunity: %(lead)s · Channel: %(channel)s · Sent: %(date)s",
                     content=log.content_id.name, customer=account.name,
                     lead=log.lead_id.name or '-', channel=label,
                     date=fields.Date.to_string(fields.Date.context_today(self)))
            self._log_completed_activity(account, target, log.partner_id, label, xmlid, note)
            if channel == 'email':
                self.env['ft.message.tracking'].sudo().create({
                    'message_type': 'email', 'direction': 'outbound',
                    'partner_id': log.partner_id.id,
                    'subject': log.content_id.email_subject or log.content_id.name,
                })
            log.write({'%s_activity_done' % channel: True})

    @api.model
    def _send_channels(self, log, today):
        """Send what is still owed on a delivery: never a channel that is
        already Sent or Queued, so a retry cannot duplicate a message."""
        jobs = []
        via = log.content_id.channel or 'any'
        if via == 'whatsapp':
            if not log.email_state:
                log.write({'email_state': 'skipped',
                           'email_error': _("The content is for WhatsApp only.")})
        elif log.email_state not in ('sent', 'queued'):
            jobs.append(('email', lambda: self._send_email(log, self._email_of(log))))
        if via == 'email':
            if not log.whatsapp_state:
                log.write({'whatsapp_state': 'skipped',
                           'whatsapp_error': _("The content is for e-mail only.")})
        elif not self._whatsapp_enabled():
            if not log.whatsapp_state:
                log.write({'whatsapp_state': 'skipped',
                           'whatsapp_error': _("WhatsApp is switched off in the settings.")})
        elif log.whatsapp_state != 'sent':
            jobs.append(('whatsapp', lambda: self._send_whatsapp(log)))
        for channel, send in jobs:
            try:
                with self.env.cr.savepoint():
                    send()
            except Exception as exc:  # noqa: BLE001 - kept on the log
                _logger.exception("Follow-up %s failed for %s", channel,
                                  log.account_id.display_name)
                log.write({'%s_state' % channel: 'failed',
                           '%s_error' % channel: str(exc)[:500]})
        log.write({'attempts': log.attempts + 1, 'last_attempt_date': today})
        self._record_sent(log)

    @api.model
    def _skip(self, account, target, today, reason):
        """Keep ONE "Skipped" line per account and reason, refreshed at each
        run, so an empty run is always explained without flooding the log."""
        Log = self.env[LOG_MODEL].sudo()
        last = Log.search([('account_id', '=', account.id)], order='id desc', limit=1)
        if last and not last.content_id and last.skip_reason == reason:
            if last.date != today:
                last.write({'date': today})
            return False
        lead = target['lead']
        Log.create({
            'date': today, 'account_id': account.id,
            'partner_id': (lead.partner_id if lead and lead.partner_id else account).id,
            'lead_id': lead.id if lead else False,
            'user_id': (target['user'] or account.user_id).id or False,
            'frequency': target['frequency'], 'skip_reason': reason,
        })
        return True

    @api.model
    def _process(self, account, target, today):
        """Returns True when something was sent or created for the account."""
        if account.ft_followup_dnd:
            return False
        # Two runs at the same moment: the second one leaves the account.
        self.env.cr.execute(
            "SELECT id FROM res_partner WHERE id = %s FOR UPDATE NOWAIT", [account.id])
        done = self._ensure_call_task(account, target, today)
        Log = self.env[LOG_MODEL].sudo()
        # Controlled retry: a failed channel is tried again once a day, at
        # most MAX_ATTEMPTS times; a channel already sent is never repeated.
        failed = [('email_state', '=', 'failed')]
        if self._whatsapp_enabled():
            failed = ['|', ('whatsapp_state', '=', 'failed')] + failed
        retry = Log.search([
            ('account_id', '=', account.id), ('content_id', '!=', False),
            # a content returned to the library or archived is not retried
            ('content_id.lifecycle', '=', 'ready'), ('content_id.active', '=', True),
            ('attempts', '<', MAX_ATTEMPTS),
            '|', ('last_attempt_date', '=', False), ('last_attempt_date', '<', today),
        ] + failed, order='id desc', limit=1)
        if retry:
            self._send_channels(retry, today)
            return True
        # One new content per account per day.
        if Log.search_count([('account_id', '=', account.id), ('date', '=', today),
                             ('content_id', '!=', False)], limit=1):
            return done
        user = target['user'] or account.user_id
        lead = target['lead']
        recipient = (lead.partner_id if lead and lead.partner_id else account).sudo()
        email_to = recipient.email or (lead.email_from if lead else False)
        due = self._is_due(account, target, today)
        content, reason = self._next_content(account, target, today, due)
        if not content:
            return (self._skip(account, target, today, reason) if reason else False) or done
        if not user:
            return self._skip(account, target, today, _("No salesperson assigned.")) or done
        if not email_to and not (self._whatsapp_enabled()
                                 and self._whatsapp_number(recipient)[1]):
            return self._skip(account, target, today, _("Recipient e-mail missing.")) or done
        log = Log.create({
            'date': today, 'account_id': account.id, 'partner_id': recipient.id,
            'lead_id': lead.id if lead else False, 'user_id': user.id,
            'content_id': content.id, 'frequency': target['frequency'],
        })
        # The schedule counts from the attempt: a failure is retried on this
        # same delivery, it never makes the next content go out early.
        # Specific-date content is extra: it does not move the schedule.
        if not content.specific_date:
            account.write({'ft_followup_last_date': today})
        self._send_channels(log, today)
        return True

    @api.model
    def _sync_queued(self):
        """E-mails left Queued by an earlier run: take their final result."""
        for log in self.env[LOG_MODEL].sudo().search([('email_state', '=', 'queued')]):
            self._sync_email(log)
            self._record_sent(log)

    # ------------------------------------------------------------------
    # Cron / manual run
    # ------------------------------------------------------------------
    @api.model
    def _cron_run(self):
        Param = self.env['ir.config_parameter'].sudo()
        if not Param.get_param(ENABLED_PARAM):
            return False
        tz = pytz.timezone(self.env.company.partner_id.tz or self.env.user.tz or 'UTC')
        now = datetime.now(tz)
        today = now.date()
        forced = self.env.context.get(FORCE_CONTEXT)
        if not forced and not SEND_HOURS[0] <= now.hour < SEND_HOURS[1]:
            return False
        if not forced and today.weekday() >= 5 and not Param.get_param(WEEKENDS_PARAM):
            return False
        self.sudo()._sync_queued()
        self.env['ft.crm.followup.content'].sudo()._ft_sync_wa_templates()
        handled = 0
        for account, target in self.sudo()._targets().items():
            try:
                with self.env.cr.savepoint():
                    touched = self.sudo()._process(account.sudo(), target, today)
            except Exception:  # noqa: BLE001 - one account must not block the rest
                _logger.exception("Follow-up failed for %s", account.display_name)
                continue
            if touched:
                handled += 1
                if not config['test_enable']:
                    self.env.cr.commit()  # a sent message must never be re-sent
                if handled >= BATCH:
                    break
        _logger.info("CRM follow-up: %s account(s) handled.", handled)
        return True

    @api.model
    def action_run_now(self):
        """Run Follow-up Now: ignores the send hours and the weekend rule;
        DND, eligibility, frequency and duplicate checks all still apply."""
        self.with_context(**{FORCE_CONTEXT: True})._cron_run()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Follow-up Log"),
            'res_model': LOG_MODEL,
            'view_mode': 'list,form',
            'domain': [('date', '=', fields.Date.context_today(self))],
        }
