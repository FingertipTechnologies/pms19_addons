# -*- coding: utf-8 -*-
import hashlib
import hmac
import json
import logging
import requests
import odoo
from odoo import http
from odoo.http import request
from odoo.modules.registry import Registry

_logger = logging.getLogger(__name__)

GRAPH_API_VERSION = 'v21.0'

# Hook Request._get_session_and_dbname so Odoo automatically binds the database
# on /api/meta/ routes even when no session cookie or dbfilter is present.
_orig_get_session_and_dbname = http.Request._get_session_and_dbname

def _meta_get_session_and_dbname(self):
    session, dbname = _orig_get_session_and_dbname(self)
    if not dbname:
        req_db = self.httprequest.args.get('db')
        try:
            all_dbs = http.db_list(force=True)
        except Exception:
            all_dbs = []

        # 1. Direct match from ?db= query parameter (works for any production db)
        if req_db and req_db in all_dbs:
            dbname = req_db
            session.db = dbname

        # 2. For /api/meta/ routes: dynamically find the matching database
        elif self.httprequest.path.startswith('/api/meta/'):
            token = self.httprequest.args.get('hub.verify_token')

            # Step A: Match database configured with this exact Meta verify token
            if token:
                for d in all_dbs:
                    try:
                        reg = Registry(d)
                        if 'meta.page' in reg:
                            with reg.cursor() as cr:
                                env = odoo.api.Environment(cr, odoo.SUPERUSER_ID, {})
                                cfg_token = env['ir.config_parameter'].sudo().get_param('ft_meta_crm.verify_token')
                                if cfg_token and cfg_token.strip() == token.strip():
                                    dbname = d
                                    session.db = dbname
                                    break
                    except Exception:
                        continue

            # Step B: If not matched by token, find any database with ft_meta_crm installed
            if not dbname:
                for d in all_dbs:
                    try:
                        reg = Registry(d)
                        if 'meta.page' in reg:
                            dbname = d
                            session.db = dbname
                            break
                    except Exception:
                        continue

            # Step C: Fallback if only 1 database exists on the server
            if not dbname and len(all_dbs) == 1:
                dbname = all_dbs[0]
                session.db = dbname
    return session, dbname

http.Request._get_session_and_dbname = _meta_get_session_and_dbname


