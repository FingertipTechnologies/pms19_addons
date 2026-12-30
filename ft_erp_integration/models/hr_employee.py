from odoo import _, api, fields, models
from odoo.exceptions import UserError

# What the ERP is sent; a change of one of these queues the employee again.
SHARED = ('name', 'ft_employee_code', 'company_id', 'work_email', 'date_of_joining', 'department_id', 'parent_id')
# Details with the same meaning on both sides: {ERP key: PMS fields, the first filled one is sent}.
DETAILS = {
    **{name: (name,) for name in (
        'job_title', 'mobile_phone', 'work_phone', 'legal_name', 'employee_type', 'birthday', 'place_of_birth', 'sex', 'marital',
        'spouse_complete_name', 'spouse_birthdate', 'children', 'private_street2', 'emergency_contact', 'identification_id',
        'ssnid', 'passport_id', 'passport_expiration_date', 'permit_no', 'visa_no', 'visa_expire',
        'work_permit_expiration_date', 'certificate', 'study_field', 'study_school', 'private_car_plate',
        'distance_home_work', 'distance_home_work_unit', 'father_name')},
    'private_street': ('present_address', 'private_street'), 'private_city': ('present_district', 'private_city'),
    'private_zip': ('present_pin_code', 'private_zip'), 'private_phone': ('present_mobile', 'private_phone'),
    'private_email': ('present_email', 'private_email'), 'emergency_phone': ('emergency_contact_no', 'emergency_phone'),
    'pan': ('pan_no',), 'uan': ('uan_pf_no',), 'aadhar': ('aadhar_no',),
    'bank_account': ('bank_account_number',), 'bank_ifsc': ('bank_ifsc',), 'bank_name': ('bank_name',),
}
RELATED = ('job_id', 'coach_id', 'work_location_id', 'country_id', 'country_of_birth', 'present_state', 'private_state_id',
           'private_country_id')
