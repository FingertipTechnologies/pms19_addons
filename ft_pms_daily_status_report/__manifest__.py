{
    'name': 'FT PMS Daily Status Report',
    # 19.0.1.0.0 first release: one consolidated e-mail per Project Manager /
    #   Technical Lead every day with the Implementation stage figures
    #   (ft_project_stage_report) and the AMC task overdue table
    #   (ft_amc_overdue_dashboard) of their projects. Adds
    #   project.project.technical_lead_id, the send-hour / sender / Excel
    #   row-limit settings on res.company, a send log with a dedupe per
    #   (recipient, day) and a "Send now" wizard.
    # 19.0.2.0.0: the single e-mail is split by report type (PMS Daily Email
    #   Previews): "Implementation Project Insights" (stages + Next Target
    #   Date, project hours, open tickets) to each Project Manager and
    #   "Support Project Insights" (six-month utilisation, open AMC tasks)
    #   to the PMs / Technical Leads of AMC projects. One generic template;
    #   the log is unique per (recipient, day, report type).
    # 19.0.3.0.0: six broadcast e-mails added (Development Team, Quality
    #   Assurance, Sales, Trainee Performance, Marketing, Resource Plan) and
    #   the "Daily Insight E-mails: Management" group for their management
    #   recipients.
    # 19.0.4.0.0: ONE consolidated e-mail per report and day (all projects /
    #   employees, never filtered by recipient). Recipients are configured
    #   per report in "Daily E-mail Recipients" (To users, CC job roles, CC
    #   users). Task Type and Task Status are captured on every time entry
    #   and drive the hours classification. New "Timesheet Report" e-mail;
    #   TL / PM activity tables; QA activity by person and project; resource
    #   plan split into developers (User Stories) and QA (QA Activities);
    #   every AMC project listed in the support utilisation.
    # 19.0.4.4.0 implementation ordered by PM then overdue days, project hours
    #   and developers by Bug fix %; ticket age for AMC tickets; full sales
    #   amounts (no lakh); timesheet shows the last 15 working days.
    # 19.0.4.5.0 rounded, tighter tables; whole percentages; 30-day window;
    #   per-person yellow totals in the Development tables.
    # 19.0.4.6.0 QA activity by person + six-month tables split (test cases /
    #   bugs); closed projects in Development, QA and Support; Support
    #   overview table, ticket overdue days and AMC QA tables; sales tables by
    #   executive with totals; marketing last 30 days; trainee work since the
    #   start; resource plan per week Working Days, W labels, AMC /
    #   Implementation split; timesheet split into submitted / approved /
    #   approved by PM with two decimals.
    'version': '19.0.4.12.0',
    'summary': 'Daily insight e-mails: Implementation, Support, Development, '
               'QA, Sales, Trainee, Marketing and Resource Plan',
    'category': 'Project',
    'author': 'Fingertip',
    'license': 'LGPL-3',
    'depends': [
        'web',
        'project',
        'mail',
        'hr_timesheet',
        'bt_project_customization',
        'ft_task_hours_tracker',
        'ft_helpdesk_core',
        'hr',
        'hr_employee_details',
        'crm',
        'bt_crm_customization',
        'qa_testapp',
        'ft_training',
        'ft_sprint_management',
        'ft_pms_planning_workflow',
        'ft_project_stage_report',
        'ft_amc_overdue_dashboard',
    ],
    'external_dependencies': {'python': ['pytz']},
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'data/email_templates.xml',
        'views/project_project_views.xml',
        'views/daily_report_log_views.xml',
        'views/daily_report_config_views.xml',
        'wizard/daily_report_wizard_views.xml',
        'views/res_config_settings_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'ft_pms_daily_status_report/static/src/digest/daily_digest_overlay.scss',
            'ft_pms_daily_status_report/static/src/digest/daily_digest_service.js',
            'ft_pms_daily_status_report/static/src/digest/daily_digest_overlay.js',
            'ft_pms_daily_status_report/static/src/digest/daily_digest_overlay.xml',
        ],
    },
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': False,
}
