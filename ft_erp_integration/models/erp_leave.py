import base64
import binascii
import uuid

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .erp_client import ErpRefused, ErpUnavailable

STATE = {'confirm': 'pending', 'validate1': 'pending2', 'validate': 'approved', 'refuse': 'refused', 'cancel': 'cancelled'}
HR_OFFICER = 'hr_holidays.group_hr_holidays_user'
INPUT = {'type_id', 'date_from', 'date_to', 'from_period', 'to_period', 'hour_from', 'hour_to', 'reason'}

DOCUMENT_TYPES = ('pdf', 'png', 'jpg', 'jpeg', 'doc', 'docx')
DOCUMENT_MAX = 5
DOCUMENT_MAX_BYTES = 10 * 1024 * 1024  # all together


class ErpLeaveType(models.Model):
    _name = 'ft.erp.leave.type'
    _description = 'ERP Leave Type'

    name = fields.Char(required=True, readonly=True)
    erp_id = fields.Integer(required=True, readonly=True)
    unit = fields.Selection([('day', 'Days'), ('half_day', 'Half Days'), ('hour', 'Hours')], readonly=True)

    _erp_unique = models.Constraint('UNIQUE(erp_id)', 'Leave type already present.')


class ErpHoliday(models.Model):
    _name = 'ft.erp.holiday'
    _description = 'Public Holiday (ERP)'
    _order = 'date_from, id'

    company_id = fields.Many2one('res.company', required=True, readonly=True, ondelete='cascade', index=True)
    name = fields.Char(required=True, readonly=True)
    date_from = fields.Date(required=True, readonly=True)
    date_to = fields.Date(required=True, readonly=True)


class ErpLeaveBalance(models.Model):
    _name = 'ft.erp.leave.balance'
    _description = 'ERP Leave Balance'
    _order = 'employee_id, type_id'

    employee_id = fields.Many2one('hr.employee', required=True, readonly=True, ondelete='cascade', index=True)
    employee_name = fields.Char(related='employee_id.name', string='Employee', compute_sudo=True)
    type_id = fields.Many2one('ft.erp.leave.type', string='Leave Type', required=True, readonly=True, ondelete='cascade')
    limited = fields.Boolean(readonly=True)
    unit = fields.Char(readonly=True)
    total = fields.Float(string='Entitled', readonly=True)
    balance = fields.Float(readonly=True)
    used = fields.Float(compute='_compute_used')
    taken = fields.Float(readonly=True)  # from the ERP: unlimited types' approved days this calendar year
    pending = fields.Float(string='Pending Requests', readonly=True)
    available = fields.Float(string='Available After Pending', readonly=True)

    @api.depends('limited', 'total', 'balance', 'taken')
    def _compute_used(self):
        for row in self:
            row.used = row.total - row.balance if row.limited else row.taken

    @api.model
    def _refresh(self, employee):
        data = self.env['ft.erp.client']._call('leave_info', self.env['ft.erp.client']._identity(employee))
        Type, me = self.env['ft.erp.leave.type'].sudo(), self.sudo()
        me.search([('employee_id', '=', employee.id)]).unlink()
        for info in data['types']:
            leave_type = Type.search([('erp_id', '=', info['id'])])
            vals = {'name': info['name'], 'unit': info['unit']}
            if leave_type:
                leave_type.write(vals)
            else:
                leave_type = Type.create({**vals, 'erp_id': info['id']})
            me.create({'employee_id': employee.id, 'type_id': leave_type.id, 'limited': info['limited'],
                       'unit': info['balance_unit'], 'total': info['total'], 'balance': info['balance'],
                       'pending': info['pending_days'], 'available': info['available'], 'taken': info.get('used', 0)})
        if 'holidays' in data:
            # the ERP's public holidays of this year and next, for the company
            Holiday = self.env['ft.erp.holiday'].sudo()
            Holiday.search([('company_id', '=', employee.company_id.id)]).unlink()
            Holiday.create([{'company_id': employee.company_id.id, 'name': row['name'],
                             'date_from': row['date_from'], 'date_to': row['date_to']} for row in data['holidays']])

    @api.model
    def action_my_balances(self):
        try:
            self._refresh(self.env.user.employee_id)
        except ErpUnavailable:
            pass  # show the last known balances
        return {'type': 'ir.actions.act_window', 'name': _('My Leave Balances'), 'res_model': self._name, 'view_mode': 'list',
                'domain': [('employee_id', '=', self.env.user.employee_id.id)]}


