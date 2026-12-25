"""Post-f0277a9 verification suite: 5 checks on a disposable loopback PostgreSQL cluster with simulated providers (0 live AI calls)."""
import datetime as dt, json, os, secrets, socket, subprocess, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import psycopg
import app, contracts, database, engine, manage, omnibox, providers, setup_db, study_timer

SOURCE = Path(__file__).resolve().parent
PARAMS = None


class RecheckFourSystemsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        engine.BASE = app.BASE = manage.root = self.path
        (self.path / 'style.css').write_text((SOURCE / 'style.css').read_text(encoding='utf-8'), encoding='utf-8')
        (self.path / 'TASKS.md').write_text((SOURCE / 'TASKS.md').read_text(encoding='utf-8'), encoding='utf-8')
        database.assert_disposable_test_params(PARAMS)
        self.db = database.session(PARAMS)
        self.tx = self.db.transaction()
        self.tx.__enter__()
        engine.init(self.db)

    def tearDown(self):
        self.tx.__exit__(RuntimeError, RuntimeError(), None)
        self.db.close()
        engine.BASE = app.BASE = manage.root = SOURCE
        self.temp.cleanup()

    def count(self, sql_query, args=()):
        return self.db.execute(sql_query, args).fetchone()['count']

    def test_1_web_pause_or_zero_daily_limit_stops_new_simulated_calls(self):
        """Baseline check from f0277a9: either a web pause or a 0 daily limit stops new simulated calls."""
        (self.path / 'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only', paused=False, enable=['study'], daily_limit=4,
            route={'study': 'agy', 'build': 'agy', 'create': 'agy', 'review': 'agy'},
        )))
        with self.db.transaction():
            jid = engine.put(self.db, 'study', 'Pause check', (SOURCE / 'examples/study.txt').read_text(), key='rc-pause-1')

        with patch.dict(os.environ, {'FOUR_SYSTEMS_CLOUD': '1'}, clear=False):
            with self.db.transaction():
                app.save(self.db, dict(
                    action='save_mode_controls', mode='antigravity_only', paused='1',
                    daily_limit='4', daily_budget_minutes='90', quiet_hours='23:00-06:30', enable_kinds=['study'],
                ))
        engine.step(self.db, lambda *_: self.fail('Web pause must block launch'), now='2026-12-26T10:00:00+05:30')
        self.assertEqual(self.count('SELECT count(*) FROM calls'), 0)

        with patch.dict(os.environ, {'FOUR_SYSTEMS_CLOUD': '1'}, clear=False):
            with self.db.transaction():
                app.save(self.db, dict(
                    action='save_mode_controls', mode='antigravity_only', paused='0',
                    daily_limit='0', daily_budget_minutes='90', quiet_hours='23:00-06:30', enable_kinds=['study'],
                ))
        engine.step(self.db, lambda *_: self.fail('Zero daily cap must block launch'), now='2026-12-26T10:05:00+05:30')
        self.assertEqual(self.count('SELECT count(*) FROM calls'), 0)
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s', (jid,)).fetchone()['state'], 'Queued')

    def test_2_provider_conflict_between_web_and_mac_holds_jobs_and_smoke_test(self):
        """High p.2 #1: Hold jobs when web and Mac choose different providers (both directions, mixed setup, smoke-test)."""
        # Direction A: Mac enables Study with all local routes on Codex; Web selects Antigravity only -> queue Study
        (self.path / 'settings.json').write_text(json.dumps(dict(
            mode='custom', paused=False, enable=['study'], daily_limit=4, codex_confirmed=True,
            route={'study': 'codex', 'build': 'codex', 'create': 'codex', 'review': 'codex'},
        )))
        with patch.dict(os.environ, {'FOUR_SYSTEMS_CLOUD': '1'}, clear=False):
            with self.db.transaction():
                app.save(self.db, dict(
                    action='save_mode_controls', mode='antigravity_only', paused='0',
                    daily_limit='4', daily_budget_minutes='90', quiet_hours='23:00-06:30', enable_kinds=['study'],
                ))
                jid_a = engine.queue(self.db, 'study', (SOURCE / 'examples/study.txt').read_text())

        called = []
        engine.step(self.db, lambda prov, _: (called.append(prov), contracts.example('study'))[1], now='2026-12-26T11:00:00+05:30')
        self.assertEqual(called, [], 'Conflicting provider must hold job before reserving quota')
        self.assertEqual(self.count('SELECT count(*) FROM calls'), 0)
        row_a = self.db.execute('SELECT state,requested_provider,executed_provider,detail FROM jobs WHERE id=%s', (jid_a,)).fetchone()
        self.assertEqual(row_a['state'], 'Paused')
        self.assertEqual(row_a['requested_provider'], 'agy')
        self.assertEqual(row_a['executed_provider'], '')
        self.assertIn('Study is on hold. The Mac allows Codex and the web requests Antigravity.', row_a['detail'])

        # Smoke test uses the same route check and stays held before quota
        smoke_res, _ = manage.run_smoke_test_command(
            self.db, execute=True, confirmed=True,
            gen=lambda *_: self.fail('Conflicting smoke test must hold before quota'),
            now='2026-12-26T11:02:00+05:30',
        )
        self.assertEqual(smoke_res['launch_delta'], 0)
        self.assertEqual(smoke_res['state'], 'Held')
        self.assertIn('Study is on hold. The Mac allows Codex and the web requests Antigravity.', smoke_res['detail'])

        # Pause or zero cap must still block even after approving route resolution!
        with self.db.transaction():
            app.save(self.db, dict(action='approve_route', id=str(jid_a)))
        with patch.dict(os.environ, {'FOUR_SYSTEMS_CLOUD': '1'}, clear=False):
            with self.db.transaction():
                app.save(self.db, dict(
                    action='save_mode_controls', mode='custom', paused='1',
                    daily_limit='0', daily_budget_minutes='90', quiet_hours='23:00-06:30',
                    enable_kinds=['study'], route_study='codex',
                ))
        engine.step(self.db, lambda *_: self.fail('Pause/zero cap must still block approved route'), now='2026-12-26T11:05:00+05:30')
        self.assertEqual(self.count('SELECT count(*) FROM calls'), 0)

        # Unpause with cap 4 -> runs at most 1 call on codex while preserving requested_provider='agy' in history
        with patch.dict(os.environ, {'FOUR_SYSTEMS_CLOUD': '1'}, clear=False):
            with self.db.transaction():
                app.save(self.db, dict(
                    action='save_mode_controls', mode='custom', paused='0',
                    daily_limit='4', daily_budget_minutes='90', quiet_hours='23:00-06:30',
                    enable_kinds=['study'], route_study='codex',
                ))
        engine.step(self.db, lambda prov, _: (called.append(prov), contracts.example('study'))[1], now='2026-12-26T11:10:00+05:30')
        self.assertEqual(called, ['codex'])
        self.assertEqual(self.count('SELECT count(*) FROM calls'), 1)
        done_a = self.db.execute('SELECT state,requested_provider,executed_provider FROM jobs WHERE id=%s', (jid_a,)).fetchone()
        self.assertEqual(done_a, {'state': 'Draft', 'requested_provider': 'agy', 'executed_provider': 'codex'})

        # Direction B + Mixed setup: Mac allows Study->agy and Build->codex; Web requests Study->codex and Build->codex
        (self.path / 'settings.json').write_text(json.dumps(dict(
            mode='custom', paused=False, enable=['study', 'build'], daily_limit=4, codex_confirmed=True,
            route={'study': 'agy', 'build': 'codex', 'create': 'agy', 'review': 'codex'},
        )))
        with patch.dict(os.environ, {'FOUR_SYSTEMS_CLOUD': '1'}, clear=False):
            with self.db.transaction():
                app.save(self.db, dict(
                    action='save_mode_controls', mode='custom', paused='0',
                    daily_limit='4', daily_budget_minutes='90', quiet_hours='23:00-06:30',
                    enable_kinds=['study', 'build'], route_study='codex', route_build='codex',
                ))
                jid_study_conflict = engine.put(self.db, 'study', 'DirB Study', (SOURCE / 'examples/study.txt').read_text(), key='rc-dirb-study', requested_provider='codex')
                jid_build_ok = engine.put(self.db, 'build', 'Mixed Build OK', (SOURCE / 'examples/build.txt').read_text(), key='rc-mixed-build', requested_provider='codex')

        mixed_calls = []
        engine.step(
            self.db,
            lambda prov, prompt: (mixed_calls.append(prov), contracts.example('build' if 'tasks' in prompt else 'study'))[1],
            now='2026-12-26T11:20:00+05:30',
        )
        # Build (codex == codex) runs once; Study (Mac agy vs Web codex) is held with 0 calls!
        self.assertEqual(mixed_calls, ['codex'])
        row_b = self.db.execute('SELECT state,requested_provider,executed_provider,detail FROM jobs WHERE id=%s', (jid_study_conflict,)).fetchone()
        self.assertEqual(row_b['state'], 'Paused')
        self.assertEqual(row_b['requested_provider'], 'codex')
        self.assertIn('Study is on hold. The Mac allows Antigravity and the web requests Codex.', row_b['detail'])
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s', (jid_build_ok,)).fetchone()['state'], 'Draft')

        # Owner can also cancel the held job while keeping original requested_provider in history
        with self.db.transaction():
            app.save(self.db, dict(action='cancel', id=str(jid_study_conflict)))
        cancelled_b = self.db.execute('SELECT state,requested_provider FROM jobs WHERE id=%s', (jid_study_conflict,)).fetchone()
        self.assertEqual(cancelled_b, {'state': 'Cancelled', 'requested_provider': 'codex'})

    def test_3_invalid_inbox_file_isolated_with_savepoint_and_valid_study_runs(self):
        """High p.2 #2: Isolate invalid inbox files (empty, whitespace, 24000, 24001, 27200 chars) without blocking valid Study."""
        (self.path / 'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only', paused=False, enable=['study', 'build'], daily_limit=4,
            route={'study': 'agy', 'build': 'agy', 'create': 'agy', 'review': 'agy'},
        )))
        with self.db.transaction():
            study_jid = engine.queue(self.db, 'study', (SOURCE / 'examples/study.txt').read_text())

        big_diff = self.path / 'inbox/build/big.diff'
        big_diff.write_text('+' + ('x' * 27199), encoding='utf-8')
        empty_f = self.path / 'inbox/build/empty.diff'
        empty_f.write_text('', encoding='utf-8')
        space_f = self.path / 'inbox/build/spaces.diff'
        space_f.write_text('   \n\t  \n', encoding='utf-8')
        over_by_one = self.path / 'inbox/build/over24001.diff'
        over_by_one.write_text('d' * 24001, encoding='utf-8')
        exact_24000 = self.path / 'inbox/build/exact24000.diff'
        exact_24000.write_text('v' * 24000, encoding='utf-8')
        for f in (big_diff, empty_f, space_f, over_by_one, exact_24000):
            os.utime(f, (1, 1))

        launched_kinds = []
        def fake_gen(prov, prompt):
            if 'tasks' in prompt:
                launched_kinds.append('build')
                return contracts.example('build')
            launched_kinds.append('study')
            return contracts.example('study')

        engine.step(self.db, fake_gen, now='2026-12-26T12:00:00+05:30')

        # Valid queued Study ran once (and valid exact 24,000-char build file queued & ran), while all 4 invalid files left 0 partial records!
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s', (study_jid,)).fetchone()['state'], 'Draft')
        self.assertIn('study', launched_kinds)
        self.assertEqual(self.count('SELECT count(*) FROM sources'), 1)  # ONLY exact24000.diff created a source!
        self.assertEqual(self.count("SELECT count(*) FROM jobs WHERE kind='build'"), 1)
        self.assertEqual(len(big_diff.read_text(encoding='utf-8')), 27200)  # Original file kept intact!

        err_report = (self.path / 'outbox/inbox-errors.txt').read_text(encoding='utf-8')
        for bad_name, bad_len in (('big.diff', '27,200'), ('over24001.diff', '24,001'), ('empty.diff', '0'), ('spaces.diff', '0 non-whitespace')):
            self.assertIn(bad_name, err_report)
            self.assertIn(bad_len, err_report)
            self.assertIn('24,000', err_report)

        # Correcting big.diff (and removing other invalid test files) queues big.diff exactly once on the next scan without truncating
        for f in (empty_f, space_f, over_by_one):
            f.unlink()
        corrected_text = '--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n'
        big_diff.write_text(corrected_text, encoding='utf-8')
        os.utime(big_diff, (2, 2))
        with self.db.transaction():
            engine.scan(self.db)
            engine.scan(self.db)
        self.assertEqual(self.count("SELECT count(*) FROM jobs WHERE kind='build'"), 2)
        newest_build = self.db.execute("SELECT source FROM jobs WHERE kind='build' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(newest_build['source'], corrected_text)

    def test_4_consecutive_days_same_notes_keep_each_days_command_linked_and_reuse_cache(self):
        """Medium p.3 #3: Consecutive days in IST keep each day's command linked to Study+Create and reuse validated outputs."""
        (self.path / 'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only', paused=False, enable=['study', 'create'], daily_limit=6,
            route={'study': 'agy', 'build': 'agy', 'create': 'agy', 'review': 'agy'},
        )))
        cmd_txt = (
            'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
            'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on the mistake beginners make with LEFT JOIN. '
            'I have 45 minutes tomorrow.'
        )
        notes_txt = (
            'An INNER JOIN returns only rows with matching keys in both tables. '
            'A LEFT JOIN keeps every row from the left table and fills unmatched right columns with NULL. '
            'Filtering a right-table column in WHERE drops NULL rows and turns LEFT JOIN into INNER JOIN.'
        )

        # Day 1 (2026-12-25 IST): Preview -> Confirm twice (double-click simulation)
        with patch.object(study_timer, 'now_ist', return_value=study_timer.parse_ts('2026-12-25T15:00:00+05:30')):
            with self.db.transaction():
                p1 = omnibox.submit_command(self.db, cmd_txt, supplied_notes=notes_txt, preview_only=True)
                rev1 = p1['plan']['preview_revision']
                omnibox.confirm_preview_command(self.db, p1['command_id'], rev1)
                omnibox.confirm_preview_command(self.db, p1['command_id'], rev1)
        c1 = p1['command_id']
        self.assertEqual(self.count('SELECT count(*) FROM schedule_slots WHERE command_id=%s', (c1,)), 2)
        self.assertEqual(self.count('SELECT count(*) FROM jobs WHERE command_id=%s', (c1,)), 2)

        # Day 2 (2026-12-26 IST) BEFORE worker runs: Preview -> Confirm twice
        with patch.object(study_timer, 'now_ist', return_value=study_timer.parse_ts('2026-12-26T15:00:00+05:30')):
            with self.db.transaction():
                p2 = omnibox.submit_command(self.db, cmd_txt, supplied_notes=notes_txt, preview_only=True)
                rev2 = p2['plan']['preview_revision']
                omnibox.confirm_preview_command(self.db, p2['command_id'], rev2)
                omnibox.confirm_preview_command(self.db, p2['command_id'], rev2)
        c2 = p2['command_id']
        self.assertNotEqual(c1, c2)
        self.assertEqual(self.count('SELECT count(*) FROM schedule_slots WHERE command_id=%s', (c1,)), 2)
        self.assertEqual(self.count('SELECT count(*) FROM jobs WHERE command_id=%s', (c1,)), 2)
        self.assertEqual(self.count('SELECT count(*) FROM schedule_slots WHERE command_id=%s', (c2,)), 2)
        d2_jobs = app.rows(self.db, 'SELECT id,kind,state FROM jobs WHERE command_id=%s ORDER BY id', (c2,))
        self.assertEqual([j['kind'] for j in d2_jobs], ['study', 'create'])

        # Run worker: Day 1 spends 2 simulated calls (1 Study + 1 Create), Day 2 reuses cache (0 extra calls!)
        sql_study_draft = dict(
            title='DBMS Week 3 · SQL Joins',
            summary='LEFT JOIN keeps unmatched left rows as NULL unless filtered away in WHERE.',
            cards=[
                dict(question='Q1?', answer='A1', quote='An INNER JOIN returns only rows with matching keys'),
                dict(question='Q2?', answer='A2', quote='fills unmatched right columns with NULL'),
                dict(question='Q3?', answer='A3', quote='drops NULL rows and turns LEFT JOIN into INNER JOIN'),
            ],
        )
        sim_calls = []
        def sim_gen(prov, prompt):
            sim_calls.append(prov)
            return contracts.example('create') if 'scenes' in prompt else sql_study_draft

        engine.step(self.db, sim_gen, now='2026-12-26T15:10:00+05:30')
        self.assertEqual(len(sim_calls), 2)

        # Accept Day 1's drafts -> Day 1 becomes Completed, Day 2 stays Active with its own 2 Drafts
        for r in self.db.execute('SELECT id FROM jobs WHERE command_id=%s ORDER BY id', (c1,)).fetchall():
            with self.db.transaction():
                engine.decide(self.db, r['id'], 'accept')
        self.assertEqual(self.db.execute('SELECT state FROM commands WHERE id=%s', (c1,)).fetchone()['state'], 'Completed')
        self.assertEqual(self.db.execute('SELECT state FROM commands WHERE id=%s', (c2,)).fetchone()['state'], 'Active')

        # Day 3 (2026-12-27 IST): Repeat after accepting Day 1's drafts -> reuses validated cache with 0 new model calls!
        with patch.object(study_timer, 'now_ist', return_value=study_timer.parse_ts('2026-12-27T15:00:00+05:30')):
            with self.db.transaction():
                p3 = omnibox.submit_command(self.db, cmd_txt, supplied_notes=notes_txt, preview_only=True)
                rev3 = p3['plan']['preview_revision']
                omnibox.confirm_preview_command(self.db, p3['command_id'], rev3)
                omnibox.confirm_preview_command(self.db, p3['command_id'], rev3)
        c3 = p3['command_id']
        self.assertEqual(self.count('SELECT count(*) FROM schedule_slots WHERE command_id=%s', (c3,)), 2)
        d3_jobs = app.rows(self.db, 'SELECT id,kind,state FROM jobs WHERE command_id=%s ORDER BY id', (c3,))
        self.assertEqual([j['kind'] for j in d3_jobs], ['study', 'create'])
        engine.step(self.db, lambda *_: self.fail('Validated cache reuse must make 0 model calls'), now='2026-12-27T15:05:00+05:30')
        self.assertEqual(len(sim_calls), 2)
        self.assertEqual(self.count('SELECT count(*) FROM jobs WHERE command_id=%s', (c1,)), 2)

    def test_5_parse_whole_time_budget_only_combined_units_and_unclear_wording(self):
        """Medium p.3 #4: Recognize 'only', 'just', combined hours+minutes, keep reel duration separate, ask when unclear."""
        notes = 'LEFT JOIN preserves all left rows even without any right match.'
        cases = (
            ('I have 15 minutes tomorrow.', 15),
            ('I have only 15 minutes tomorrow.', 15),
            ('I have just 15 minutes tomorrow.', 15),
            ('I only have 20 minutes tomorrow.', 20),
            ('I have 1 hour 30 minutes tomorrow.', 90),
            ('I have only 1 hour and 30 minutes tomorrow.', 90),
        )
        for budget_phrase, expected_mins in cases:
            cmd = (
                'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
                'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on LEFT JOIN. '
                + budget_phrase
            )
            plan = omnibox.parse_command(cmd, supplied_notes=notes, now='2026-12-26T10:00:00+05:30')
            self.assertEqual(plan['duration_sec'], 30)
            self.assertEqual(plan['budget_minutes'], expected_mins, f'Failed for {budget_phrase!r}')
            preview_total = sum(s['duration_minutes'] for s in plan['planned_slots'])
            self.assertEqual(preview_total, expected_mins, f'Preview slots {preview_total} != {expected_mins} for {budget_phrase!r}')

        # Verify saved slots in DB also fit for 'I have only 15 minutes' and 'I have 1 hour 30 minutes'
        with patch.object(study_timer, 'now_ist', return_value=study_timer.parse_ts('2026-12-26T10:00:00+05:30')):
            with self.db.transaction():
                r_only15 = omnibox.submit_command(
                    self.db,
                    'I finished DBMS Week 3 on SQL joins. Here are my notes. Prepare revision questions, '
                    'schedule practice tomorrow at 6 pm and draft a 30-second Hinglish reel on LEFT JOIN. I have only 15 minutes tomorrow.',
                    supplied_notes=notes,
                )
                r_90 = omnibox.submit_command(
                    self.db,
                    'I finished PDSA Week 2 on Merge Sort. Here are my notes. Prepare revision questions, '
                    'schedule practice tomorrow at 8 pm and draft a 30-second Hinglish reel on Merge Sort. I have 1 hour 30 minutes tomorrow.',
                    supplied_notes='Merge sort runs in O(n log n) worst-case time.',
                )
            saved_15 = self.db.execute('SELECT coalesce(sum(duration_minutes),0) AS m FROM schedule_slots WHERE command_id=%s', (r_only15['command_id'],)).fetchone()['m']
            saved_90 = self.db.execute('SELECT coalesce(sum(duration_minutes),0) AS m FROM schedule_slots WHERE command_id=%s', (r_90['command_id'],)).fetchone()['m']
            self.assertEqual(saved_15, 15)
            self.assertEqual(saved_90, 90)

            # Unclear budget wording ('I have only a little time tomorrow' / 'I have 15 or 30 minutes') must ask before booking slots!
            with self.db.transaction():
                r_unclear = omnibox.submit_command(
                    self.db,
                    'I finished BDM Week 1 on Balance Sheets. Here are my notes. Prepare revision questions, '
                    'schedule practice tomorrow at 9:45 pm and draft a 30-second Hinglish reel. I have only a little time tomorrow.',
                    supplied_notes='Assets equal liabilities plus equity.',
                )
            self.assertEqual(r_unclear['state'], 'NeedsInput')
            self.assertTrue(r_unclear['plan'].get('budget_unclear'))
            booked_unclear = self.count('SELECT count(*) FROM schedule_slots WHERE command_id=%s', (r_unclear['command_id'],))
            self.assertEqual(booked_unclear, 0)


