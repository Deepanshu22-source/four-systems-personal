"""Offline checks never open the personal database or submit provider requests."""
from pathlib import Path
import unittest,contracts,database
ROOT=Path(__file__).parent
class WorkspaceChecks(unittest.TestCase):
    def test_drafts(self):
        for k in contracts.rules:
            contracts.validate(k,contracts.example(k),(ROOT/'examples'/(k+'.txt')).read_text())
    def test_bad_quote(self):
        with self.assertRaises(ValueError):
            contracts.validate('study',contracts.example('study'),'No evidence.')
    def test_no_fallback_database(self):
        for name in ('app.py','engine.py','manage.py','ui.py','database.py','git_inspect.py','analytics.py','study_timer.py','practice_paper.py','calendar_ics.py','web_auth.py','wsgi.py','omnibox.py','pwa.py','rules_engine.py','today_view.py'):
            self.assertNotIn('sqlite3',(ROOT/name).read_text())
    def test_remote_settings(self):
        with self.assertRaises(ValueError):
            database.remote('not-a-pooler.test','abcdefghijklmnopqrst','bad')
        cfg=database.remote('aws-0-example.pooler.supabase.com','abcdefghijklmnopqrst',__file__)
        self.assertEqual(cfg['sslmode'],'verify-full')
        self.assertTrue(cfg['user'].startswith('four_systems_app.'))
        with self.assertRaises(RuntimeError):
            database.assert_disposable_test_params({'host':'aws-1-eu-central-2.pooler.supabase.com'})
        database.assert_disposable_test_params({'host':'127.0.0.1'})
    def test_migration_creates_all_tables(self):
        files=sorted((ROOT/'supabase/migrations').glob('[0-9][0-9][0-9]_*.sql'))
        text='\n'.join(f.read_text() for f in files)
        for t in database.TABLES + database.AUTH_TABLES:
            self.assertIn('CREATE TABLE '+t+' ',text)
        mcq=(ROOT/'supabase/migrations/002_mcq_quizzes.sql').read_text()
        self.assertIn("correct_option IN ('A','B','C','D')",mcq)
