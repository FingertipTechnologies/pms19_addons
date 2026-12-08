# -*- coding: utf-8 -*-
{
    'name': 'FT Meta Lead Ads & Conversions API',
    'version': '19.0.1.0.0',
    'category': 'Sales/CRM',
    'summary': 'Connect Meta Events Manager and Lead Ads directly to Odoo CRM with Conversions API tracking.',
    'description': """
Meta Lead Ads & Conversions API
======================================================
Direct native integration between Meta Ads and Odoo CRM without third-party middleware.

Key Features:
-------------
* **Inbound (Lead Gen)**: Instantly receive Facebook & Instagram ad form submissions directly as Leads into Odoo CRM.
* **Form & Field Mapping**: Map form questions to Odoo fields (Contact Name, Email, Mobile, Company, Business Challenge, etc.).
* **Outbound (Conversions API)**: Transmit conversion signals (e.g., Qualified or Won deals) back to Meta Events Manager to optimize ad spend.
* **Duplicate Protection**: Validates unique Meta Lead IDs before record creation.
* **Fallback Polling Cron**: Periodically backfills leads from Meta Graph API in case of webhook interruption.
* **Audit Logs**: Full logging of inbound webhooks and outbound conversion signals.
""",
    'author': 'Fingertip',
    'license': 'LGPL-3',
    'depends': [
        'base',
        'mail',
        'crm',
        'bt_crm_customization',
    ],
    'external_dependencies': {
        'python': ['requests'],
    },
    'data': [
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'views/res_config_settings_views.xml',
        'views/meta_page_views.xml',
        'views/meta_form_views.xml',
        'views/meta_log_views.xml',
        'views/crm_lead_views.xml',
        'views/meta_menus.xml',
    ],
    'installable': True,
    'application': False,
}
