from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestLockNotification(HttpCase):
    def setUp(self):
        super().setUp()
        self.finance = new_test_user(self.env, 'lock_fin', groups='base.group_user,project.group_project_user,'
                                     'ft_pms_planning_workflow.group_project_lock_finance')
        self.other = new_test_user(self.env, 'lock_other', groups='base.group_user,project.group_project_manager')
        self.admin = new_test_user(self.env, 'lock_admin', groups='base.group_user,base.group_system,project.group_project_manager')
        self.project = self.env['project.project'].sudo().create({
            'name': 'Lock notification test', 'ft_project_type': 'general',
            'privacy_visibility': 'employees', 'stage_id': False})

    def mails(self):
        return self.env['mail.mail'].sudo().search([
            ('email_to', '=', 'info@fingertipplus.com'),
            ('subject', 'like', '%: Lock notification test')])

    def test_finance_direct_and_notification(self):
        before = self.mails()
        self.project.with_user(self.finance).action_pwf_lock_project()
        self.assertTrue(self.project.pwf_locked)
        self.assertTrue(self.project.pwf_manual_lock)
        mail = self.mails() - before
        self.assertEqual(len(mail), 1)
        self.assertFalse(mail.email_cc or mail.recipient_ids)
        self.assertNotIn('/pms/project-lock/', mail.body_html)
        self.assertFalse(self.project.pwf_lock_request_ids)
        self.project._pwf_evaluate_lock()
        self.assertEqual(self.mails(), before | mail)
        with self.assertRaises(UserError):
            self.project.with_user(self.finance).action_pwf_lock_project()
        self.project.with_user(self.finance).action_pwf_unlock_project()
        self.assertFalse(self.project.pwf_locked)
        self.assertEqual(len(self.mails() - before), 2)

    def test_admin_and_other_cannot_override(self):
        for user in (self.admin, self.other):
            self.assertFalse(self.project.with_user(user).pwf_can_manage_lock)
            with self.assertRaises(AccessError):
                self.project.with_user(user).action_pwf_lock_project()
            with self.assertRaises(AccessError):
                self.project.with_user(user).write({'pwf_locked': True})
        # Direct field writes cannot bypass the controlled Finance action either.
        with self.assertRaises(AccessError):
            self.project.with_user(self.finance).write({'pwf_locked': True})

    def test_automatic_changes_notify_once(self):
        before = self.mails()
        self.project.sudo().write({'pl_on_hold': True})
        self.assertTrue(self.project.pwf_locked)
        self.project._pwf_evaluate_lock()
        self.project.sudo().write({'pl_on_hold': False})
        self.assertFalse(self.project.pwf_locked)
        self.assertEqual(len(self.mails() - before), 2)

    def test_old_approval_cannot_change_lock(self):
        old = self.env['ft.project.lock.request'].sudo().create({
            'project_id': self.project.id, 'lock': True, 'user_id': self.finance.id})
        self.assertFalse(old._approve())
        self.assertFalse(old._is_open())
        response = self.url_open(f'/pms/project-lock/{old.id}/{old.token}')
        self.assertEqual(response.status_code, 410)
        self.assertFalse(self.project.pwf_locked)
