import base64
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.ft_erp_integration.models.erp_client import ErpClient, ErpUnavailable


@tagged('post_install', '-at_install')
class TestErp(TransactionCase):

    def setUp(self):
        super().setUp()
        self.calls, self.answers = [], {'employee_lookup': {'employees': []}}
        test = self

        def fake(client, action, payload):
            test.calls.append((action, payload))
            answer = test.answers.get(action, {})
            if isinstance(answer, Exception):
                raise answer
            return answer
        patcher = patch.object(ErpClient, '_call', fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.answers['employee_upsert'] = {'erp_employee_id': 9, 'hr_status': 'pending_hr'}
        if hasattr(type(self.env['res.users']), '_generate_onboarding_todo'):
            # the to-do Odoo gives a new user is refused by bt_project_customization
            todo = patch.object(type(self.env['res.users']), '_generate_onboarding_todo', lambda users: None)
            todo.start()
            self.addCleanup(todo.stop)
        self.user = new_test_user(self.env, 'erp_emp', groups='base.group_user,project.group_project_user')
        self.boss = new_test_user(self.env, 'erp_boss', groups='base.group_user,project.group_project_user')
        Employee = self.env['hr.employee']
        self.manager = Employee.create({'name': 'Boss', 'user_id': self.boss.id, 'ft_employee_code': 'ZM1'})
        self.employee = Employee.create({'name': 'Emp', 'user_id': self.user.id, 'ft_employee_code': 'ZE1', 'parent_id': self.manager.id})
        self.kind = self.env['ft.erp.leave.type'].create({'name': 'Casual', 'erp_id': 99905, 'unit': 'half_day'})
        self.answers['leave_info'] = {'types': [{'id': 99905, 'name': 'Casual', 'unit': 'half_day', 'limited': True, 'balance_unit': 'days',
                                                 'total': 12, 'balance': 10, 'available': 9.5, 'pending_days': .5}]}

    def test_employee(self):
        self.assertEqual(self.employee.ft_erp_status, 'pending_sync')
        self.answers['employee_upsert'] = ErpUnavailable('down')
        self.employee._ft_send_erp()
        self.assertEqual((self.employee.ft_erp_status, self.employee.ft_erp_error), ('pending_sync', 'down'))
        self.answers['employee_upsert'] = {'erp_employee_id': 9, 'hr_status': 'pending_hr'}
        self.env['hr.employee']._cron_ft_erp()
        self.assertEqual((self.employee.ft_erp_status, self.employee.ft_erp_error), ('pending_hr', False))
        self.assertEqual([p for a, p in self.calls if p.get('employee_code') == 'ZE1'][-1]['manager_code'], 'ZM1')
        sent = len([a for a, p in self.calls if a == 'employee_upsert'])
        self.answers['employee_lookup'] = {'employees': [
            {'key': self.employee.id, 'employee_code': 'ZE1', 'erp_employee_id': 9, 'hr_status': 'ready', 'suggestion': ''}]}
        self.env['hr.employee']._cron_ft_erp()
        self.assertEqual(len([a for a, p in self.calls if a == 'employee_upsert']), sent, 'waiting only asks')
        self.assertEqual(self.employee.ft_erp_status, 'ready')

    def test_employee_details(self):
        self.employee._ft_send_erp()
        self.assertFalse(self.employee.ft_erp_queued)
        job = self.env['hr.job'].create({'name': 'ZE Job'})
        for vals, key, expected in (
                ({'job_id': job.id}, 'job', 'ZE Job'), ({'mobile_phone': '+91 90000 00001'}, 'mobile_phone', '+91 90000 00001'),
                ({'private_phone': '1'}, 'private_phone', '1'), ({'present_mobile': '9000000002'}, 'private_phone', '9000000002'),
                ({'birthday': '1990-02-03'}, 'birthday', '1990-02-03'), ({'pan_no': 'ZZZPZ9999Z'}, 'pan', 'ZZZPZ9999Z'),
                ({'bank_account_number': '999000111222'}, 'bank_account', '999000111222'),
                ({'bank_ifsc': 'ZZZB0009991'}, 'bank_ifsc', 'ZZZB0009991'), ({'bank_name': 'Test Bank'}, 'bank_name', 'Test Bank'),
                ({'coach_id': self.manager.id}, 'coach_code', 'ZM1')):
            self.employee.write(vals)
            self.assertTrue(self.employee.ft_erp_queued, vals)
            self.employee._ft_send_erp()
            self.assertEqual(self.calls[-1][1]['details'][key], expected)
        self.answers['employee_upsert'] = {'erp_employee_id': 9, 'hr_status': 'ready', 'skipped': ['PAN']}
        self.employee._ft_send_erp()
        self.assertFalse(self.employee.ft_erp_error, 'not sent again and again')
        self.assertIn('PAN', self.employee.message_ids[0].body)

    def test_get_codes(self):
        new = self.env['hr.employee'].create([{'name': n, 'work_email': n + '@example.com'} for n in ('zc1', 'zc2', 'zc3')])
        answer = lambda e, code, hint='': {'key': e.id, 'employee_code': code, 'erp_employee_id': 70, 'hr_status': 'pending_hr', 'suggestion': hint}
        self.answers['employee_lookup'] = {'employees': [answer(new[0], 'FT77'), answer(new[1], '', 'FT88'), answer(new[2], 'ZE1')]}
        self.calls.clear()
        (new | self.employee).action_ft_get_codes()
        self.assertEqual(new.mapped('ft_employee_code'), ['FT77', False, False])
        self.assertEqual((new[0].ft_erp_status, new[0].ft_erp_queued), ('pending_hr', False))
        self.assertIn('FT88', new[1].ft_erp_error)
        self.assertIn('already on Emp', new[2].ft_erp_error)
        self.assertEqual({a for a, p in self.calls}, {'employee_lookup'}, 'nothing is sent')
        self.assertEqual(self.calls[0][1]['employees'][0]['pms_employee_id'], new[0].id)
        self.assertEqual(new[0].ft_erp_employee_id, 70)

    def leave(self, state, days=.5):
        return {'ref': 'x', 'state': state, 'duration': days, 'duration_unit': 'days', 'reason': ''}

    def test_leave(self):
        Leave = self.env['ft.erp.leave'].with_user(self.user)
        leave = Leave.create({'type_id': self.kind.id, 'date_from': '2027-01-04', 'date_to': '2027-01-04', 'to_period': 'am',
                              'state': 'approved', 'employee_id': self.manager.id})
        self.assertEqual((leave.state, leave.sudo().employee_id), ('draft', self.employee), 'not for the user to choose')
        with self.assertRaises(AccessError):
            leave.write({'state': 'approved'})
        self.answers['leave_apply'] = ErpUnavailable('down')
        leave.action_submit()
        self.assertEqual(leave.state, 'queued')
        self.answers['leave_apply'] = dict(self.leave('confirm'), ref=leave.ref)
        self.answers['leave_status'] = {'leaves': []}
        Leave.sudo()._cron_erp()
        self.assertEqual((leave.state, leave.duration), ('pending', .5))
        sent = [p for a, p in self.calls if a == 'leave_apply']
        self.assertEqual((sent[0]['ref'], sent[0]['to_period']), (sent[1]['ref'], 'am'))
        balance = self.env['ft.erp.leave.balance'].with_user(self.user).search([])
        self.assertEqual((balance.balance, balance.pending), (10, .5))
        with self.assertRaises(AccessError):
            leave.action_approve()
        as_boss = leave.with_user(self.boss)
        self.answers['leave_decide'] = ErpUnavailable('down')
        with self.assertRaises(UserError):
            as_boss.action_approve()
        self.assertEqual(leave.state, 'pending', 'PMS waits for the ERP')
        officer = new_test_user(self.env, 'erp_hr', groups='base.group_user,hr_holidays.group_hr_holidays_user')
        self.assertTrue(leave.with_user(officer).can_decide and as_boss.can_decide, 'either of them')
        self.answers['leave_decide'] = self.leave('validate')
        leave.with_user(officer).action_approve()
        self.assertEqual([p['role'] for a, p in self.calls if a == 'leave_decide'][-1], 'hr')
        self.assertFalse(as_boss.can_decide, 'decided already')
        self.assertEqual(leave.state, 'approved')
        leave.action_amend()
        leave.to_period = 'pm'
        self.answers['leave_amend'] = self.leave('confirm', 1)
        leave.action_submit()
        self.assertEqual((leave.state, leave.duration), ('pending', 1))
        with self.assertRaises(AccessError):
            leave.date_to = '2027-02-01'
        row = {'type_id': 99905, 'type_name': 'Casual', 'type_unit': 'half_day', 'date_from': '2025-03-03', 'date_to': '2025-03-04',
               'from_period': 'am', 'to_period': 'pm', 'hour_from': 0, 'hour_to': 0, 'note': ''}
        self.answers['leave_history'] = {'leaves': [dict(self.leave('validate', 2), ref='ERP-1', **row)]}
        for _twice in range(2):
            Leave.action_my_leave()
            self.assertEqual(Leave.search([('ref', '=', 'ERP-1')]).mapped('state'), ['approved'], 'old leave shows, once')
        self.assertIn('9.5 days available', leave.balance_info)
        with self.assertRaises(UserError):
            self.env['hr.leave'].with_user(self.user).create({})
        self.answers['leave_cancel'] = self.leave('cancel', 1)
        leave.action_cancel()
        self.assertEqual(leave.state, 'cancelled')
        stranger = new_test_user(self.env, 'erp_other', groups='base.group_user')
        self.assertFalse(self.env['ft.erp.leave'].with_user(stranger).search([('id', '=', leave.id)]))

    def test_page(self):
        Leave = self.env['ft.erp.leave'].with_user(self.user)
        self.answers['leave_history'] = {'leaves': []}
        page = Leave.get_page()
        self.assertEqual(([t['available'] for t in page['types']], page['approver'], page['notice']), ([9.5], 'Boss or HR', False))
        vals = {'type_id': self.kind.id, 'date_from': '2027-01-04', 'date_to': '2027-01-04', 'from_period': 'pm', 'to_period': 'pm', 'reason': 'x'}
        self.answers['leave_apply'] = self.leave('confirm')
        pdf = {'name': 'note.pdf', 'data': base64.b64encode(b'%PDF-1.4 x').decode()}
        for bad in ([{**pdf, 'name': 'a.html'}], [{**pdf, 'data': ''}], [pdf] * 6):
            with self.assertRaises(UserError):
                Leave.page_submit(vals, False, {'new': bad})
        row = Leave.page_submit(vals, False, {'new': [pdf]})['page']['requests'][0]
        doc = self.env['ir.attachment'].browse(row['documents'][0]['id'])
        self.assertEqual([p for a, p in self.calls if a == 'leave_apply'][-1]['documents'], [pdf])
        self.assertEqual(doc.with_user(self.boss).raw, b'%PDF-1.4 x', 'the manager can open it')
        with self.assertRaises(AccessError):
            doc.with_user(new_test_user(self.env, 'erp_nosy', groups='base.group_user')).read(['raw'])
        sent = [p for a, p in self.calls if a == 'leave_apply'][-1]
        self.assertEqual((sent['from_period'], sent['to_period'], row['state'], row['can_change']), ('pm', 'pm', 'pending', True))
        self.answers['leave_amend'] = self.leave('confirm')
        changed = Leave.page_submit({**vals, 'from_period': 'am', 'to_period': 'am'}, row['id'],
                                    {'keep': [doc.id], 'new': [{**pdf, 'name': 'b.png'}]})['page']['requests'][0]
        self.assertEqual(sorted(d['name'] for d in changed['documents']), ['b.png', 'note.pdf'])
        self.assertEqual(len([p for a, p in self.calls if a == 'leave_amend'][-1]['documents']), 2)
        sent = [p for a, p in self.calls if a == 'leave_amend'][-1]
        self.assertEqual((sent['from_period'], sent['to_period']), ('am', 'am'))
        boss = self.env['ft.erp.leave'].with_user(self.boss)
        with self.assertRaises(AccessError):
            boss.page_submit(vals, row['id'])
        with self.assertRaises(AccessError):
            boss.browse(row['id'])._set_documents({})
        self.assertIn(row['id'], [r['id'] for r in boss.get_page(refresh=False)['approvals']])
        with self.assertRaises(AccessError):
            Leave.browse(row['id']).page_decide('approve')
        with self.assertRaises(UserError):
            boss.browse(row['id']).page_decide('refuse', ' ')
        self.answers['leave_decide'] = self.leave('validate')
        page = boss.browse(row['id']).page_decide('approve')
        self.assertEqual([p['role'] for a, p in self.calls if a == 'leave_decide'][-1], 'manager')
        self.assertNotIn(row['id'], [r['id'] for r in page['approvals']])
        self.assertEqual(Leave.browse(row['id']).state, 'approved')

    def test_team_leave(self):
        Leave = self.env['ft.erp.leave'].sudo()
        top = new_test_user(self.env, 'erp_top', groups='base.group_user')
        self.manager.parent_id = self.env['hr.employee'].create({'name': 'Top', 'user_id': top.id, 'ft_employee_code': 'ZT1'})
        other = self.env['hr.employee'].create({'name': 'Other', 'ft_employee_code': 'ZO1'})
        base = {'type_id': self.kind.id, 'date_from': '2025-03-03', 'date_to': '2025-03-03'}
        mine, boss, stranger = Leave.create([
            {**base, 'employee_id': self.employee.id, 'state': 'refused', 'message': 'Busy week'},
            {**base, 'employee_id': self.manager.id, 'state': 'approved', 'date_from': '2027-01-04', 'date_to': '2027-01-04'},
            {**base, 'employee_id': other.id, 'state': 'approved'}])
        Leave.create({**base, 'employee_id': self.employee.id})  # a draft never reached the ERP
        team = lambda user: [(r['employee'], r['state']) for r in self.env['ft.erp.leave'].with_user(user).get_team_leave()]
        self.assertEqual(team(self.boss), [('Emp', 'refused')], 'own leave and outsiders left out')
        self.assertEqual(team(top), [('Boss', 'approved'), ('Emp', 'refused')], 'the whole team below, newest first')
        self.assertEqual(team(self.user), [])
        self.assertTrue(mine.with_user(top).read(['state']), 'can open it, and its documents')
        self.assertFalse(self.env['ft.erp.leave'].with_user(top).search([('id', '=', stranger.id)]))
        hr = new_test_user(self.env, 'erp_hr2', groups='base.group_user,hr_holidays.group_hr_holidays_user')
        everybody = self.env['ft.erp.leave'].sudo().search_count([('state', '!=', 'draft'), ('employee_id.user_id', '!=', hr.id)])
        self.assertEqual(len(team(hr)), everybody, 'HR sees everybody')
        self.assertGreaterEqual(len(team(hr)), 3)
        self.answers['leave_history'] = {'leaves': []}
        self.assertEqual([self.env['ft.erp.leave'].with_user(u).get_page()['has_team'] for u in (self.user, self.boss, top, hr)],
                         [False, True, True, True])

    def test_holidays(self):
        self.answers['leave_history'] = {'leaves': []}
        self.answers['leave_info'] = {**self.answers['leave_info'], 'holidays': [
            {'name': 'Christmas', 'date_from': '2026-12-25', 'date_to': '2026-12-25'},
            {'name': 'Pongal', 'date_from': '2027-01-14', 'date_to': '2027-01-15'}]}
        page = self.env['ft.erp.leave'].with_user(self.user).get_page()
        self.assertEqual([(h['name'], h['date_to']) for h in page['holidays']], [('Christmas', '2026-12-25'), ('Pongal', '2027-01-15')])
        self.answers['leave_info'] = {**self.answers['leave_info'], 'holidays': [{'name': 'Pongal', 'date_from': '2027-01-14', 'date_to': '2027-01-14'}]}
        page = self.env['ft.erp.leave'].with_user(self.boss).get_page()
        self.assertEqual([h['name'] for h in page['holidays']], ['Pongal'], 'replaced by what the ERP lists now')

    def test_balances_menu(self):
        action = self.env.ref('ft_erp_integration.server_my_balances').with_user(self.user).run()
        self.assertEqual(action['res_model'], 'ft.erp.leave.balance')

    def test_used_unlimited(self):
        self.answers['leave_info'] = {'types': [
            {**self.answers['leave_info']['types'][0]},
            {'id': 99906, 'name': 'LOP', 'unit': 'half_day', 'limited': False, 'balance_unit': 'days',
             'total': 0, 'balance': 0, 'available': 0, 'pending_days': 0, 'used': 2.5}]}
        self.env['ft.erp.leave.balance']._refresh(self.employee)
        used = {b.type_id.name: b.used for b in self.env['ft.erp.leave.balance'].search([('employee_id', '=', self.employee.id)])}
        self.assertEqual(used, {'Casual': 2, 'LOP': 2.5}, 'limited: entitled - balance; unlimited: what the ERP counted')

    def test_payslip(self):
        self.answers['payslip_list'] = {'payslips': [{'id': 4, 'name': 'Dec', 'date_from': '2026-12-01', 'date_to': '2026-12-31'}]}
        action = self.env.ref('ft_erp_integration.server_my_payslips').with_user(self.user).run()
        self.assertEqual(action['res_model'], 'ft.erp.payslip', 'an ordinary employee may open the menu')
        Slip = self.env['ft.erp.payslip']
        Slip.with_user(self.user).action_my_payslips()
        self.assertEqual(self.calls[-1][1]['employee_code'], 'ZE1')
        self.assertEqual(len(Slip.with_user(self.user).search([])), 1)
        self.assertFalse(Slip.with_user(self.boss).search([('user_id', '=', self.user.id)]))
        slip = Slip.with_user(self.user).search([])
        self.assertEqual((slip.action_download()['url'], slip.action_preview()['url']),
                         ('/ft_erp/payslip/4', '/ft_erp/payslip/4?preview=1'))
        self.answers['payslip_list'] = {'payslips': []}
        Slip.with_user(self.user).action_my_payslips()
        self.assertFalse(Slip.with_user(self.user).search([]), 'withdrawn')
