# -*- coding: utf-8 -*-
import hashlib
import json
import logging
import time
import requests
from odoo import api, fields, models

_logger = logging.getLogger(__name__)

GRAPH_API_VERSION = 'v21.0'


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    meta_lead_id = fields.Char(
        string='Meta Lead ID',
        index=True,
        readonly=True,
        copy=False,
        help="Unique ID of the lead generation submission from Meta (Facebook/Instagram).",
    )
    meta_page_id = fields.Many2one(
        'meta.page',
        string='Meta Facebook Page',
        readonly=True,
        ondelete='set null',
    )
    meta_form_id = fields.Many2one(
        'meta.form',
        string='Meta Lead Form',
        readonly=True,
        ondelete='set null',
    )
    meta_raw_data = fields.Text(
        string='Meta Raw Form Data',
        readonly=True,
        help="Full JSON payload received from Meta Graph API.",
    )
    meta_conversion_sent = fields.Boolean(
        string='CAPI Event Sent',
        readonly=True,
        copy=False,
        help="Flag indicating whether a conversion event has been sent to Meta Events Manager.",
    )

    def write(self, vals):
        # Track previous stages for conversion trigger
        stage_changing = 'stage_id' in vals
        res = super(CrmLead, self).write(vals)

        if stage_changing:
            for lead in self:
                if not lead.meta_lead_id:
                    continue
                stage_name = (lead.stage_id.name or '').strip().lower()

                # Trigger Qualified Lead conversion
                if stage_name in ('qualified', 'estimation') and not lead.meta_conversion_sent:
                    lead._send_meta_conversion_event(
                        event_name='SubmitApplication',
                        custom_data={'status': 'qualified'}
                    )
                # Trigger Purchase / Won conversion
                elif (getattr(lead, 'is_won_stage', False) or stage_name == 'won'):
                    val = lead.revenue if hasattr(lead, 'revenue') and lead.revenue else (lead.expected_revenue or 0.0)
                    lead._send_meta_conversion_event(
                        event_name='Purchase',
                        custom_data={
                            'value': val,
                            'currency': lead.company_currency.name or 'USD',
                            'status': 'won',
                        }
                    )

        return res

    def _send_meta_conversion_event(self, event_name='Lead', custom_data=None):
        """Send an offline conversion event to Meta Conversions API (CAPI)."""
        self.ensure_one()
        params = self.env['ir.config_parameter'].sudo()
        dataset_id = params.get_param('ft_meta_crm.dataset_id')
        access_token = params.get_param('ft_meta_crm.access_token')

        if not dataset_id or not access_token:
            _logger.warning("Meta Dataset ID or Access Token not configured. Skipping CAPI event for lead %s.", self.id)
            return False

        # Prepare normalized and hashed user identifiers according to Meta CAPI specification
        user_data = {}
        if self.email_from:
            clean_email = self.email_from.strip().lower()
            user_data['em'] = [hashlib.sha256(clean_email.encode('utf-8')).hexdigest()]

        phone_num = self.mobile or self.phone
        if phone_num:
            # Strip spaces, hyphens, and parentheses; retain leading + or digits
            clean_phone = ''.join(c for c in phone_num if c.isdigit())
            if clean_phone:
                user_data['ph'] = [hashlib.sha256(clean_phone.encode('utf-8')).hexdigest()]

        if self.meta_lead_id:
            user_data['lead_id'] = int(self.meta_lead_id) if self.meta_lead_id.isdigit() else self.meta_lead_id

        event_payload = {
            'data': [
                {
                    'event_name': event_name,
                    'event_time': int(time.time()),
                    'action_source': 'system_generated',
                    'user_data': user_data,
                    'custom_data': custom_data or {},
                }
            ],
            'access_token': access_token.strip(),
        }

        url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{dataset_id.strip()}/events"
        try:
            resp = requests.post(url, json=event_payload, timeout=10)
            res_json = resp.json()
            is_success = resp.status_code == 200 and 'events_received' in res_json

            if is_success:
                self.env['meta.log'].sudo().create({
                    'name': f"CAPI Event '{event_name}' for Lead #{self.id}",
                    'direction': 'outbound',
                    'status': 'success',
                    'leadgen_id': self.meta_lead_id,
                    'crm_lead_id': self.id,
                    'request_data': json.dumps(event_payload, indent=2),
                    'response_data': resp.text,
                })
                self.sudo().write({'meta_conversion_sent': True})
                _logger.info("Successfully dispatched CAPI event '%s' for Lead ID %s.", event_name, self.id)
            else:
                err_detail = res_json.get('error', {}).get('message', resp.text)
                self.env['meta.log'].sudo().log_error(
                    name=f"CAPI Event '{event_name}' Error for Lead #{self.id}",
                    direction='outbound',
                    error_message=err_detail,
                    leadgen_id=self.meta_lead_id,
                    crm_lead_id=self.id,
                    request_data=json.dumps(event_payload, indent=2),
                    response_data=resp.text,
                    deduplicate=True,
                )
                _logger.warning("CAPI event failed for Lead ID %s: %s", self.id, resp.text)

            return is_success
        except Exception as e:
            _logger.exception("Exception sending CAPI event to Meta for lead %s: %s", self.id, e)
            self.env['meta.log'].sudo().log_error(
                name=f"CAPI Event '{event_name}' Exception for Lead #{self.id}",
                direction='outbound',
                error_message=str(e),
                leadgen_id=self.meta_lead_id,
                crm_lead_id=self.id,
                request_data=json.dumps(event_payload, indent=2),
                deduplicate=True,
            )
            return False