def run():
    global PARAMS
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        adminpw = secrets.token_urlsafe(32)
        pwfile = base / 'pass'
        pwfile.write_text(adminpw + '\n')
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        directory = str(base / 'testdata')
        subprocess.run(['initdb', '-U', 'postgres', '-D', directory, '-A', 'scram-sha-256', '--pwfile=' + str(pwfile), '--no-locale', '-E', 'UTF8'], check=True, stdout=subprocess.DEVNULL)
        pg = ['pg_ctl', '-D', directory]
        subprocess.run(pg + ['-o', f"-c unix_socket_directories='' -h 127.0.0.1 -p {port}", '-l', str(base / 'pg.log'), 'start'], check=True)
        try:
            admin = dict(host='127.0.0.1', port=port, user='postgres', password=adminpw, dbname='postgres', sslmode='disable')
            with psycopg.connect(**admin) as owner:
                owner.execute('CREATE ROLE anon')
                owner.execute('CREATE ROLE authenticated')
            password = secrets.token_urlsafe(36)
            setup_db.provision(admin, password)
            PARAMS = dict(admin, user=database.ROLE, password=password)
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(RecheckFourSystemsTests)
            if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
                raise SystemExit(1)
        finally:
            subprocess.run(pg + ['-m', 'fast', 'stop'], check=True)


if __name__ == '__main__':
    run()