class ErpLeave(models.Model):
    _name = 'ft.erp.leave'
    _description = 'Leave Request'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _rec_name = 'type_id'

    ref = fields.Char(default=lambda self: str(uuid.uuid4()), required=True, readonly=True, copy=False)
    employee_id = fields.Many2one('hr.employee', required=True, readonly=True, index=True, default=lambda self: self.env.user.employee_id)
    employee_name = fields.Char(related='employee_id.name', string='Employee', compute_sudo=True)
    type_id = fields.Many2one('ft.erp.leave.type', string='Leave Type', required=True)
    unit = fields.Selection(related='type_id.unit')
    date_from = fields.Date(required=True, default=fields.Date.context_today)
    date_to = fields.Date(required=True, default=fields.Date.context_today)
    from_period = fields.Selection([('am', 'Forenoon'), ('pm', 'Afternoon')], string='Starts', default='am', required=True)
    to_period = fields.Selection([('am', 'After Forenoon'), ('pm', 'End of Day')], string='Ends', default='pm', required=True)
    hour_from = fields.Float()
    hour_to = fields.Float()
    reason = fields.Char()
    document_ids = fields.Many2many('ir.attachment', string='Documents', readonly=True, copy=False)
    state = fields.Selection([
        ('draft', 'Draft'), ('queued', 'Waiting for ERP'), ('pending', 'Waiting for Approval'), ('pending2', 'Waiting for HR'),
        ('approved', 'Approved'), ('refused', 'Refused'), ('cancelled', 'Cancelled')],
        default='draft', readonly=True, copy=False, tracking=True)
    erp_note = fields.Char(string='Entered In', readonly=True, copy=False)
    allowed_type_ids = fields.Many2many('ft.erp.leave.type', compute='_compute_balance')
    balance_info = fields.Char(string='Your Balance', compute='_compute_balance')
    waiting_for = fields.Char(compute='_compute_waiting_for')
    amending = fields.Boolean(readonly=True, copy=False)
    duration = fields.Float(string='Duration (ERP)', readonly=True, copy=False)
    duration_unit = fields.Char(string='Unit', readonly=True, copy=False)
    message = fields.Char(string='ERP Message', readonly=True, copy=False)
    can_decide = fields.Boolean(compute='_compute_can_decide')
    is_mine = fields.Boolean(compute='_compute_can_decide')

    _ref_unique = models.Constraint('UNIQUE(ref)', 'Duplicate request.')

    @api.depends_context('uid')
    @api.depends('state', 'employee_id')
    def _compute_can_decide(self):
        for leave in self:
            employee = leave.employee_id.sudo()
            leave.is_mine = employee.user_id == self.env.user
            leave.can_decide = bool(not leave.is_mine and leave._decide_role())

    def _decide_role(self):
        """'manager' or 'hr': as whom this user can decide now, or False.
        One of the two is enough."""
        user, employee = self.env.user, self.employee_id.sudo()
        if self.state not in ('pending', 'pending2'):
            return False
        if user in (employee.parent_id.user_id | employee.leave_manager_id):
            return 'manager'
        if user.has_group(HR_OFFICER):
            return 'hr'
        return False

    @api.depends('state', 'employee_id')
    def _compute_waiting_for(self):
        for leave in self:
            manager = leave.employee_id.sudo().parent_id.name
            leave.waiting_for = leave.state in ('pending', 'pending2') and (
                _('%s or HR', manager) if manager else _('HR'))

    @api.depends('type_id', 'employee_id')
    def _compute_balance(self):
        Balance = self.env['ft.erp.leave.balance'].sudo()
        for leave in self:
            rows = Balance.search([('employee_id', '=', leave.employee_id.id)])
            leave.allowed_type_ids = rows.type_id
            row = rows.filtered(lambda r: r.type_id == leave.type_id)[:1]
            leave.balance_info = False if not row else (
                _('%(available)g %(unit)s available (entitled %(total)g, used %(used)g, pending %(pending)g)',
                  available=row.available, unit=row.unit, total=row.total, used=row.used, pending=row.pending)
                if row.limited else _('No limit'))

    # -- only the request itself is the user's to edit ----------------------
    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            vals_list = [{k: v for k, v in vals.items() if k in INPUT} for vals in vals_list]
            if not self.env.user.employee_id:
                raise UserError(_('Your login is not linked to an employee.'))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            if any(k not in INPUT and not k.startswith(('message_', 'activity_')) for k in vals):
                raise AccessError(_('The ERP decides this value.'))
            if set(vals) & INPUT and any(not leave.is_mine or (leave.state != 'draft' and not leave.amending) for leave in self):
                raise AccessError(_('Only your own draft request can be changed. Use Change on a submitted one.'))
        return super().write(vals)

    def unlink(self):
        if not self.env.su and any(leave.state != 'draft' or leave.amending or not leave.is_mine for leave in self):
            raise UserError(_('Cancel the request instead of deleting it.'))
        return super().unlink()

    def _check_mine(self):
        self.ensure_one()
        if not self.is_mine:
            raise AccessError(_('This is not your request.'))

    # -- ERP ----------------------------------------------------------------
    def _payload(self):
        return {**self.env['ft.erp.client']._identity(self.employee_id), 'ref': self.ref,
                'type_id': self.type_id.erp_id, 'date_from': str(self.date_from), 'date_to': str(self.date_to),
                'from_period': self.from_period, 'to_period': self.to_period,
                'hour_from': self.hour_from, 'hour_to': self.hour_to, 'reason': self.reason or '',
                'documents': [{'name': doc.name, 'data': base64.b64encode(doc.raw or b'').decode()}
                              for doc in self.sudo().document_ids]}

    def _set_documents(self, documents):
        """Keep the documents in `keep`, add those in `new`."""
        self._check_mine()
        current = self.sudo().document_ids
        keep = current.filtered(lambda doc: doc.id in documents.get('keep', []))
        new = []
        for row in documents.get('new', []):
            name = str(row.get('name') or '')[-200:]
            if name.rpartition('.')[2].lower() not in DOCUMENT_TYPES:
                raise UserError(_('%s: attach PDF, JPG, PNG or Word files only.', name))
            try:
                content = base64.b64decode(row.get('data') or '', validate=True)
            except (binascii.Error, TypeError, ValueError):
                content = b''
            if not content:
                raise UserError(_('%s is empty or could not be read.', name))
            new.append({'name': name, 'raw': content, 'res_model': self._name, 'res_id': self.id})
        if len(keep) + len(new) > DOCUMENT_MAX or sum(keep.mapped('file_size')) + sum(len(v['raw']) for v in new) > DOCUMENT_MAX_BYTES:
            raise UserError(_('Attach at most 5 files, 10 MB in all.'))
        added = self.env['ir.attachment'].create(new)
        self.sudo().document_ids = keep | added.sudo()
        (current - keep).unlink()

    def _take(self, data):
        """Show what the ERP confirmed; refresh the balance when it moved."""
        vals = {'state': STATE.get(data['state'], self.state), 'duration': data['duration'], 'duration_unit': data['duration_unit'],
                'message': data.get('reason') or False, 'amending': False}
        self.sudo().write({k: v for k, v in vals.items() if self[k] != v})
        try:
            self.env['ft.erp.leave.balance']._refresh(self.employee_id.sudo())
        except UserError:
            pass  # the cron refreshes it

    # -- Notifications (Inbox + Email) ---------------------------------------
    def _get_team_manager_users(self):
        self.ensure_one()
        employee = self.employee_id.sudo()
        users = employee.parent_id.user_id | employee.leave_manager_id
        return users.sudo().filtered(lambda u: u.active and not u.share)

    def _get_hr_users(self):
        hr_group = self.env.ref(HR_OFFICER, raise_if_not_found=False)
        if not hr_group:
            return self.env['res.users']
        users = self.env['res.users'].sudo().search([
            ('active', '=', True),
            ('share', '=', False),
            ('all_group_ids', 'in', [hr_group.id]),
        ])
        root_user = self.env.ref('base.user_root', raise_if_not_found=False)
        if root_user:
            users -= root_user
        return users

    def _leave_date_summary(self):
        self.ensure_one()
        if self.date_from == self.date_to:
            text = str(self.date_from)
        else:
            text = _('%s to %s', self.date_from, self.date_to)
        if self.unit == 'half_day':
            from_label = dict(self._fields['from_period'].selection).get(self.from_period, '')
            to_label = dict(self._fields['to_period'].selection).get(self.to_period, '')
            text = '%s (%s – %s)' % (text, from_label, to_label)
        elif self.unit == 'hour':
            text = '%s (%02d:%02d – %02d:%02d)' % (
                text,
                int(self.hour_from), round((self.hour_from % 1) * 60),
                int(self.hour_to), round((self.hour_to % 1) * 60),
            )
        return text

    def _notify_get_recipients(self, message, msg_vals=False, **kwargs):
        recipients = super()._notify_get_recipients(
            message, msg_vals=msg_vals, **kwargs
        )
        if self.env.context.get('ft_erp_leave_force_inbox'):
            for data in recipients:
                if data.get('uid') and not data.get('ushare') and data.get('notif') == 'email':
                    data['notif'] = 'inbox'
        return recipients

    def _post_inbox_notification(self, recipients, body):
        self.ensure_one()
        inbox_users = recipients.sudo().filtered(lambda u: u.active and not u.share and u.partner_id)
        if not inbox_users:
            return
        self.with_context(
            ft_erp_leave_force_inbox=True,
            mail_post_autofollow=False,
        ).sudo().message_post(
            body=body,
            author_id=self.env.user.partner_id.id,
            partner_ids=inbox_users.partner_id.ids,
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
            notify_skip_followers=True,
        )

    def _send_leave_email(self, template_xmlid, recipients, ctx=None):
        self.ensure_one()
        template = self.env.ref(template_xmlid, raise_if_not_found=False)
        if not template:
            return
        emails = list(dict.fromkeys(
            u.email_formatted for u in recipients.sudo() if u.active and u.email
        ))
        if not emails:
            return
        tpl = template.sudo().with_context(**(ctx or {}))
        tpl.send_mail(
            self.id,
            force_send=False,
            email_values={
                'email_to': ', '.join(emails),
                'recipient_ids': [],
            },
        )

    def _notify_submitted(self):
        self.ensure_one()
        recipients = (self._get_team_manager_users() | self._get_hr_users()) - self.env.user
        if not recipients:
            return
        body = Markup(
            '<p>Leave request submitted by <b>%s</b>: %s (%s).</p>'
        ) % (
            self.employee_id.name or '',
            self.type_id.name or '',
            self._leave_date_summary(),
        )
        self._post_inbox_notification(recipients, body)
        self._send_leave_email('ft_erp_integration.mail_template_leave_submitted', recipients)

    def _notify_approved(self, role):
        self.ensure_one()
        other_approvers = (
            self._get_hr_users() if role == 'manager' else self._get_team_manager_users()
        ) - self.env.user
        applicant = self.employee_id.sudo().user_id.filtered(lambda u: u.active and not u.share)
        recipients = other_approvers | applicant
        if not recipients:
            return
        role_label = _('Team Manager') if role == 'manager' else _('HR')
        body = Markup(
            '<p>Leave request for <b>%s</b> (%s, %s) has been <b>approved</b> by <b>%s</b> (%s).</p>'
        ) % (
            self.employee_id.name or '',
            self.type_id.name or '',
            self._leave_date_summary(),
            self.env.user.name or '',
            role_label,
        )
        self._post_inbox_notification(recipients, body)
        self._send_leave_email(
            'ft_erp_integration.mail_template_leave_approved',
            recipients,
            ctx={'approver_name': self.env.user.name, 'approver_role': role_label},
        )

    def _notify_refused(self, role, reason=''):
        self.ensure_one()
        other_approvers = (
            self._get_hr_users() if role == 'manager' else self._get_team_manager_users()
        ) - self.env.user
        applicant = self.employee_id.sudo().user_id.filtered(lambda u: u.active and not u.share)
        recipients = other_approvers | applicant
        if not recipients:
            return
        role_label = _('Team Manager') if role == 'manager' else _('HR')
        reason_html = Markup(' Reason: %s.') % reason if reason else Markup('')
        body = Markup(
            '<p>Leave request for <b>%s</b> (%s, %s) has been <b>refused</b> by <b>%s</b> (%s).%s</p>'
        ) % (
            self.employee_id.name or '',
            self.type_id.name or '',
            self._leave_date_summary(),
            self.env.user.name or '',
            role_label,
            reason_html,
        )
        self._post_inbox_notification(recipients, body)
        self._send_leave_email(
            'ft_erp_integration.mail_template_leave_refused',
            recipients,
            ctx={
                'approver_name': self.env.user.name,
                'approver_role': role_label,
                'refusal_reason': reason or '',
            },
        )

    def action_submit(self):
        self._check_mine()
        if self.state != 'draft' and not self.amending:
            raise UserError(_('This request is already submitted.'))
        action = 'leave_amend' if self.amending else 'leave_apply'
        try:
            self._take(self.env['ft.erp.client']._call(action, self._payload()))
        except ErpUnavailable as exc:
            if self.amending:
                raise  # the old request still stands
            # no answer: the reference makes sending it again safe
            self.sudo().write({'state': 'queued', 'message': str(exc)})
        self._notify_submitted()

    def action_amend(self):
        self._check_mine()
        if self.state not in ('pending', 'pending2', 'approved'):
            raise UserError(_('This request cannot be changed.'))
        self.sudo().amending = True

    def action_cancel(self):
        self._check_mine()
        if self.state == 'draft':
            self.sudo().state = 'cancelled'
            return
        if self.state in ('refused', 'cancelled'):
            raise UserError(_('This request is already closed.'))
        payload = {**self.env['ft.erp.client']._identity(self.employee_id), 'ref': self.ref}
        if self.state == 'queued':
            # it may or may not have arrived: settle that first
            self._take(self.env['ft.erp.client']._call('leave_apply', self._payload()))
        self._take(self.env['ft.erp.client']._call('leave_cancel', payload))

    def _decide(self, decision, reason=''):
        self.ensure_one()
        if not self.can_decide:
            raise AccessError(_('You cannot decide on this request.'))
        role = self._decide_role()
        me = self.env.user.employee_id.sudo()
        if role == 'manager':
            approver = self.env['ft.erp.client']._identity(me)['employee_code']
        else:
            approver = me.ft_employee_code or ''
        self._take(self.env['ft.erp.client']._call('leave_decide', {
            **self.env['ft.erp.client']._identity(self.employee_id), 'ref': self.ref,
            'approver_code': approver, 'approver_name': self.env.user.name, 'role': role, 'decision': decision, 'reason': reason}))
        self.sudo().message_post(body=_('%(decision)s by %(user)s.', user=self.env.user.name,
                                        decision=_('Approved') if decision == 'approve' else _('Refused')))
        if decision == 'approve':
            self._notify_approved(role)
        elif decision == 'refuse':
            self._notify_refused(role, reason)

    def action_approve(self):
        self._decide('approve')

    def action_refuse(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Refuse'), 'res_model': 'ft.erp.leave.refuse', 'view_mode': 'form',
                'target': 'new', 'context': {'default_leave_id': self.id}}

    @api.model
    def action_my_leave(self):
        try:
            self._refresh_employee(self.env.user.employee_id)
        except ErpUnavailable:
            pass  # show what is known
        action = self.env['ir.actions.act_window']._for_xml_id('ft_erp_integration.action_erp_leave')
        return {**action, 'domain': [('employee_id', '=', self.env.user.employee_id.id)]}

    # -- the time off page ---------------------------------------------------
    @api.model
    def get_page(self, refresh=True):
        """What the time off page shows to this user."""
        employee = self.env.user.employee_id
        notice = False
        if refresh:
            try:
                self._refresh_employee(employee)
            except UserError as exc:
                notice = str(exc)  # show what is known
        mine = self.search([('employee_id', '=', employee.id)]) if employee else self.browse()
        waiting = self.search([('state', 'in', ('pending', 'pending2')), ('employee_id.user_id', '!=', self.env.uid)], order='date_from, id')
        balances = self.env['ft.erp.leave.balance'].sudo().search([('employee_id', '=', employee.id)]) if employee else []
        manager = employee.sudo().parent_id.name
        team = self._team_employees()
        return {
            'notice': notice,
            'today': str(fields.Date.context_today(self)),
            'approver': _('%s or HR', manager) if manager else _('HR'),
            'types': [{'id': b.type_id.id, 'name': b.type_id.name, 'unit': b.type_id.unit, 'limited': b.limited,
                       'balance_unit': b.unit, 'total': b.total, 'used': b.used, 'pending': b.pending, 'available': b.available}
                      for b in balances],
            'requests': [leave._page_values() for leave in mine.sorted(lambda l: (l.date_from, l.id), reverse=True)],
            'approvals': [leave._page_values() for leave in waiting if leave.can_decide],
            'holidays': [{'id': h.id, 'name': h.name, 'date_from': str(h.date_from), 'date_to': str(h.date_to)}
                         for h in self.env['ft.erp.holiday'].search([('company_id', '=', employee.company_id.id)])] if employee else [],
            'has_team': team is None or bool(team),
        }

    @api.model
    def _team_employees(self):
        """Whose leave this user sees under Team leave: None for HR (everybody);
        for a manager everybody below them, and those they approve leave for."""
        user = self.env.user
        if user.has_group(HR_OFFICER) or user.has_group('hr.group_hr_user'):
            return None
        Employee = self.env['hr.employee'].sudo()
        mine = user.employee_ids
        below = Employee.search([('id', 'child_of', mine.ids)]) - mine if mine else Employee
        return below | Employee.search([('leave_manager_id', '=', user.id)]) - mine

    @api.model
    def get_team_leave(self):
        """Team leave: every request of the team, newest first (the CRM's copy,
        updated from the ERP each night and on every change)."""
        team = self._team_employees()
        domain = [('state', '!=', 'draft'), ('employee_id.user_id', '!=', self.env.uid)]
        if team is not None:
            domain.append(('employee_id', 'in', team.ids))
        leaves = self.sudo().search(domain, order='date_from desc, id desc')
        return [leave._page_values() for leave in leaves]

    def _page_values(self):
        started = self.state == 'approved' and self.date_from <= fields.Date.context_today(self)
        return {
            'id': self.id, 'employee': self.employee_name, 'type_id': self.type_id.id, 'type': self.type_id.name, 'unit': self.unit,
            'date_from': str(self.date_from), 'date_to': str(self.date_to), 'from_period': self.from_period, 'to_period': self.to_period,
            'hour_from': self.hour_from, 'hour_to': self.hour_to, 'duration': self.duration, 'duration_unit': self.duration_unit or '',
            'documents': [{'id': doc.id, 'name': doc.name, 'size': doc.file_size} for doc in self.sudo().document_ids],
            'reason': self.reason or '', 'message': self.message or '', 'waiting_for': self.waiting_for or '', 'state': self.state,
            'state_label': dict(self._fields['state']._description_selection(self.env))[self.state],
            'can_change': self.state in ('draft', 'pending', 'pending2', 'approved') and not started,
            'can_cancel': self.state in ('draft', 'queued', 'pending', 'pending2', 'approved') and not started,
        }

    @api.model
    def page_submit(self, vals, leave_id=False, documents=None):
        """Apply, or change a request. If the ERP refuses, nothing is kept."""
        if not leave_id:
            leave = self.create(vals)
        else:
            leave = self.browse(leave_id)
            leave._check_mine()
            if leave.state != 'draft':
                leave.action_amend()
            leave.write(vals)
        if documents:
            leave._set_documents(documents)
        leave.action_submit()
        return {'state': leave.state, 'page': self.get_page(refresh=False)}

    def page_cancel(self):
        self.action_cancel()
        return self.get_page(refresh=False)

    def page_decide(self, decision, reason=''):
        self.ensure_one()
        if decision not in ('approve', 'refuse'):
            raise UserError(_('Unknown decision.'))
        if decision == 'refuse' and not (reason or '').strip():
            raise UserError(_('Give a reason for refusing.'))
        self._decide(decision, (reason or '').strip())
        return self.get_page(refresh=False)

    @api.model
    def _refresh_employee(self, employee):
        """The employee's balances, and all their leave: also what HR entered
        in the ERP, and what was taken before PMS was linked."""
        self.env['ft.erp.leave.balance']._refresh(employee)
        client = self.env['ft.erp.client']
        data = client._call('leave_history', client._identity(employee))
        me, Type = self.sudo().with_context(tracking_disable=True), self.env['ft.erp.leave.type'].sudo()
        known = {leave.ref: leave for leave in me.search([('employee_id', '=', employee.id)])}
        for row in data['leaves']:
            vals = {'state': STATE.get(row['state'], 'pending'), 'duration': row['duration'],
                    'duration_unit': row['duration_unit'], 'message': row.get('reason') or False}
            leave = known.get(row['ref'])
            if leave:
                if not leave.amending:
                    vals.update(self._from_history(row))
                changed = {k: v for k, v in vals.items() if leave[k] != v}
                if changed:
                    leave.write(changed)
                continue
            leave_type = Type.search([('erp_id', '=', row['type_id'])]) or Type.create({
                'erp_id': row['type_id'], 'name': row['type_name'], 'unit': row['type_unit']})
            me.create({**vals, **self._from_history(row), 'ref': row['ref'], 'employee_id': employee.id, 'type_id': leave_type.id,
                       'reason': row['note'], 'erp_note': _('ERP')})

    @api.model
    def _from_history(self, row):
        return {'date_from': fields.Date.to_date(row['date_from']), 'date_to': fields.Date.to_date(row['date_to']),
                'from_period': row['from_period'], 'to_period': row['to_period'],
                'hour_from': row['hour_from'], 'hour_to': row['hour_to']}

    @api.model
    def action_all(self):
        """HR: everybody's leave and balances, fresh from the ERP."""
        if not self.env.user.has_group(HR_OFFICER):
            raise AccessError(_('Only HR sees everybody.'))
        self._cron_balances()
        return True

    @api.model
    def _cron_erp(self):
        for leave in self.sudo().search([('state', '=', 'queued')]):
            try:
                leave._take(self.env['ft.erp.client']._call('leave_apply', leave._payload()))
            except ErpRefused as exc:
                leave.write({'state': 'draft', 'message': str(exc)})
            except UserError as exc:
                leave.message = str(exc)
        # decisions and changes made in the ERP itself
        leaves = self.sudo().search([('state', 'in', ('pending', 'pending2', 'approved')), ('date_to', '>=', fields.Date.subtract(fields.Date.today(), days=60))])
        by_ref = {leave.ref: leave for leave in leaves}
        refs = list(by_ref)
        for start in range(0, len(refs), 500):
            try:
                data = self.env['ft.erp.client']._call('leave_status', {'refs': refs[start:start + 500]})
            except UserError:
                return
            for values in data['leaves']:
                leave = by_ref[values['ref']]
                if STATE.get(values['state']) != leave.state or values['duration'] != leave.duration:
                    amending = leave.amending
                    leave._take(values)
                    leave.amending = amending and leave.state in ('pending', 'pending2', 'approved')

    @api.model
    def _cron_balances(self):
        """Allocations, accruals and expiry happen in the ERP."""
        for employee in self.env['hr.employee'].sudo().search([('ft_employee_code', '!=', False)]):
            try:
                self._refresh_employee(employee)
            except ErpUnavailable:
                return
            except UserError:
                continue


class ErpLeaveRefuse(models.TransientModel):
    _name = 'ft.erp.leave.refuse'
    _description = 'Refuse a Leave Request'

    leave_id = fields.Many2one('ft.erp.leave', required=True)
    reason = fields.Char(required=True)

    def action_confirm(self):
        self.leave_id._decide('refuse', self.reason)
