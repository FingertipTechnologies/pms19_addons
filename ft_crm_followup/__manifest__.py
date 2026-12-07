{
    'name': 'FT CRM Automated Customer Follow-up',
    # 19.0.1.0.0 first release: automatic WhatsApp + e-mail follow-up of
    #   accounts (daily for opportunities in the active pipeline stages,
    #   weekly for cold / nurture / lost opportunities and Working / Customer
    #   accounts) from the salesperson's own WhatsApp number and e-mail, a
    #   content library that is never sent twice to the same account, a DND
    #   switch on the account, a completed "Message" / "Mail" activity per
    #   send and a monthly call activity for the account owner.
    # 19.0.1.0.1 account form: DND toggle at the top, fields balanced over the
    #   two columns; "Run Follow-up Now" button on the Content and Log lists.
    # 19.0.1.1.0 marketing content library: category (Odoo / Salesforce /
    #   Custom customers), approval, Available From; content matched to the
    #   account by opportunity Technology; Queued / Sent / Failed / Skipped
    #   log with reasons, controlled retry, WhatsApp switch (off by default).
    # 19.0.1.4.0 content matched automatically on Technology, Industry, Channel
    #   and Account Status; Specific Date content; customers every Wednesday;
    #   WhatsApp media with the Body as caption (no template); Messaging
    #   Notebook menu.
    'version': '19.0.1.5.0',
    'summary': 'Automatic WhatsApp + e-mail follow-up and monthly call tasks for CRM accounts',
    'category': 'Sales/CRM',
    'author': 'Fingertip',
    'license': 'LGPL-3',
    'depends': [
        'crm',
        'mail',
        'bt_contact_customization',
        'bt_crm_customization',
        'activity_dashboard_mngmnt',
        'mail_gateway_whatsapp',
        'ft_message_tracking',
    ],
    'data': [
        'security/followup_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'views/followup_views.xml',
        'views/inherited_views.xml',
        'views/res_config_settings_views.xml',
    ],
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': False,
}
