# -*- coding: utf-8 -*-
from odoo import api, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    meta_app_id = fields.Char(
        string='Meta App ID',
        config_parameter='ft_meta_crm.app_id',
        help="App ID from Meta for Developers (developers.facebook.com).",
    )
    meta_app_secret = fields.Char(
        string='Meta App Secret',
        config_parameter='ft_meta_crm.app_secret',
        help="App Secret used to verify HMAC-SHA256 signatures on incoming webhooks.",
    )
    meta_verify_token = fields.Char(
        string='Webhook Verify Token',
        config_parameter='ft_meta_crm.verify_token',
        default='meta_crm_verify_token_change_me',
        help="Custom verification token used during Meta webhook registration handshake.",
    )
    meta_access_token = fields.Char(
        string='Permanent Access Token',
        config_parameter='ft_meta_crm.access_token',
        help="Permanent System User or Page Access Token with leads_retrieval and pages_manage_ads permissions.",
    )
    meta_dataset_id = fields.Char(
        string='Meta Dataset / Pixel ID (Conversions API)',
        config_parameter='ft_meta_crm.dataset_id',
        help="Dataset ID in Meta Events Manager for sending CRM conversion signals.",
    )
    meta_default_team_id = fields.Many2one(
        'crm.team',
        string='Default Sales Team',
        help="Manual Sales Team assigned to incoming Meta leads.",
    )
    meta_default_user_id = fields.Many2one(
        'res.users',
        string='Default Owner / Salesperson',
        help="Owner assigned to incoming Meta leads (optional).",
    )
    meta_default_type = fields.Selection(
        [('lead', 'Lead'), ('opportunity', 'Opportunity')],
        string='Default Record Type',
        default='lead',
        config_parameter='ft_meta_crm.default_type',
        required=True,
        help="Whether incoming Meta submissions create a raw Lead or direct Pipeline Opportunity.",
    )
    meta_webhook_url = fields.Char(
        string='Webhook Callback URL',
        compute='_compute_meta_webhook_url',
        readonly=True,
        help="Copy this URL into Meta App Webhooks (Page > leadgen).",
    )

    # Rate limiting, backoff & auto-disable settings
    meta_max_consecutive_failures = fields.Integer(
        string='Max Failures Before Auto-Disable',
        config_parameter='ft_meta_crm.max_consecutive_failures',
        default=5,
        help="Auto-disables form sync and alerts administrators after N consecutive failures.",
    )
    meta_backoff_base_minutes = fields.Integer(
        string='Base Backoff Interval (Minutes)',
        config_parameter='ft_meta_crm.backoff_base_minutes',
        default=15,
        help="Initial backoff delay in minutes on sync failure. Doubles on each successive failure.",
    )

    def _compute_meta_webhook_url(self):
        base_url = self.env['ir.config_parameter'].sudo().get_param('web.base.url', '')
        current_db = self.env.cr.dbname
        webhook_path = f'/api/meta/webhook?db={current_db}'
        for record in self:
            record.meta_webhook_url = f"{base_url.rstrip('/')}{webhook_path}"

    @api.model
    def get_values(self):
        res = super(ResConfigSettings, self).get_values()
        params = self.env['ir.config_parameter'].sudo()

        team_id = params.get_param('ft_meta_crm.default_team_id')
        user_id = params.get_param('ft_meta_crm.default_user_id')

        res.update(
            meta_default_team_id=int(team_id) if team_id and team_id.isdigit() else False,
            meta_default_user_id=int(user_id) if user_id and user_id.isdigit() else False,
        )
        return res

    def set_values(self):
        super(ResConfigSettings, self).set_values()
        params = self.env['ir.config_parameter'].sudo()
        params.set_param('ft_meta_crm.default_team_id', self.meta_default_team_id.id if self.meta_default_team_id else '')
        params.set_param('ft_meta_crm.default_user_id', self.meta_default_user_id.id if self.meta_default_user_id else '')
