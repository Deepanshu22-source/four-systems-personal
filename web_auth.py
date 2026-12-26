"""Single-owner web authentication, scrypt verification, CSRF derivation, and Postgres rate limiting."""
from datetime import datetime, timedelta, timezone
from html import escape
from http.cookies import SimpleCookie
import hashlib, hmac, os, secrets
import pwa

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15
SESSION_DAYS = 14


def hash_password(password, salt=None):
    if not isinstance(password, str) or len(password) < 10:
        raise ValueError('Choose an owner password of at least 10 characters.')
    salt_bytes = bytes.fromhex(salt) if isinstance(salt, str) else (salt or secrets.token_bytes(16))
    digest = hashlib.scrypt(
        password.encode('utf-8'), salt=salt_bytes, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN
    )
    return f'scrypt${salt_bytes.hex()}${digest.hex()}'


def verify_password(password, stored_hash):
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False
    parts = stored_hash.strip().split('$')
    if len(parts) != 3 or parts[0] != 'scrypt':
        return False
    try:
        salt_bytes = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    if len(salt_bytes) < 16 or len(expected) != SCRYPT_DKLEN:
        return False
    candidate = hashlib.scrypt(
        password.encode('utf-8'), salt=salt_bytes, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN
    )
    return hmac.compare_digest(candidate, expected)


def configured_auth_hash():
    val = os.environ.get('FOUR_SYSTEMS_AUTH_HASH', '').strip()
    parts = val.split('$')
    if len(parts) != 3 or parts[0] != 'scrypt':
        return ''
    return val


def csrf_for_session(token_hash):
    secret = os.environ.get('FOUR_SYSTEMS_CSRF_SECRET', '').strip() or configured_auth_hash()
    if not secret or not token_hash:
        raise RuntimeError('Missing CSRF secret or authenticated session.')
    return hmac.new(secret.encode('utf-8'), token_hash.encode('utf-8'), hashlib.sha256).hexdigest()


def token_sha256(raw_token):
    return hashlib.sha256(raw_token.encode('utf-8')).hexdigest()


def is_rate_limited(db, client_ip, now=None):
    ts = now or datetime.now(timezone.utc)
    cutoff = (ts - timedelta(minutes=LOCKOUT_MINUTES)).isoformat()
    row = db.execute(
        'SELECT count(*) AS n FROM login_attempts WHERE client_ip=%s AND succeeded=0 AND attempted_at>=%s',
        (client_ip[:120], cutoff),
    ).fetchone()
    return int(row['n']) >= MAX_FAILED_ATTEMPTS


def record_login_attempt(db, client_ip, succeeded, now=None):
    ts = (now or datetime.now(timezone.utc)).isoformat()
    db.execute(
        'INSERT INTO login_attempts(client_ip,attempted_at,succeeded) VALUES(%s,%s,%s)',
        (client_ip[:120], ts, int(bool(succeeded))),
    )


def create_session(db, label='', now=None):
    ts = now or datetime.now(timezone.utc)
    expires = ts + timedelta(days=SESSION_DAYS)
    raw = secrets.token_urlsafe(32)
    thash = token_sha256(raw)
    db.execute('DELETE FROM web_sessions WHERE expires_at < %s', (ts.isoformat(),))
    db.execute(
        'INSERT INTO web_sessions(token_hash,created_at,expires_at,label) VALUES(%s,%s,%s,%s)',
        (thash, ts.isoformat(), expires.isoformat(), (label or '')[:160]),
    )
    return raw, thash


def verify_session(db, raw_token, now=None):
    if not isinstance(raw_token, str) or len(raw_token) < 20:
        return None
    ts = (now or datetime.now(timezone.utc)).isoformat()
    thash = token_sha256(raw_token)
    row = db.execute(
        'SELECT token_hash FROM web_sessions WHERE token_hash=%s AND expires_at>=%s',
        (thash, ts),
    ).fetchone()
    return row['token_hash'] if row else None


def revoke_session(db, raw_token):
    if isinstance(raw_token, str) and raw_token:
        db.execute('DELETE FROM web_sessions WHERE token_hash=%s', (token_sha256(raw_token),))


def revoke_all_sessions(db):
    db.execute('DELETE FROM web_sessions')


def cookie_name(secure):
    return '__Host-fs_session' if secure else 'fs_session'


def read_session_cookie(cookie_header, secure):
    if not cookie_header:
        return ''
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return ''
    name = cookie_name(secure)
    if name in jar:
        return jar[name].value
    if 'fs_session' in jar and not secure:
        return jar['fs_session'].value
    return ''


def build_set_cookie(raw_token, secure, clear=False):
    name = cookie_name(secure)
    max_age = 0 if clear else SESSION_DAYS * 86400
    val = '' if clear else raw_token
    parts = [f'{name}={val}', 'Path=/', f'Max-Age={max_age}', 'HttpOnly', 'SameSite=Lax']
    if secure:
        parts.append('Secure')
    return '; '.join(parts)


def login_html(style_css, error_msg='', next_path='/today'):
    h = lambda v: escape(str(v), quote=True)
    safe_next = next_path if isinstance(next_path, str) and next_path.startswith('/') and not next_path.startswith('//') else '/today'
    banner = f'<section class="tinted"><p><b>{h(error_msg)}</b></p></section>' if error_msg else ''
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
    <title>Sign in · Four Systems</title>{pwa.HEAD_TAGS}<style>{style_css}</style>
    <main style="max-width:480px;padding-top:48px">
    <header><strong>Four Systems</strong><div class="row"><small>Private Journal</small><button type="button" id="pwa-install" class="alt" hidden>Install app</button></div></header>
    {banner}
    <section><h2>Owner sign-in</h2>
    <p>Enter your private passphrase to open your study, build, content and weekly review dashboard.</p>
    <form method="post" action="/login">
      <input type="hidden" name="next" value="{h(safe_next)}">
      <label>Passphrase<input type="password" name="password" autocomplete="current-password" required autofocus></label>
      <button style="width:100%;margin-top:8px">Sign in</button>
    </form></section>
    <footer>Protected by single-owner authentication and Supabase RLS. AI jobs execute only on your authorised Mac worker.</footer>
    </main><script>{pwa.CLIENT_SCRIPT}</script></html>"""
