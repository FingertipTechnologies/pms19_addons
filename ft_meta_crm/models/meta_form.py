# -*- coding: utf-8 -*-
from datetime import timedelta
import json
import logging
import requests
from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

GRAPH_API_VERSION = 'v21.0'

ODOO_FIELD_SELECTION = [
    ('contact_name', 'Contact Name'),
    ('partner_name', 'Company Name'),
    ('email_from', 'Email Address'),
    ('mobile', 'Mobile Phone'),
    ('phone', 'Office Phone'),
    ('business_challenge', 'Business Challenge'),
    ('street', 'Street Address'),
    ('city', 'City'),
    ('description', 'Add to Notes/Description'),
    ('skip', 'Do Not Map (Ignore)'),
]


class MetaForm(models.Model):
    _name = 'meta.form'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _description = 'Meta Lead Form'
    _order = 'name'

    name = fields.Char(string='Form Name', required=True, tracking=True)
    form_id = fields.Char(string='Form ID', required=True, index=True)
    page_id = fields.Many2one('meta.page', string='Facebook Page', required=True, ondelete='cascade')
    cus_campaign_id = fields.Many2one('cus.campaign', string='Linked Campaign')
    mapping_ids = fields.One2many('meta.form.mapping', 'form_id', string='Field Mappings')
    active = fields.Boolean(string='Active', default=True)
    lead_count = fields.Integer(string='Leads Captured', compute='_compute_lead_count')

    # Health, Backoff & Auto-Disable Fields
    consecutive_failures = fields.Integer(string='Consecutive Failures', default=0, tracking=True)
    sync_status = fields.Selection([
        ('healthy', 'Healthy'),
        ('backoff', 'Backing Off'),
        ('disabled', 'Auto-Disabled'),
    ], string='Sync Status', default='healthy', tracking=True)
    sync_auto_disabled = fields.Boolean(string='Sync Auto-Disabled', default=False, tracking=True)
    last_sync_date = fields.Datetime(string='Last Successful Sync')
    last_error_date = fields.Datetime(string='Last Failure Date')
    last_error_message = fields.Text(string='Last Error Message')
    next_sync_earliest = fields.Datetime(string='Next Sync Earliest (Backoff)')

    _form_id_uniq = models.Constraint('UNIQUE(form_id)', 'The Facebook Form ID must be unique!')

    def _compute_lead_count(self):
        CrmLead = self.env['crm.lead']
        for form in self:
            form.lead_count = CrmLead.search_count([('meta_form_id', '=', form.id)])

    def action_view_leads(self):
        self.ensure_one()
        return {
            'name': f"Leads from {self.name}",
            'type': 'ir.actions.act_window',
            'res_model': 'crm.lead',
            'view_mode': 'list,form',
            'domain': [('meta_form_id', '=', self.id)],
            'context': {'default_meta_form_id': self.id},
        }

    def action_reset_sync_status(self):
        """Manually reset error counts and re-enable sync for this form."""
        self.ensure_one()
        self.write({
            'consecutive_failures': 0,
            'sync_status': 'healthy',
            'sync_auto_disabled': False,
            'next_sync_earliest': False,
            'last_error_message': False,
        })
        self.message_post(body="Sync health manually reset by user. Error counter cleared and sync re-enabled.")
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Sync Status Reset',
                'message': f"Form '{self.name}' sync re-enabled and error counter reset to 0.",
                'type': 'success',
                'sticky': False,
            }
        }

    def _handle_sync_failure(self, error_message):
        """Record consecutive failure, compute exponential backoff or auto-disable, and alert admins."""
        self.ensure_one()
        params = self.env['ir.config_parameter'].sudo()
        try:
            max_failures = int(params.get_param('ft_meta_crm.max_consecutive_failures', '5') or 5)
        except (ValueError, TypeError):
            max_failures = 5

        try:
            base_minutes = int(params.get_param('ft_meta_crm.backoff_base_minutes', '15') or 15)
        except (ValueError, TypeError):
            base_minutes = 15

        new_fail_count = self.consecutive_failures + 1
        now = fields.Datetime.now()

        vals = {
            'consecutive_failures': new_fail_count,
            'last_error_date': now,
            'last_error_message': error_message,
        }

        if new_fail_count >= max_failures:
            vals['sync_auto_disabled'] = True
            vals['sync_status'] = 'disabled'
            vals['next_sync_earliest'] = False
            self.write(vals)

            self._notify_admins_of_sync_failure(error_message, new_fail_count)
        else:
            delay_minutes = min(base_minutes * (2 ** (new_fail_count - 1)), 1440)
            vals['sync_status'] = 'backoff'
            vals['next_sync_earliest'] = now + timedelta(minutes=delay_minutes)
            self.write(vals)

        # Log deduplicated error
        self.env['meta.log'].sudo().log_error(
            name=f"Cron Sync Error for Form '{self.name}'",
            direction='inbound',
            error_message=error_message,
            meta_form_id=self.id,
            deduplicate=True,
        )

    def _notify_admins_of_sync_failure(self, error_message, failure_count):
        """Send notification and schedule activity for administrators upon auto-disable."""
        self.ensure_one()
        alert_body = (
            f"<p>Background sync for Meta Form <b>{self.name}</b> (ID: {self.form_id}) "
            f"has been <b>automatically disabled</b> after <b>{failure_count} consecutive failures</b> "
            f"to protect your Meta API quota and prevent database bloat.</p>"
            f"<p><b>Last Error:</b> <pre>{error_message}</pre></p>"
            f"<p>Please verify your Meta Access Token or Form configuration. "
            f"Once resolved, click <b>'Reset Sync Status'</b> on the form to resume syncing.</p>"
        )

        self.message_post(body=alert_body, message_type='notification', subtype_xmlid='mail.mt_note')

        admin_group = self.env.ref('sales_team.group_sale_manager', raise_if_not_found=False) \
                      or self.env.ref('base.group_system', raise_if_not_found=False)
        target_users = admin_group.users if admin_group else self.env.user
        assignee = target_users[0] if target_users else self.env.user

        act_type = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        if act_type and assignee:
            existing_act = self.env['mail.activity'].sudo().search([
                ('res_model', '=', self._name),
                ('res_id', '=', self.id),
                ('activity_type_id', '=', act_type.id),
                ('summary', 'ilike', 'Meta Lead Ads Sync Failure'),
            ], limit=1)
            if not existing_act:
                self.sudo().activity_schedule(
                    activity_type_id=act_type.id,
                    summary=f"Meta Lead Ads Sync Failure: {self.name}",
                    note=f"Sync auto-disabled after {failure_count} errors: {error_message[:200]}",
                    user_id=assignee.id,
                )

    def action_fetch_leads(self):
        """Fetch recent leads from Meta Graph API for this form."""
        self.ensure_one()
        token = self.page_id._get_token()
        if not token:
            err = "No Access Token found on Facebook Page or System Settings."
            self._handle_sync_failure(err)
            raise UserError(err)

        url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{self.form_id}/leads"
        params = {
            'access_token': token,
            'limit': 50,
            'fields': 'id,created_time,field_data,ad_id,ad_name,campaign_id,campaign_name',
        }

        created_count = 0
        try:
            response = requests.get(url, params=params, timeout=20)
            res_data = response.json()
            if response.status_code != 200:
                err_msg = res_data.get('error', {}).get('message', response.text)
                raise UserError(f"Meta Graph API error ({response.status_code}): {err_msg}")

            leads = res_data.get('data', [])
            for l_data in leads:
                lead_id = self.process_lead_data(l_data)
                if lead_id:
                    created_count += 1

            self.write({
                'consecutive_failures': 0,
                'sync_status': 'healthy',
                'sync_auto_disabled': False,
                'next_sync_earliest': False,
                'last_sync_date': fields.Datetime.now(),
                'last_error_message': False,
            })

            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Leads Synced',
                    'message': f"Processed {len(leads)} leads from Meta. {created_count} new leads created.",
                    'type': 'success',
                    'sticky': False,
                }
            }
        except Exception as e:
            _logger.exception("Error backfilling leads for form %s: %s", self.form_id, e)
            self._handle_sync_failure(str(e))
            raise UserError(f"Error fetching leads: {e}")

    @api.model
    def cron_sync_active_forms_leads(self):
        """Scheduled action with exponential backoff, rate limiting, and auto-disable."""
        now = fields.Datetime.now()
        active_forms = self.search([
            ('active', '=', True),
            ('sync_auto_disabled', '=', False),
        ])
        _logger.info("Running Meta Lead Ads scheduled cron for %s candidate active forms.", len(active_forms))

        failed_forms = 0
        processed_forms = 0

        for form in active_forms:
            if form.next_sync_earliest and form.next_sync_earliest > now:
                _logger.info("Skipping form '%s' (%s) due to exponential backoff until %s.",
                             form.name, form.form_id, form.next_sync_earliest)
                continue

            processed_forms += 1
            try:
                form.action_fetch_leads()
            except Exception as e:
                failed_forms += 1
                _logger.warning("Cron lead fetch failed for form '%s' (%s): %s", form.name, form.form_id, e)

        # Global safety check: if all processed forms failed, track global cron failures
        params = self.env['ir.config_parameter'].sudo()
        if processed_forms > 0 and failed_forms == processed_forms:
            global_fails = int(params.get_param('ft_meta_crm.global_consecutive_cron_failures', '0') or 0) + 1
            params.set_param('ft_meta_crm.global_consecutive_cron_failures', str(global_fails))
            if global_fails >= 10:
                _logger.error("Meta Lead Ads cron: 10 consecutive runs failed across all forms. Auto-disabling cron.")
                cron = self.env.ref('ft_meta_crm.ir_cron_meta_lead_sync', raise_if_not_found=False)
                if cron:
                    cron.write({'active': False})
        elif processed_forms > 0 and failed_forms < processed_forms:
            params.set_param('ft_meta_crm.global_consecutive_cron_failures', '0')

    def process_lead_data(self, lead_dict):
        """Parse raw lead dict from Meta and create crm.lead if not already existing.

        Returns crm.lead record if newly created, or False if duplicate/skipped.
        """
        leadgen_id = lead_dict.get('id')
        if not leadgen_id:
            return False

        # Duplicate check
        existing = self.env['crm.lead'].sudo().search([('meta_lead_id', '=', str(leadgen_id))], limit=1)
        if existing:
            _logger.info("Meta leadgen_id %s already exists in Odoo as CRM Lead ID %s. Skipping.", leadgen_id, existing.id)
            return False

        field_data = lead_dict.get('field_data', [])
        values_by_key = {}
        for item in field_data:
            key = item.get('name')
            vals = item.get('values') or []
            values_by_key[key] = vals[0] if vals else ''

        mapping_dict = {m.fb_field_key: m.odoo_field for m in self.mapping_ids}

        lead_vals = {
            'meta_lead_id': str(leadgen_id),
            'meta_page_id': self.page_id.id if self.page_id else False,
            'meta_form_id': self.id,
            'lead_source': 'meta',
            'meta_raw_data': json.dumps(lead_dict, indent=2),
        }

        if self.cus_campaign_id:
            lead_vals['cus_campaign_id'] = self.cus_campaign_id.id

        params = self.env['ir.config_parameter'].sudo()
        def_type = params.get_param('ft_meta_crm.default_type', 'lead')
        lead_vals['type'] = def_type

        def_team_id = params.get_param('ft_meta_crm.default_team_id')
        if def_team_id and def_team_id.isdigit():
            lead_vals['team_id'] = int(def_team_id)

        def_user_id = params.get_param('ft_meta_crm.default_user_id')
        if def_user_id and def_user_id.isdigit():
            lead_vals['user_id'] = int(def_user_id)
            lead_vals['bdr_id'] = int(def_user_id)

        description_lines = [f"Meta Form: {self.name} (ID: {self.form_id})"]
        campaign_name = lead_dict.get('campaign_name')
        if campaign_name:
            description_lines.append(f"Meta Campaign: {campaign_name}")

        contact_name = ''
        company_name = ''

        for key, val in values_by_key.items():
            odoo_target = mapping_dict.get(key)
            if not odoo_target:
                key_lower = key.lower()
                if 'email' in key_lower:
                    odoo_target = 'email_from'
                elif any(k in key_lower for k in ('phone', 'mobile')):
                    odoo_target = 'mobile'
                elif any(k in key_lower for k in ('full_name', 'name')):
                    odoo_target = 'contact_name'
                elif any(k in key_lower for k in ('company', 'org')):
                    odoo_target = 'partner_name'
                else:
                    odoo_target = 'description'

            if odoo_target == 'contact_name':
                contact_name = val
                lead_vals['contact_name'] = val
            elif odoo_target == 'partner_name':
                company_name = val
                lead_vals['partner_name'] = val
            elif odoo_target == 'email_from':
                lead_vals['email_from'] = val
            elif odoo_target == 'mobile':
                lead_vals['mobile'] = val
            elif odoo_target == 'phone':
                lead_vals['phone'] = val
            elif odoo_target == 'business_challenge':
                lead_vals['business_challenge'] = val
            elif odoo_target == 'city':
                lead_vals['city'] = val
            elif odoo_target == 'street':
                lead_vals['street'] = val
            elif odoo_target == 'description':
                description_lines.append(f"{key}: {val}")

        lead_title = contact_name or company_name or f"Meta Lead #{leadgen_id}"
        lead_vals['name'] = f"[Meta] {lead_title}"
        lead_vals['description'] = "\n".join(description_lines)

        new_lead = self.env['crm.lead'].sudo().create(lead_vals)

        # Audit log
        self.env['meta.log'].sudo().create({
            'name': f"Inbound Lead #{leadgen_id}",
            'direction': 'inbound',
            'status': 'success',
            'leadgen_id': str(leadgen_id),
            'meta_form_id': self.id,
            'crm_lead_id': new_lead.id,
            'request_data': json.dumps(lead_dict, indent=2),
            'response_data': f"Created crm.lead ID {new_lead.id} with source 'meta'",
        })

        return new_lead


class MetaFormMapping(models.Model):
    _name = 'meta.form.mapping'
    _description = 'Meta Form Question to Odoo Field Mapping'
    _order = 'form_id, fb_field_key'

    form_id = fields.Many2one('meta.form', string='Lead Form', required=True, ondelete='cascade')
    fb_field_key = fields.Char(string='Meta Field Key', required=True)
    fb_field_label = fields.Char(string='Meta Field Label / Question')
    odoo_field = fields.Selection(
        ODOO_FIELD_SELECTION,
        string='Odoo Target Field',
        required=True,
        default='description',
    )
