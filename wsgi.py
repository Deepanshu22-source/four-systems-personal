"""PEP-3333 WSGI entrypoint for authenticated cloud/mobile access (Vercel Python Runtime)."""
import hmac
from urllib.parse import parse_qsl
import psycopg
import app as core_app
import calendar_ics, database, pwa, web_auth


def _security_headers(secure):
    headers = [
        ('Cache-Control', 'no-store'),
        ('X-Frame-Options', 'DENY'),
        ('X-Content-Type-Options', 'nosniff'),
        ('Referrer-Policy', 'same-origin'),
        ('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'"),
    ]
    if secure:
        headers.append(('Strict-Transport-Security', 'max-age=63072000; includeSubDomains'))
    return headers


def _client_ip(environ):
    fwd = environ.get('HTTP_X_FORWARDED_FOR', '')
    if fwd:
        return fwd.split(',')[0].strip()
    return environ.get('REMOTE_ADDR', 'unknown')


def _is_https(environ):
    proto = environ.get('HTTP_X_FORWARDED_PROTO', '') or environ.get('wsgi.url_scheme', 'http')
    return proto.split(',')[0].strip().lower() == 'https'


def _read_post(environ):
    try:
        length = int(environ.get('CONTENT_LENGTH') or 0)
    except ValueError:
        return None
    if not 0 < length <= 6_000_000:
        return None
    raw = environ['wsgi.input'].read(length)
    return core_app.parse_post_body(environ.get('CONTENT_TYPE', ''), raw)


def _respond(start_response, status, body_bytes, content_type='text/html; charset=utf-8', extra_headers=None, secure=True):
    extra = list(extra_headers or ())
    override_keys = {k.lower() for k, _ in extra}
    base_sec = [(k, v) for k, v in _security_headers(secure) if k.lower() not in override_keys]
    headers = [
        ('Content-Type', content_type),
        ('Content-Length', str(len(body_bytes))),
        *base_sec,
        *extra,
    ]
    start_response(status, headers)
    return [body_bytes]


def _redirect(start_response, location, extra_headers=None, secure=True):
    headers = [('Location', location), *_security_headers(secure)]
    if extra_headers:
        headers.extend(extra_headers)
    start_response('303 See Other', headers)
    return [b'']


def application(environ, start_response):
    secure = _is_https(environ)
    auth_hash = web_auth.configured_auth_hash()
    # Fail closed if authentication secret is not configured in the environment.
    if not auth_hash:
        return _respond(
            start_response,
            '503 Service Unavailable',
            b'Authentication is not configured. Set FOUR_SYSTEMS_AUTH_HASH in Vercel Environment Variables.',
            content_type='text/plain; charset=utf-8',
            secure=secure,
        )

    method = environ.get('REQUEST_METHOD', 'GET').upper()
    path = (environ.get('PATH_INFO') or '/').strip('/')
    if method == 'GET':
        pwa_asset = pwa.serve_asset(path)
        if pwa_asset:
            ctype, payload, extra_hdrs = pwa_asset
            return _respond(start_response, '200 OK', payload, content_type=ctype, extra_headers=extra_hdrs, secure=secure)
    query_raw = environ.get('QUERY_STRING', '')
    qpairs = parse_qsl(query_raw)
    qargs = dict(qpairs)
    if any(k == 'files' for k, _ in qpairs):
        qargs['files'] = [v for k, v in qpairs if k == 'files' and v]

    style_css = (core_app.BASE / 'style.css').read_text(encoding='utf-8')
    raw_cookie = web_auth.read_session_cookie(environ.get('HTTP_COOKIE', ''), secure)

    try:
        db = database.connect()
    except Exception:
        return _respond(
            start_response,
            '503 Service Unavailable',
            b'Database unavailable. Verify Supabase environment variables and try again.',
            content_type='text/plain; charset=utf-8',
            secure=secure,
        )

    try:
        session_hash = web_auth.verify_session(db, raw_cookie)

        if path == 'login':
            if method == 'GET':
                if session_hash:
                    return _redirect(start_response, '/today', secure=secure)
                html = web_auth.login_html(style_css, next_path=qargs.get('next', '/today')).encode('utf-8')
                return _respond(start_response, '200 OK', html, secure=secure)
            if method == 'POST':
                form_data = _read_post(environ)
                if not form_data:
                    html = web_auth.login_html(style_css, 'Enter your passphrase.').encode('utf-8')
                    return _respond(start_response, '400 Bad Request', html, secure=secure)
                ip = _client_ip(environ)
                if web_auth.is_rate_limited(db, ip):
                    html = web_auth.login_html(
                        style_css, 'Too many failed attempts. Locked for 15 minutes.'
                    ).encode('utf-8')
                    return _respond(start_response, '429 Too Many Requests', html, secure=secure)
                ok = web_auth.verify_password(form_data.get('password', ''), auth_hash)
                with db.transaction():
                    web_auth.record_login_attempt(db, ip, ok)
                    if not ok:
                        html = web_auth.login_html(
                            style_css, 'Incorrect passphrase.', next_path=form_data.get('next', '/today')
                        ).encode('utf-8')
                        return _respond(start_response, '401 Unauthorized', html, secure=secure)
                    ua = environ.get('HTTP_USER_AGENT', '')
                    new_token, _ = web_auth.create_session(db, label=ua)
                dest = form_data.get('next', '/today')
                if not dest.startswith('/') or dest.startswith('//') or dest.startswith('/login'):
                    dest = '/today'
                cookie = web_auth.build_set_cookie(new_token, secure=secure)
                return _redirect(start_response, dest, extra_headers=[('Set-Cookie', cookie)], secure=secure)
            return _respond(start_response, '405 Method Not Allowed', b'Method not allowed', content_type='text/plain', secure=secure)

        # Every non-login route requires a verified active session.
        if not session_hash:
            next_target = '/' + path if path in core_app.PAGES else '/today'
            return _redirect(start_response, f'/login?next={next_target}', secure=secure)

        csrf = web_auth.csrf_for_session(session_hash)

        if path == 'logout':
            if method != 'POST':
                return _respond(start_response, '405 Method Not Allowed', b'Method not allowed', content_type='text/plain', secure=secure)
            form_data = _read_post(environ) or {}
            if not hmac.compare_digest(form_data.get('token', ''), csrf):
                return _respond(start_response, '403 Forbidden', b'Invalid session token', content_type='text/plain', secure=secure)
            with db.transaction():
                if form_data.get('all') == '1':
                    web_auth.revoke_all_sessions(db)
                else:
                    web_auth.revoke_session(db, raw_cookie)
            clear_cookie = web_auth.build_set_cookie('', secure=secure, clear=True)
            return _redirect(start_response, '/login', extra_headers=[('Set-Cookie', clear_cookie)], secure=secure)

        if method == 'GET':
            if path.startswith('media/'):
                cloud_tok = core_app.CLOUD_CTX.set(True)
                try:
                    media = core_app.serve_private_media(db, path)
                finally:
                    core_app.CLOUD_CTX.reset(cloud_tok)
                if not media:
                    return _respond(start_response, '404 Not Found', b'Not found', content_type='text/plain', secure=secure)
                ctype, payload, fname = media
                return _respond(
                    start_response,
                    '200 OK',
                    payload,
                    content_type=ctype,
                    extra_headers=[('Content-Disposition', f'inline; filename="{fname}"')],
                    secure=secure,
                )
            if path == 'goals.ics':
                goals = core_app.rows(db, 'SELECT * FROM goals WHERE done=0 ORDER BY id')
                slots = core_app.rows(db, "SELECT * FROM schedule_slots WHERE status IN ('Planned','Started') ORDER BY id") if database.has_os_schema(db) else []
                ics = calendar_ics.build_goals_ics(goals, slots=slots).encode('utf-8')
                return _respond(
                    start_response,
                    '200 OK',
                    ics,
                    content_type='text/calendar; charset=utf-8',
                    extra_headers=[('Content-Disposition', 'attachment; filename="four-systems-goals.ics"')],
                    secure=secure,
                )
            page = path or 'today'
            if page not in core_app.PAGES:
                return _respond(start_response, '404 Not Found', b'Not found', content_type='text/plain', secure=secure)
            tok = core_app.TOKEN_CTX.set(csrf)
            cloud_tok = core_app.CLOUD_CTX.set(True)
            try:
                body = core_app.render(db, page, qargs).encode('utf-8')
            except ValueError:
                return _respond(start_response, '400 Bad Request', b'Bad request', content_type='text/plain', secure=secure)
            finally:
                core_app.CLOUD_CTX.reset(cloud_tok)
                core_app.TOKEN_CTX.reset(tok)
            return _respond(start_response, '200 OK', body, secure=secure)

        if method == 'POST' and path == 'save':
            form_data = _read_post(environ)
            if not form_data:
                return _respond(start_response, '413 Content Too Large', b'Invalid payload', content_type='text/plain', secure=secure)
            if not hmac.compare_digest(form_data.get('token', ''), csrf):
                return _respond(start_response, '403 Forbidden', b'Reload the page and try again', content_type='text/plain', secure=secure)
            tok = core_app.TOKEN_CTX.set(csrf)
            cloud_tok = core_app.CLOUD_CTX.set(True)
            try:
                with db.transaction():
                    db.execute('SELECT pg_advisory_xact_lock_shared(471933205)')
                    target = core_app.save(db, form_data)
            except (ValueError, KeyError) as err:
                err_page = core_app.page_for_action(form_data.get('action', ''))
                err_msg = core_app.friendly_error(err, form_data)
                html_err = core_app.render(db, err_page, {}, error=err_msg, form_data=form_data).encode('utf-8')
                return _respond(start_response, '400 Bad Request', html_err, secure=secure)
            finally:
                core_app.CLOUD_CTX.reset(cloud_tok)
                core_app.TOKEN_CTX.reset(tok)
            return _redirect(start_response, target, secure=secure)

        return _respond(start_response, '404 Not Found', b'Not found', content_type='text/plain', secure=secure)
    except psycopg.Error:
        return _respond(
            start_response,
            '503 Service Unavailable',
            b'Database unavailable. Reload and check the record before submitting again.',
            content_type='text/plain; charset=utf-8',
            secure=secure,
        )
    finally:
        db.close()


app = application
