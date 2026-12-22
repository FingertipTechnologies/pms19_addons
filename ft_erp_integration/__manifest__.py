{
    'name': 'ERP Integration',
    'version': '19.0.1.10.0',
    'category': 'Human Resources',
    'summary': 'Employees and time off with Odoo Enterprise',
    'author': 'Fingertipplus Technologies',
    'license': 'LGPL-3',
    'depends': ['hr', 'hr_holidays', 'hr_employee_details'],
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'data/cron.xml',
        'data/mail_template_leave.xml',
        'views/views.xml',
    ],
    'assets': {
        'web.assets_backend': ['ft_erp_integration/static/src/**/*'],
    },
    'installable': True,
}
