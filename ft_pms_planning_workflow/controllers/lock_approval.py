from odoo import http
from odoo.http import request


class ProjectLockApproval(http.Controller):
    @http.route('/pms/project-lock/<int:request_id>/<string:token>', type='http', auth='public',
                methods=['GET', 'POST'], sitemap=False)
    def lock_approval(self, request_id, token, **kw):
        return request.make_response(
            'Email approval is no longer available. Finance can change the lock in PMS.',
            headers=[('Cache-Control', 'no-store'), ('Content-Type', 'text/plain; charset=utf-8')],
            status=410)
