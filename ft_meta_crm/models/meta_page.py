# -*- coding: utf-8 -*-
import logging
import requests
from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

GRAPH_API_VERSION = 'v21.0'


class MetaPage(models.Model):
    _name = 'meta.page'
    _description = 'Meta Facebook Page'
    _order = 'name'

    name = fields.Char(string='Page Name', required=True)
    page_id = fields.Char(string='Facebook Page ID', required=True, index=True)
    access_token = fields.Char(
        string='Page Access Token',
        help="Optional page-specific token. If left blank, the global permanent token in CRM Settings is used.",
    )
    active = fields.Boolean(string='Active', default=True)
    form_ids = fields.One2many('meta.form', 'page_id', string='Lead Forms')
    form_count = fields.Integer(string='Form Count', compute='_compute_form_count')

    _page_id_uniq = models.Constraint('UNIQUE(page_id)', 'The Facebook Page ID must be unique!')

    def _compute_form_count(self):
        for rec in self:
            rec.form_count = len(rec.form_ids)

    def _get_token(self):
        self.ensure_one()
        if self.access_token:
            return self.access_token.strip()
        global_token = self.env['ir.config_parameter'].sudo().get_param('ft_meta_crm.access_token')
        if not global_token:
            raise UserError("No Meta Access Token configured! Please set it in CRM Settings or on this Page.")
        return global_token.strip()

    def action_fetch_forms(self):
        """Fetch all lead generation forms for this page from Meta Graph API."""
        self.ensure_one()
        token = self._get_token()
        url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{self.page_id}/leadgen_forms"
        params = {
            'access_token': token,
            'fields': 'id,name,status,questions',
            'limit': 100,
        }

        try:
            response = requests.get(url, params=params, timeout=20)
            res_data = response.json()
            if response.status_code != 200:
                err_msg = res_data.get('error', {}).get('message', response.text)
                raise UserError(f"Meta Graph API error ({response.status_code}): {err_msg}")

            forms_data = res_data.get('data', [])
            MetaForm = self.env['meta.form']
            MetaMapping = self.env['meta.form.mapping']

            for fdata in forms_data:
                form_fb_id = fdata.get('id')
                form_name = fdata.get('name')
                existing_form = MetaForm.search([('form_id', '=', form_fb_id)], limit=1)

                if existing_form:
                    form_record = existing_form
                    form_record.write({'name': form_name, 'page_id': self.id})
                else:
                    form_record = MetaForm.create({
                        'name': form_name,
                        'form_id': form_fb_id,
                        'page_id': self.id,
                    })

                # Process questions and create default mappings if missing
                questions = fdata.get('questions', [])
                for q in questions:
                    q_key = q.get('key')
                    q_label = q.get('label') or q_key
                    mapping_exists = MetaMapping.search([
                        ('form_id', '=', form_record.id),
                        ('fb_field_key', '=', q_key),
                    ], limit=1)

                    if not mapping_exists:
                        # Auto-guess target Odoo field based on key or label
                        odoo_target = 'description'
                        key_lower = (q_key or '').lower()
                        label_lower = (q_label or '').lower()

                        if any(k in key_lower or k in label_lower for k in ('full_name', 'name', 'first_name')):
                            odoo_target = 'contact_name'
                        elif any(k in key_lower or k in label_lower for k in ('email', 'e-mail')):
                            odoo_target = 'email_from'
                        elif any(k in key_lower or k in label_lower for k in ('phone', 'mobile', 'tel')):
                            odoo_target = 'mobile'
                        elif any(k in key_lower or k in label_lower for k in ('company', 'organization', 'org')):
                            odoo_target = 'partner_name'
                        elif any(k in key_lower or k in label_lower for k in ('challenge', 'requirement', 'project', 'need')):
                            odoo_target = 'business_challenge'

                        MetaMapping.create({
                            'form_id': form_record.id,
                            'fb_field_key': q_key,
                            'fb_field_label': q_label,
                            'odoo_field': odoo_target,
                        })

            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Success',
                    'message': f"Fetched {len(forms_data)} forms from Facebook Page '{self.name}'.",
                    'type': 'success',
                    'sticky': False,
                }
            }
        except Exception as e:
            _logger.exception("Error fetching forms from Meta for page %s: %s", self.page_id, e)
            raise UserError(f"Could not connect to Meta: {e}")

    def action_subscribe_webhook(self):
        """Subscribe this page to Meta leadgen webhook events."""
        self.ensure_one()
        token = self._get_token()
        url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{self.page_id}/subscribed_apps"
        payload = {
            'subscribed_fields': 'leadgen',
            'access_token': token,
        }
        try:
            response = requests.post(url, data=payload, timeout=15)
            res_data = response.json()
            if response.status_code == 200 and res_data.get('success'):
                return {
                    'type': 'ir.actions.client',
                    'tag': 'display_notification',
                    'params': {
                        'title': 'Subscribed',
                        'message': f"Page '{self.name}' successfully subscribed to Meta leadgen webhooks!",
                        'type': 'success',
                        'sticky': False,
                    }
                }
            err_msg = res_data.get('error', {}).get('message', response.text)
            raise UserError(f"Subscription failed: {err_msg}")
        except Exception as e:
            _logger.exception("Error subscribing page %s to webhooks: %s", self.page_id, e)
            raise UserError(f"Subscription error: {e}")
