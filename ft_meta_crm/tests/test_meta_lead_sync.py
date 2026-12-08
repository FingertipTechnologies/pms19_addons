# -*- coding: utf-8 -*-
from unittest.mock import patch, MagicMock
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMetaLeadSync(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.params = cls.env['ir.config_parameter'].sudo()
        cls.params.set_param('ft_meta_crm.verify_token', 'test_secret_token_123')
        cls.params.set_param('ft_meta_crm.access_token', 'EAABtesttokenxyz')
        cls.params.set_param('ft_meta_crm.dataset_id', '9876543210123')
        cls.params.set_param('ft_meta_crm.default_type', 'lead')

        # Test Sales Team
        cls.sales_team = cls.env['crm.team'].create({'name': 'Inbound Marketing Team'})
        cls.params.set_param('ft_meta_crm.default_team_id', str(cls.sales_team.id))

        # Test Page and Form
        cls.page = cls.env['meta.page'].create({
            'name': 'Fingertip Official Page',
            'page_id': '10987654321',
        })
        cls.form = cls.env['meta.form'].create({
            'name': 'Demo Signups Form',
            'form_id': '5544332211',
            'page_id': cls.page.id,
        })

        # Field mappings
        cls.env['meta.form.mapping'].create([
            {
                'form_id': cls.form.id,
                'fb_field_key': 'full_name',
                'fb_field_label': 'Full Name',
                'odoo_field': 'contact_name',
            },
            {
                'form_id': cls.form.id,
                'fb_field_key': 'email',
                'fb_field_label': 'Email Address',
                'odoo_field': 'email_from',
            },
            {
                'form_id': cls.form.id,
                'fb_field_key': 'phone_number',
                'fb_field_label': 'Phone Number',
                'odoo_field': 'mobile',
            },
            {
                'form_id': cls.form.id,
                'fb_field_key': 'company_name',
                'fb_field_label': 'Company',
                'odoo_field': 'partner_name',
            },
            {
                'form_id': cls.form.id,
                'fb_field_key': 'biggest_challenge',
                'fb_field_label': 'Challenge',
                'odoo_field': 'business_challenge',
            },
        ])

    def test_01_lead_ingestion_and_field_mapping(self):
        """Verify incoming lead dict creates a crm.lead with all mapped fields."""
        lead_dict = {
            'id': 'lead_meta_999901',
            'created_time': '2026-10-26T06:00:00+0000',
            'campaign_name': 'October Lead Gen Campaign',
            'field_data': [
                {'name': 'full_name', 'values': ['Jane Smith']},
                {'name': 'email', 'values': ['jane.smith@example.com']},
                {'name': 'phone_number', 'values': ['+1 555-0199']},
                {'name': 'company_name', 'values': ['Smith Logistics Inc']},
                {'name': 'biggest_challenge', 'values': ['Manual CRM data entry is slow']},
            ],
        }

        lead = self.form.process_lead_data(lead_dict)
        self.assertTrue(lead, "CRM Lead should be successfully created")
        self.assertEqual(lead.type, 'lead', "Should be created as Lead as requested")
        self.assertEqual(lead.meta_lead_id, 'lead_meta_999901')
        self.assertEqual(lead.contact_name, 'Jane Smith')
        self.assertEqual(lead.email_from, 'jane.smith@example.com')
        self.assertEqual(lead.mobile, '+1 555-0199')
        self.assertEqual(lead.partner_name, 'Smith Logistics Inc')
        self.assertEqual(lead.business_challenge, 'Manual CRM data entry is slow')
        self.assertEqual(lead.lead_source, 'meta')
        self.assertEqual(lead.team_id, self.sales_team)
        self.assertIn('[Meta] Jane Smith', lead.name)

        # Audit log verification
        log = self.env['meta.log'].search([('leadgen_id', '=', 'lead_meta_999901')], limit=1)
        self.assertTrue(log, "Audit log record should exist")
        self.assertEqual(log.status, 'success')
        self.assertEqual(log.direction, 'inbound')

    def test_02_duplicate_prevention(self):
        """Verify that sending the same leadgen_id a second time does not create a duplicate."""
        lead_dict = {
            'id': 'lead_meta_duplicate_test',
            'field_data': [
                {'name': 'full_name', 'values': ['John Duplicate']},
                {'name': 'email', 'values': ['john@duplicate.com']},
            ],
        }

        lead1 = self.form.process_lead_data(lead_dict)
        self.assertTrue(lead1)

        lead2 = self.form.process_lead_data(lead_dict)
        self.assertFalse(lead2, "Second attempt with same leadgen_id must be skipped")

        count = self.env['crm.lead'].search_count([('meta_lead_id', '=', 'lead_meta_duplicate_test')])
        self.assertEqual(count, 1, "Only 1 record should exist in CRM")

    @patch('requests.post')
    def test_03_outbound_capi_conversion_event(self, mock_post):
        """Verify that moving a Meta lead to Qualified or Won sends CAPI event."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {'events_received': 1}
        mock_response.text = '{"events_received": 1}'
        mock_post.return_value = mock_response

        # Create a lead with meta_lead_id
        lead = self.env['crm.lead'].create({
            'name': 'Test Lead for CAPI',
            'type': 'opportunity',
            'meta_lead_id': 'meta_capi_lead_123',
            'email_from': 'prospect@business.com',
            'mobile': '+15551234567',
            'lead_source': 'meta',
        })

        success = lead._send_meta_conversion_event(event_name='QualifiedLead')
        self.assertTrue(success)
        self.assertTrue(mock_post.called)

        # Check payload
        called_args, called_kwargs = mock_post.call_args
        payload = called_kwargs.get('json', {})
        events = payload.get('data', [])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['event_name'], 'QualifiedLead')
        user_data = events[0]['user_data']
        self.assertIn('em', user_data, "Hashed email must be included")
        self.assertIn('ph', user_data, "Hashed phone must be included")
        self.assertEqual(user_data.get('lead_id'), 'meta_capi_lead_123')

    def test_04_error_log_deduplication(self):
        """Verify that identical error messages update occurrence count instead of bloating the DB."""
        MetaLog = self.env['meta.log'].sudo()
        error_msg = "Meta Graph API error (400): (#3) Apps in dev mode should only access leads from App special roles"

        # Log the same error 5 times
        for _ in range(5):
            MetaLog.log_error(
                name="Inbound Fetch Error for Lead #123456",
                direction='inbound',
                error_message=error_msg,
                leadgen_id='123456',
                meta_form_id=self.form.id,
                deduplicate=True,
            )

        logs = MetaLog.search([('leadgen_id', '=', '123456'), ('direction', '=', 'inbound')])
        self.assertEqual(len(logs), 1, "Only 1 log record should exist due to deduplication")
        self.assertEqual(logs.occurrence_count, 5, "Occurrence count should be 5")
        self.assertIn("5 occurrences", logs.name)

    @patch('requests.get')
    def test_05_exponential_backoff_and_auto_disable(self, mock_get):
        """Verify that consecutive failures trigger backoff and auto-disable after threshold."""
        # Set failure threshold to 3
        self.params.set_param('ft_meta_crm.max_consecutive_failures', '3')
        self.params.set_param('ft_meta_crm.backoff_base_minutes', '10')

        # Mock failure response from Meta
        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.json.return_value = {'error': {'message': 'OAuthException: Session has expired'}}
        mock_resp.text = '{"error": {"message": "OAuthException: Session has expired"}}'
        mock_get.return_value = mock_resp

        # Failure 1
        with self.assertRaises(Exception):
            self.form.action_fetch_leads()
        self.assertEqual(self.form.consecutive_failures, 1)
        self.assertEqual(self.form.sync_status, 'backoff')
        self.assertFalse(self.form.sync_auto_disabled)
        self.assertTrue(self.form.next_sync_earliest)

        # Failure 2
        with self.assertRaises(Exception):
            self.form.action_fetch_leads()
        self.assertEqual(self.form.consecutive_failures, 2)
        self.assertEqual(self.form.sync_status, 'backoff')
        self.assertFalse(self.form.sync_auto_disabled)

        # Failure 3 -> should hit threshold and auto-disable
        with self.assertRaises(Exception):
            self.form.action_fetch_leads()
        self.assertEqual(self.form.consecutive_failures, 3)
        self.assertEqual(self.form.sync_status, 'disabled')
        self.assertTrue(self.form.sync_auto_disabled)

        # Verify an activity was scheduled on the form for admins
        activities = self.env['mail.activity'].search([
            ('res_model', '=', 'meta.form'),
            ('res_id', '=', self.form.id),
        ])
        self.assertTrue(len(activities) >= 1, "An activity should be scheduled for admin alerting")

    def test_06_manual_reset_sync_status(self):
        """Verify action_reset_sync_status clears backoff and auto-disable state."""
        self.form.write({
            'consecutive_failures': 8,
            'sync_status': 'disabled',
            'sync_auto_disabled': True,
            'last_error_message': 'Fatal API Error',
        })

        self.form.action_reset_sync_status()
        self.assertEqual(self.form.consecutive_failures, 0)
        self.assertEqual(self.form.sync_status, 'healthy')
        self.assertFalse(self.form.sync_auto_disabled)
        self.assertFalse(self.form.next_sync_earliest)
        self.assertFalse(self.form.last_error_message)

