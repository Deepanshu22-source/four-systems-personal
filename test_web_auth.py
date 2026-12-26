"""Offline unit tests for single-owner web auth, scrypt hashing, cookies, and fail-closed WSGI."""
from io import BytesIO
import os, unittest
from unittest.mock import patch
import web_auth, wsgi


class WebAuthUnitTests(unittest.TestCase):
    def test_scrypt_password_hash_and_verification(self):
        stored = web_auth.hash_password('CorrectHorseBatteryStaple42!')
        self.assertTrue(stored.startswith('scrypt$'))
        self.assertTrue(web_auth.verify_password('CorrectHorseBatteryStaple42!', stored))
        self.assertFalse(web_auth.verify_password('WrongPassword12345!', stored))
        self.assertFalse(web_auth.verify_password('CorrectHorseBatteryStaple42!', 'invalid'))
        with self.assertRaises(ValueError):
            web_auth.hash_password('short')

    def test_secure_host_cookie_formatting(self):
        secure_cookie = web_auth.build_set_cookie('tok123', secure=True)
        self.assertTrue(secure_cookie.startswith('__Host-fs_session=tok123;'))
        self.assertIn('HttpOnly', secure_cookie)
        self.assertIn('Secure', secure_cookie)
        self.assertIn('SameSite=Lax', secure_cookie)
        self.assertEqual(web_auth.read_session_cookie('__Host-fs_session=tok123', secure=True), 'tok123')

    def test_wsgi_fails_closed_when_auth_hash_missing(self):
        captured = {}
        def start_response(status, headers):
            captured['status'] = status
            captured['headers'] = dict(headers)
        env = {'REQUEST_METHOD': 'GET', 'PATH_INFO': '/study', 'wsgi.input': BytesIO(b'')}
        with patch.dict(os.environ, {'FOUR_SYSTEMS_AUTH_HASH': ''}, clear=False):
            body = b''.join(wsgi.app(env, start_response))
        self.assertTrue(captured['status'].startswith('503'))
        self.assertIn(b'Authentication is not configured', body)

    def test_pwa_manifest_sw_icons_and_private_route_isolation(self):
        import json
        auth_hash = web_auth.hash_password('CorrectHorseBatteryStaple42!')

        def fetch(path):
            captured = {}
            def start_response(status, headers):
                captured['status'] = status
                captured['headers'] = {k.lower(): v for k, v in headers}
            env = {'REQUEST_METHOD': 'GET', 'PATH_INFO': path, 'wsgi.input': BytesIO(b''), 'wsgi.url_scheme': 'https'}
            with patch.dict(os.environ, {'FOUR_SYSTEMS_AUTH_HASH': auth_hash}, clear=False):
                payload = b''.join(wsgi.app(env, start_response))
            return captured['status'], captured['headers'], payload

        # 1. Manifest is valid JSON with standalone display and required icons without requiring session redirect
        st, hdrs, raw_manifest = fetch('/manifest.webmanifest')
        self.assertEqual(st, '200 OK')
        self.assertIn('application/manifest+json', hdrs['content-type'])
        self.assertIn('manifest-src \'self\'', hdrs['content-security-policy'])
        self.assertIn('worker-src \'self\'', hdrs['content-security-policy'])
        manifest = json.loads(raw_manifest.decode('utf-8'))
        self.assertEqual(manifest['display'], 'standalone')
        self.assertEqual(manifest['start_url'], '/today')
        self.assertEqual(manifest['scope'], '/')
        icon_sizes = {(i['sizes'], i.get('purpose')) for i in manifest['icons']}
        self.assertIn(('192x192', 'any'), icon_sizes)
        self.assertIn(('512x512', 'any'), icon_sizes)
        self.assertIn(('512x512', 'maskable'), icon_sizes)

        # 2. Service worker serves root scope and never caches private routes
        st_sw, hdrs_sw, raw_sw = fetch('/sw.js')
        self.assertEqual(st_sw, '200 OK')
        self.assertIn('application/javascript', hdrs_sw['content-type'])
        self.assertEqual(hdrs_sw.get('service-worker-allowed'), '/')
        sw_text = raw_sw.decode('utf-8')
        self.assertIn('/offline.html', sw_text)
        for private_route in ('/study', '/jobs', '/goals.ics', '/media/'):
            self.assertNotIn(f'"{private_route}"', sw_text)

        # 3. Icons and offline fallback serve valid PNG/SVG/HTML bytes
        for png_route in ('/apple-touch-icon.png', '/icon-192.png', '/icon-512.png', '/icon-maskable-512.png', '/favicon.ico'):
            st_p, hdrs_p, raw_p = fetch(png_route)
            self.assertEqual(st_p, '200 OK', png_route)
            self.assertEqual(hdrs_p['content-type'], 'image/png')
            self.assertTrue(raw_p.startswith(b'\x89PNG\r\n\x1a\n'), png_route)

        st_off, _, raw_off = fetch('/offline.html')
        self.assertEqual(st_off, '200 OK')
        self.assertIn(b'Connection unavailable', raw_off)

        # 4. Login HTML embeds manifest, apple-touch-icon, theme-color, and service worker registration
        login_markup = web_auth.login_html('body{}')
        self.assertIn('rel="manifest" href="/manifest.webmanifest"', login_markup)
        self.assertIn('rel="apple-touch-icon"', login_markup)
        self.assertIn('serviceWorker.register(\'/sw.js\'', login_markup)
        self.assertIn('id="pwa-install"', login_markup)
