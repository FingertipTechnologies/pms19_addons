from odoo import http
from odoo.exceptions import UserError
from odoo.http import request


class PayslipDownload(http.Controller):

    @http.route('/ft_erp/payslip/<int:payslip_id>', type='http', auth='user')
    def download(self, payslip_id, preview=None):
        """The ERP is asked each time, for the signed-in employee only: it
        refuses other people's payslips and withdrawn ones."""
        client = request.env['ft.erp.client']
        headers = [('Cache-Control', 'private, no-store')]
        try:
            pdf = client._call('payslip_pdf', {**client._identity(request.env.user.employee_id), 'payslip_id': payslip_id})
        except UserError as exc:
            return request.make_response(str(exc), headers=headers + [('Content-Type', 'text/plain; charset=utf-8')], status=404)
        if not isinstance(pdf, bytes):
            return request.not_found()
        return request.make_response(pdf, headers=headers + [
            ('Content-Type', 'application/pdf'), ('X-Content-Type-Options', 'nosniff'),
            # preview: the browser shows it in the tab instead of saving it
            ('Content-Disposition', f'{"inline" if preview else "attachment"}; filename="payslip-{payslip_id}.pdf"')])
