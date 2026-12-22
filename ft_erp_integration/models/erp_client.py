import logging
from urllib.parse import urlsplit

import requests

from odoo import _, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class ErpUnavailable(UserError):
    """The ERP did not answer; trying again later is safe."""


class ErpRefused(UserError):
    """The ERP answered no, with a reason."""


class ErpClient(models.AbstractModel):
    _name = 'ft.erp.client'
    _description = 'ERP API Client'

    def _call(self, action, payload):
        config = self.env['ir.config_parameter'].sudo()
        url = (config.get_param('ft_erp_integration.url') or '').strip().rstrip('/')
        token = (config.get_param('ft_erp_integration.token') or '').strip()
        parts = urlsplit(url)
        if not url or not token:
            raise ErpUnavailable(_('The ERP connection is not set up yet. Ask an administrator.'))
        if parts.scheme != 'https' and parts.hostname not in ('localhost', '127.0.0.1'):
            raise ErpUnavailable(_('The ERP address must start with https://'))
        try:
            response = requests.post(f'{url}/api/v1/pms/{action}', json=payload, timeout=25, allow_redirects=False,
                                     headers={'Authorization': f'Bearer {token}'})
        except requests.RequestException as exc:
            _logger.warning('ERP %s: %s', action, type(exc).__name__)
            raise ErpUnavailable(_('The ERP is not reachable. Try again in a few minutes.'))
        if response.headers.get('Content-Type', '').startswith('application/pdf') and response.status_code == 200:
            return response.content
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code == 200 and isinstance(data, dict):
            return data
        if response.status_code in (400, 403, 404, 409, 422) and isinstance(data, dict) and data.get('message'):
            raise ErpRefused(data['message'])
        _logger.warning('ERP %s: HTTP %s', action, response.status_code)
        raise ErpUnavailable(_('The ERP could not process this (HTTP %s). Try again later.', response.status_code))

    def _identity(self, employee):
        employee = employee.sudo()
        if not employee:
            raise UserError(_('Your login is not linked to an employee.'))
        if not employee.ft_employee_code:
            raise UserError(_('%s has no employee code yet. Ask HR to enter it.', employee.name))
        return {'company': employee.company_id.name, 'employee_code': employee.ft_employee_code}
