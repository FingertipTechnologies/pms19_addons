# -*- coding: utf-8 -*-
import hashlib
from datetime import timedelta
from odoo import api, fields, models


class MetaLog(models.Model):
    _name = 'meta.log'
    _description = 'Meta Lead & Conversion Sync Log'
    _order = 'last_seen desc, create_date desc'

    name = fields.Char(string='Summary', required=True)
    direction = fields.Selection(
        [
            ('inbound', 'Inbound (Lead Generation)'),
            ('outbound', 'Outbound (Conversions API)'),
        ],
        string='Direction',
        required=True,
    )
    status = fields.Selection(
        [
            ('success', 'Success'),
            ('failed', 'Failed'),
        ],
        string='Status',
        required=True,
        default='success',
    )
    leadgen_id = fields.Char(string='Meta Lead ID', index=True)
    meta_form_id = fields.Many2one('meta.form', string='Meta Form', ondelete='set null')
    crm_lead_id = fields.Many2one('crm.lead', string='CRM Lead / Opportunity', ondelete='set null')
    request_data = fields.Text(string='Request Payload')
    response_data = fields.Text(string='Response Payload')
    error_message = fields.Text(string='Error Details')

    # Deduplication and rate protection fields
    error_hash = fields.Char(string='Error Fingerprint', index=True)
    occurrence_count = fields.Integer(string='Occurrences', default=1)
    last_seen = fields.Datetime(string='Last Occurrence', default=fields.Datetime.now)

    @api.model
    def log_error(self, name, direction, error_message, leadgen_id=None, meta_form_id=None,
                  crm_lead_id=None, request_data=None, response_data=None, deduplicate=True):
        """Log an error event with fingerprint-based deduplication to prevent DB bloat."""
        clean_err = (error_message or '').strip()
        fingerprint_source = f"{direction}|{leadgen_id or ''}|{meta_form_id or ''}|{clean_err[:300]}"
        error_hash = hashlib.md5(fingerprint_source.encode('utf-8')).hexdigest()

        if deduplicate:
            # Check for existing failure log with the same fingerprint in the last 24 hours
            since_time = fields.Datetime.now() - timedelta(hours=24)
            existing_log = self.sudo().search([
                ('status', '=', 'failed'),
                ('error_hash', '=', error_hash),
                ('last_seen', '>=', since_time),
            ], order='last_seen desc', limit=1)

            if existing_log:
                existing_log.write({
                    'occurrence_count': existing_log.occurrence_count + 1,
                    'last_seen': fields.Datetime.now(),
                    'response_data': response_data or existing_log.response_data,
                    'name': f"{name} ({existing_log.occurrence_count + 1} occurrences)",
                })
                return existing_log

        # Otherwise create a fresh log entry
        vals = {
            'name': name,
            'direction': direction,
            'status': 'failed',
            'leadgen_id': str(leadgen_id) if leadgen_id else False,
            'meta_form_id': meta_form_id,
            'crm_lead_id': crm_lead_id,
            'request_data': request_data,
            'response_data': response_data,
            'error_message': error_message,
            'error_hash': error_hash,
            'occurrence_count': 1,
            'last_seen': fields.Datetime.now(),
        }
        return self.sudo().create(vals)