class MetaLeadWebhookController(http.Controller):

    def _resolve_db_and_env(self, **kwargs):
        """Resolve database and initialize superuser environment for auth='none' route."""
        db_name = getattr(request, 'db', None)

        # 1. From URL query param: ?db=dbname
        if not db_name:
            query_db = kwargs.get('db') or request.httprequest.args.get('db')
            if query_db:
                db_name = query_db

        # 2. Check all databases on the system to find the one with ft_meta_crm installed
        if not db_name:
            try:
                available_dbs = http.db_list()
            except Exception:
                available_dbs = []

            for d in available_dbs:
                try:
                    reg = Registry(d)
                    if 'meta.page' in reg:
                        db_name = d
                        break
                except Exception:
                    continue

            if not db_name and available_dbs:
                db_name = available_dbs[0]

        if not db_name:
            _logger.error("Meta webhook: Unable to resolve database.")
            return None, None

        registry = Registry(db_name)
        cr = registry.cursor()
        env = odoo.api.Environment(cr, odoo.SUPERUSER_ID, {})
        return cr, env

    def _verify_signature(self, raw_body, signature_header, secret):
        """Verify Meta's X-Hub-Signature-256 header."""
        if not secret:
            return True
        if not signature_header or not signature_header.startswith('sha256='):
            return False
        expected = hmac.new(secret.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()
        provided = signature_header[len('sha256='):]
        return hmac.compare_digest(expected, provided)

    @http.route('/api/meta/webhook', type='http', auth='none', methods=['GET', 'POST'], csrf=False)
    def meta_webhook(self, **kwargs):
        """Unified endpoint for Meta webhook handshake (GET) and lead delivery (POST)."""
        cr, env = self._resolve_db_and_env(**kwargs)
        if not env:
            return request.make_response("No database available", status=503)

        try:
            params = env['ir.config_parameter'].sudo()

            # -------------------------------------------------------------
            # 1. GET: Webhook Verification Handshake
            # -------------------------------------------------------------
            if request.httprequest.method == 'GET':
                mode = kwargs.get('hub.mode') or request.httprequest.args.get('hub.mode')
                token = kwargs.get('hub.verify_token') or request.httprequest.args.get('hub.verify_token')
                challenge = kwargs.get('hub.challenge') or request.httprequest.args.get('hub.challenge')
                expected_token = params.get_param('ft_meta_crm.verify_token', 'meta_crm_verify_token_change_me')

                if mode == 'subscribe' and token == expected_token:
                    _logger.info("Meta webhook handshake verified successfully for DB '%s'.", env.cr.dbname)
                    return request.make_response(challenge, headers=[('Content-Type', 'text/plain')])

                _logger.warning("Meta webhook handshake failed! Received token: %s, expected: %s", token, expected_token)
                return request.make_response("Forbidden", status=403)

            # -------------------------------------------------------------
            # 2. POST: Lead Event Notification
            # -------------------------------------------------------------
            raw_body = request.httprequest.data
            app_secret = params.get_param('ft_meta_crm.app_secret')
            sig_header = request.httprequest.headers.get('X-Hub-Signature-256')

            if app_secret and not self._verify_signature(raw_body, sig_header, app_secret):
                _logger.error("Meta webhook signature verification failed!")
                return request.make_response("Invalid signature", status=401)

            try:
                payload = json.loads(raw_body.decode('utf-8'))
            except Exception as e:
                _logger.error("Failed to decode Meta webhook JSON: %s", e)
                return request.make_response("Bad Request", status=400)

            entries = payload.get('entry', [])
            for entry in entries:
                changes = entry.get('changes', [])
                for change in changes:
                    if change.get('field') == 'leadgen':
                        val = change.get('value', {})
                        leadgen_id = val.get('leadgen_id')
                        page_id = val.get('page_id')
                        form_id = val.get('form_id')

                        if leadgen_id:
                            self._process_incoming_lead(env, leadgen_id, page_id, form_id)

            cr.commit()
            return request.make_response("EVENT_RECEIVED", headers=[('Content-Type', 'text/plain')], status=200)

        except Exception as e:
            cr.rollback()
            _logger.exception("Error processing Meta webhook: %s", e)
            return request.make_response("Internal Server Error", status=500)
        finally:
            cr.close()

    def _process_incoming_lead(self, env, leadgen_id, page_id, form_id):
        """Fetch full lead details from Meta Graph API and create Odoo CRM Lead."""
        MetaPage = env['meta.page'].sudo()
        MetaForm = env['meta.form'].sudo()

        # Check if already processed
        existing = env['crm.lead'].sudo().search([('meta_lead_id', '=', str(leadgen_id))], limit=1)
        if existing:
            _logger.info("Lead %s already exists in Odoo. Skipping.", leadgen_id)
            return

        # Find or create Page record
        page = MetaPage.search([('page_id', '=', str(page_id))], limit=1)
        if not page and page_id:
            page = MetaPage.create({'name': f"Facebook Page {page_id}", 'page_id': str(page_id)})

        # Find or create Form record
        form = MetaForm.search([('form_id', '=', str(form_id))], limit=1)
        if not form and form_id and page:
            form = MetaForm.create({
                'name': f"Meta Form {form_id}",
                'form_id': str(form_id),
                'page_id': page.id,
            })

        # Fetch lead details from Meta Graph API
        token = page._get_token() if page else env['ir.config_parameter'].sudo().get_param('ft_meta_crm.access_token')
        if not token:
            _logger.error("Cannot fetch lead %s: No access token found.", leadgen_id)
            env['meta.log'].sudo().log_error(
                name=f"Inbound Fetch Error for Lead #{leadgen_id}",
                direction='inbound',
                error_message="Cannot fetch lead: No access token found on Facebook Page or System Settings.",
                leadgen_id=str(leadgen_id),
                meta_form_id=form.id if form else False,
                deduplicate=True,
            )
            return

        url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{leadgen_id}"
        fields_to_get = 'id,created_time,field_data,ad_id,ad_name,campaign_id,campaign_name'
        try:
            resp = requests.get(url, params={'access_token': token, 'fields': fields_to_get}, timeout=15)
            if resp.status_code == 200:
                lead_data = resp.json()
                if form:
                    form.process_lead_data(lead_data)
                else:
                    _logger.error("No form record available to process lead %s", leadgen_id)
            else:
                _logger.error("Meta Graph API error fetching lead %s: %s", leadgen_id, resp.text)
                env['meta.log'].sudo().log_error(
                    name=f"Inbound Fetch Error for Lead #{leadgen_id}",
                    direction='inbound',
                    error_message=resp.text,
                    leadgen_id=str(leadgen_id),
                    meta_form_id=form.id if form else False,
                    response_data=resp.text,
                    deduplicate=True,
                )
        except Exception as e:
            _logger.exception("Exception fetching lead %s: %s", leadgen_id, e)
            env['meta.log'].sudo().log_error(
                name=f"Exception Fetching Lead #{leadgen_id}",
                direction='inbound',
                error_message=str(e),
                leadgen_id=str(leadgen_id),
                meta_form_id=form.id if form else False,
                deduplicate=True,
            )