SHARED += RELATED + tuple({name for names in DETAILS.values() for name in names})
HR = 'hr.group_hr_user'


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    ft_employee_code = fields.Char(string='Employee Code', copy=False, tracking=True, groups=HR)
    ft_erp_status = fields.Selection([
        ('pending_sync', 'Pending Sync'), ('pending_hr', 'Pending HR Setup'), ('ready', 'Ready')],
        string='ERP Status', copy=False, readonly=True, tracking=True, groups=HR)
    ft_erp_queued = fields.Boolean(copy=False, readonly=True, groups=HR)
    ft_erp_error = fields.Char(string='ERP Message', copy=False, readonly=True, groups=HR)
    ft_erp_employee_id = fields.Integer(string='ERP Record ID', copy=False, readonly=True, groups=HR)

    _ft_employee_code_unique = models.Constraint('UNIQUE(company_id, ft_employee_code)', 'This employee code is already used.')

    @api.model_create_multi
    def create(self, vals_list):
        employees = super().create(vals_list)
        employees._ft_queue_erp()
        return employees

    def write(self, vals):
        res = super().write(vals)
        touched = set(vals) & set(SHARED)
        if touched:
            # employees from before this module enter the sync with their code
            self.filtered(lambda e: e.sudo().ft_erp_status or 'ft_employee_code' in touched)._ft_queue_erp()
        return res

    def _ft_queue_erp(self):
        for employee in self.sudo():
            employee.write({
                'ft_erp_queued': True, 'ft_erp_status': employee.ft_erp_status if employee.ft_erp_employee_id else 'pending_sync',
                'ft_erp_error': False if employee.ft_employee_code else _('Enter the employee code to send this employee to the ERP.')})

    def action_ft_sync_erp(self):
        if not self.env.user.has_group(HR):
            raise UserError(_('Only HR sends employees to the ERP.'))
        without = self.sudo().filtered(lambda e: not e.ft_employee_code)
        without._ft_link_erp()  # known in the ERP: take its code, send nothing
        others = self - without
        others._ft_queue_erp()
        others._ft_send_erp()

    def _ft_link_erp(self):
        """Take the code and HR status of employees the ERP already has,
        matched on work email (or on the code). The ERP only notes the record ID,
        and the joining date if it has none. Returns the employees linked."""
        linked = self.sudo().browse()
        for company, group in self.sudo().grouped('company_id').items():
            by_id = {employee.id: employee for employee in group}
            data = self.env['ft.erp.client']._call('employee_lookup', {'company': company.name, 'employees': [{
                'key': e.id, 'code': e.ft_employee_code or '', 'email': e.work_email or '', 'name': e.name,
                'pms_employee_id': e.id, 'joining_date': str(e.date_of_joining or '')} for e in group]})
            for row in data['employees']:
                employee, code = by_id[row['key']], row['employee_code']
                if code and not employee.ft_employee_code:
                    taken = self.sudo().with_context(active_test=False).search([
                        ('company_id', '=', company.id), ('ft_employee_code', '=', code)], limit=1)
                    if taken:
                        employee.ft_erp_error = _('ERP code %(code)s is already on %(name)s.', code=code, name=taken.name)
                        continue
                    employee.ft_employee_code = code
                    employee.ft_erp_queued = False
                if code:
                    vals = {'ft_erp_employee_id': row['erp_employee_id'], 'ft_erp_status': row['hr_status'], 'ft_erp_error': False}
                    employee.write({k: v for k, v in vals.items() if employee[k] != v})
                    linked |= employee
                elif not employee.ft_employee_code:
                    employee.ft_erp_error = _(
                        'The ERP has %(code)s with this name but another work email. If it is the same person, enter that code.',
                        code=row['suggestion']) if row['suggestion'] else _(
                        'Not found in the ERP by work email. Correct the email, or enter a code for a new employee.')
        return linked

    def _ft_notify(self, message):
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'message': message, 'type': 'info', 'sticky': True, 'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    def action_ft_get_codes(self):
        """List action: the codes of the selected employees, from the ERP."""
        if not self.env.user.has_group(HR):
            raise UserError(_('Only HR gets employee codes.'))
        without = self.sudo().filtered(lambda e: not e.ft_employee_code)
        linked = without._ft_link_erp() if without else without
        # those with a code: only exchange the record IDs
        coded = (self.sudo() - without).filtered(lambda e: not e.ft_erp_error and not e.ft_erp_queued)
        if coded:
            coded._ft_link_erp()
        return self._ft_notify(_('%(linked)s codes received, %(had)s already had one, %(missing)s not found (see ERP Message).',
                                 linked=len(linked), had=len(self - without), missing=len(without - linked)))

    def action_ft_sync_all(self):
        """List action: send the selected employees to the ERP, in the background."""
        if not self.env.user.has_group(HR):
            raise UserError(_('Only HR sends employees to the ERP.'))
        ready = self.sudo().filtered('ft_employee_code')
        ready._ft_queue_erp()
        self.env.ref('ft_erp_integration.cron_employee')._trigger()
        return self._ft_notify(_('%(ready)s employees will be sent in a few minutes. %(missing)s have no code yet.',
                                 ready=len(ready), missing=len(self - ready)))

    def _ft_erp_details(self):
        self.ensure_one()
        details = {}
        for key, names in DETAILS.items():
            value = next((self[name] for name in names if self[name]), '')
            details[key] = value if isinstance(value, int) else str(value)
        state = self.present_state or self.private_state_id
        details.update({
            'job': self.job_id.name or '', 'coach_code': self.coach_id.ft_employee_code or '',
            'work_location': self.work_location_id.name or '', 'nationality': self.country_id.code or '',
            'country_of_birth': self.country_of_birth.code or '', 'private_state': state.code or '',
            'private_country': (state.country_id or self.private_country_id).code or ''})
        return details

    def _ft_send_erp(self):
        for employee in self.sudo():
            if not employee.ft_employee_code:
                continue
            payload = {
                **self.env['ft.erp.client']._identity(employee),
                'pms_employee_id': employee.id, 'name': employee.name, 'work_email': employee.work_email or '',
                'joining_date': str(employee.date_of_joining or ''),
                'department': employee.department_id.name or '', 'manager_code': employee.parent_id.ft_employee_code or '',
                'details': employee._ft_erp_details(),
            }
            try:
                result = self.env['ft.erp.client']._call('employee_upsert', payload)
            except UserError as exc:
                employee.ft_erp_error = str(exc)
                continue
            if result.get('skipped'):
                employee.message_post(body=_('Not accepted by the ERP (invalid, or used by another employee): %s', ', '.join(result['skipped'])))
            employee.write({
                'ft_erp_queued': False, 'ft_erp_employee_id': result['erp_employee_id'], 'ft_erp_status': result['hr_status'],
                'ft_erp_error': _('The manager is not in the ERP yet; sent again automatically.') if result.get('manager_missing') else False})

    @api.model
    def _cron_ft_erp(self):
        # Pending Sync, Pending HR Setup, and those whose manager came later.
        # Pending HR Setup only asks: ERP data is not overwritten while waiting.
        coded = [('ft_employee_code', '!=', False)]
        self.sudo().search(coded + ['|', ('ft_erp_queued', '=', True), ('ft_erp_error', '!=', False)])._ft_send_erp()
        waiting = self.sudo().search(coded + [('ft_erp_queued', '=', False), ('ft_erp_status', '=', 'pending_hr')])
        try:
            if waiting:
                waiting._ft_link_erp()
        except UserError:
            pass  # next run
