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
