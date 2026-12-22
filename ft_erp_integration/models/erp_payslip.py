from odoo import _, api, fields, models


class ErpPayslip(models.Model):
    """The list only: no salary figure and no PDF is kept in PMS."""
    _name = 'ft.erp.payslip'
    _description = 'My Payslip'
    _order = 'date_from desc'

    user_id = fields.Many2one('res.users', required=True, readonly=True, index=True, ondelete='cascade')
    erp_id = fields.Integer(required=True, readonly=True)
    name = fields.Char(readonly=True)
    date_from = fields.Date(string='From', readonly=True)
    date_to = fields.Date(string='To', readonly=True)

    @api.model
    def action_my_payslips(self):
        user = self.env.user
        client = self.env['ft.erp.client']
        data = client._call('payslip_list', client._identity(user.employee_id))
        mine = self.sudo().search([('user_id', '=', user.id)])
        mine.unlink()
        self.sudo().create([{'user_id': user.id, 'erp_id': slip['id'], 'name': slip['name'],
                             'date_from': slip['date_from'], 'date_to': slip['date_to']} for slip in data['payslips']])
        return {'type': 'ir.actions.act_window', 'name': _('My Payslips'), 'res_model': self._name, 'view_mode': 'list',
                'domain': [('user_id', '=', user.id)]}

    def action_download(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_url', 'url': f'/ft_erp/payslip/{self.erp_id}', 'target': 'new'}

    def action_preview(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_url', 'url': f'/ft_erp/payslip/{self.erp_id}?preview=1', 'target': 'new'}
