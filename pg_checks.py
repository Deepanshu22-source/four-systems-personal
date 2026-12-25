import unittest, tempfile, datetime, json, os, subprocess
from pathlib import Path
from unittest.mock import patch
import engine,app,providers,contracts

SOURCE=engine.BASE
# Only run via local_tests.py against a new temporary PostgreSQL cluster.
PARAMS=None
class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)
        engine.BASE=app.BASE=self.path
        import database
        database.assert_disposable_test_params(PARAMS)
        self.db=database.session(PARAMS)
        self.tx=self.db.transaction()
        self.tx.__enter__()
        engine.init(self.db)
        self.config()
    def tearDown(self):
        self.tx.__exit__(RuntimeError,RuntimeError(),None)
        self.db.close()
        engine.BASE=app.BASE=SOURCE
        self.temp.cleanup()
    def config(self,limit=4,enabled=True):
        cfg=dict(enable=list(engine.rules) if enabled else [],daily_limit=limit)
        (self.path/'settings.json').write_text(json.dumps(cfg))
    def put(self,k):
        with self.db.transaction():
            return engine.queue(self.db,k,(SOURCE/'examples'/(k+'.txt')).read_text())
    def one(self,q):
        return self.db.execute(q).fetchone()['count']
    def test_offline_then_import_all(self):
        self.config(enabled=False)
        ids=[self.put(k) for k in engine.rules]
        self.assertEqual(engine.step(self.db,lambda *_: self.fail()),0)
        self.config()
        responses=iter(map(contracts.example,engine.rules))
        self.assertEqual(engine.step(self.db,lambda *_:next(responses)),4)
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE state='Draft'"),4)
        self.assertEqual(self.one("SELECT count(*) FROM cards"),0)
        with self.db.transaction():
            for i in ids: engine.decide(self.db,i,'accept')
        self.assertEqual(self.one('SELECT count(*) FROM cards'),3)
        self.assertEqual(self.one('SELECT count(*) FROM work'),2)
        self.assertEqual(self.one('SELECT count(*) FROM goals'),1)
        self.assertTrue((self.path/f'outbox/job-{ids[2]}/subtitles.srt').exists())
        with self.assertRaises(ValueError): engine.decide(self.db,ids[0],'accept')
    def test_limit_and_dedupe(self):
        self.config(1)
        self.assertEqual(self.put('study'),self.put('study'))
        self.put('build')
        engine.step(self.db,lambda *_:contracts.example('study'))
        engine.step(self.db,lambda *_:self.fail())
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE state='Queued'"),1)
        self.assertEqual(self.one('SELECT count(*) FROM calls'),1)
    def test_bad_quote_blocks_provider_until_retry(self):
        i=self.put('study')
        self.put('create')
        wrong=contracts.example('study')
        wrong['cards'][0]['quote']='A quote not in my notes'
        engine.step(self.db,lambda *_:wrong)
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE state='Paused'"),1)
        self.assertEqual(engine.step(self.db,lambda *_:self.fail()),1)
        with self.db.transaction(): engine.decide(self.db,i,'retry')
        results=iter([contracts.example('study'),contracts.example('create')])
        engine.step(self.db,lambda *_:next(results))
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE state='Draft'"),2)
    def test_sunday_scheduling(self):
        cfg=dict(weekly=True,enable=['review'])
        with self.db.transaction():
            for day in ['2026-12-27 17:59','2026-12-27 18:01','2026-12-28 09:00']:
                engine.routine(self.db,datetime.datetime.fromisoformat(day),cfg)
        self.assertEqual(self.one('SELECT count(*) FROM jobs'),1)
    def test_input_scan(self):
        f=self.path/'inbox/build/test.txt'
        f.write_text('Only data')
        os.utime(f,(1,1))
        with self.db.transaction():
            engine.scan(self.db)
            engine.scan(self.db)
        self.assertEqual(self.one('SELECT count(*) FROM jobs'),1)
    def test_mixed_credential_guard(self):
        with patch.object(providers,'call',return_value=subprocess.CompletedProcess([],0,'Logged in using API key','')):
            with self.assertRaises(ValueError): providers.status('codex',self.path)
    def test_provider_formats(self):
        expect=contracts.example('build')
        payload=json.dumps(expect)
        def mock(args,*others,**kwargs):
            if 'login' in args: output='Logged in using ChatGPT'
            elif args[0]=='agy': output=json.dumps(dict(status='SUCCESS',response=payload))
            else: output=payload
            return subprocess.CompletedProcess(args,0,output,'')
        with patch.object(providers,'call',side_effect=mock):
            for provider in ['agy','codex']:
                self.assertEqual(providers.generate(provider,'my test'),expect)
    def test_practice_separates_answers(self):
        with self.db.transaction():
            app.save(self.db,dict(action='card',topic='DBMS',question='My question',answer='Hidden answer',notes=''))
            engine.routine(self.db,datetime.datetime(2026,12,27,18,5),engine.DEFAULT)
        folder=self.path/'outbox/practice-2026-12-27'
        self.assertNotIn('Hidden answer',(folder/'questions.txt').read_text())
        self.assertIn('Hidden answer',(folder/'answers.txt').read_text())

    def test_mcq_quiz_hides_answer_until_submission_and_preserves_cards(self):
        import psycopg
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())
        with self.db.transaction():
            app.save(self.db,dict(action='card',topic='DBMS · Keys',question='What is a superkey?',answer='Unique tuple identifier',notes='Lecture 2'))
            card_id=self.db.execute('SELECT id FROM cards').fetchone()['id']
            self.db.execute("UPDATE cards SET due='2026-12-30',streak=2 WHERE id=%s",(card_id,))
            quiz_data=dict(
                action='quiz',
                topic='DBMS · Transactions',
                question='Which ACID property guarantees committed changes survive a crash?',
                choice_a='Atomicity',
                choice_b='Consistency',
                choice_c='Isolation',
                choice_d='Durability',
                correct_option='D',
                explanation='SECRET_EXPLANATION_WAL_DURABILITY',
            )
            app.save(self.db,quiz_data)
            for bad in ('', 'AD', 'E'):
                with self.assertRaises(ValueError):
                    app.save(self.db,{**quiz_data,'correct_option':bad})
            with self.assertRaises(psycopg.errors.CheckViolation):
                with self.db.transaction():
                    self.db.execute(
                        "INSERT INTO quizzes(topic,question,choice_a,choice_b,choice_c,choice_d,correct_option,created) "
                        "VALUES('DBMS','Q?','a','b','c','d','AB','2026-12-24')"
                    )
        quiz_id=self.db.execute('SELECT id FROM quizzes').fetchone()['id']
        before_html=app.render(self.db,'study',{})
        self.assertNotIn('SECRET_EXPLANATION_WAL_DURABILITY',before_html)
        self.assertNotIn('Correct answer: Option D',before_html)

        with self.db.transaction():
            target_wrong=app.save(self.db,dict(action='quiz_attempt',id=str(quiz_id),chosen_option='A'))
            target_right=app.save(self.db,dict(action='quiz_attempt',id=str(quiz_id),chosen_option='D'))
        wrong_id=target_wrong.split('attempt=')[1].split('#')[0]
        right_id=target_right.split('attempt=')[1].split('#')[0]

        after_wrong_html=app.render(self.db,'study',{'attempt':wrong_id})
        self.assertIn('Incorrect — you chose A. Correct answer: Option D (Durability).',after_wrong_html)
        self.assertIn('SECRET_EXPLANATION_WAL_DURABILITY',after_wrong_html)

        after_right_html=app.render(self.db,'study',{'attempt':right_id})
        self.assertIn('Correct — Option D (Durability).',after_right_html)
        self.assertIn('Attempts: 1/2 correct',after_right_html)

        # Revisiting /study without an active attempt parameter keeps the answer hidden again.
        revisit_html=app.render(self.db,'study',{})
        self.assertNotIn('SECRET_EXPLANATION_WAL_DURABILITY',revisit_html)
        self.assertNotIn('Correct answer: Option D',revisit_html)

        # Verify existing recall card and revision date were preserved untouched.
        preserved=self.db.execute('SELECT due,streak FROM cards WHERE id=%s',(card_id,)).fetchone()
        self.assertEqual(preserved,{'due':'2026-12-30','streak':2})

    def test_git_summary_requires_excerpt_selection_before_queueing(self):
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())
        repo=self.path/'demo_exam_repo'
        repo.mkdir()
        subprocess.run(['git','-C',str(repo),'init','-b','main'],check=True,capture_output=True)
        subprocess.run(['git','-C',str(repo),'config','user.email','dev@example.com'],check=True)
        subprocess.run(['git','-C',str(repo),'config','user.name','Dev'],check=True)
        (repo/'retry.py').write_text('def missed(rows):\n    return [r for r in rows if not r.get("correct")]\n')
        subprocess.run(['git','-C',str(repo),'add','retry.py'],check=True)
        subprocess.run(['git','-C',str(repo),'commit','-m','Initial'],check=True,capture_output=True)

        # Modify retry.py, add helpers.py, and create excluded .env + settings.json
        (repo/'retry.py').write_text('def missed(rows):\n    UNIQUE_DIFF_MARKER = False\n    return [r for r in rows if r.get("correct") is UNIQUE_DIFF_MARKER]\n')
        (repo/'helpers.py').write_text('def total(rows):\n    return len(rows)\n')
        (repo/'.env').write_text('SUPABASE_PASS=never_include_me\n')
        (repo/'settings.json').write_text('{"private":true}\n')

        with self.db.transaction():
            app.save(self.db,dict(action='select_repo',repo_path=str(repo)))

        # Step 1: /build shows filenames and change counts first, without diff bodies or excluded file secrets.
        summary_html=app.render(self.db,'build',{})
        self.assertIn('retry.py',summary_html)
        self.assertIn('+2 / -1',summary_html)
        self.assertIn('helpers.py',summary_html)
        self.assertIn('Excluded 2 private/generated file(s)',summary_html)
        self.assertNotIn('UNIQUE_DIFF_MARKER',summary_html)
        self.assertNotIn('never_include_me',summary_html)

        # Step 2: Queueing without selecting any excerpts must fail.
        with self.assertRaises(ValueError):
            app.save(self.db,dict(action='git_build',mode='queue',brief='Review missed()',files=[]))

        # Step 3: Selecting retry.py explicitly queues one Build job with only retry.py's excerpt.
        with self.db.transaction():
            target=app.save(self.db,dict(
                action='git_build',
                mode='queue',
                brief='Ensure skipped None questions are excluded from missed retry.',
                files=['retry.py'],
            ))
        self.assertEqual(target,'/jobs')
        job=self.db.execute("SELECT kind,source,state FROM jobs WHERE kind='build'").fetchone()
        self.assertEqual(job['state'],'Queued')
        self.assertIn('UNIQUE_DIFF_MARKER',job['source'])
        self.assertNotIn('def total(rows):',job['source'])
        self.assertNotIn('never_include_me',job['source'])

    def test_reel_analytics_preview_import_duplicates_and_zero_views(self):
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())
        with self.db.transaction():
            app.save(self.db,dict(
                action='create',title='Overfitting in Hinglish',brief='Practice vs test paper analogy',
                stage='Published',evidence='Posted 48h ago',next_step='Log 48h metrics',
                post_id='reel-overfitting-01',views='',saves='',
            ))
            app.save(self.db,dict(
                action='create',title='Train/Test Split',brief='Keep test set untouched',
                stage='Published',evidence='Just posted',next_step='Wait 48h',
                post_id='reel-split-02',views='',saves='',
            ))

        # Cannot import without previewing first
        with self.assertRaises(ValueError):
            app.save(self.db,dict(action='analytics_import',digest='missing'))

        export_file=self.path/'local_reels_export.json'
        export_file.write_text(json.dumps({
            'posts':[
                {
                    'post_id':'reel-overfitting-01',
                    'observed_at':'2026-12-24T18:00:00+05:30',
                    'views':2000,
                    'saves':12,
                    'watch_time_sec':14200,
                    'shares':19,
                    'follows':5,
                },
                {
                    'post_id':'reel-split-02',
                    'observed_at':'2026-12-24T18:05:00+05:30',
                    'views':0,
                    'saves':0,
                    'window':'0h-check',
                },
            ]
        }))

        # Step 1: Preview leaves database untouched and renders diff + 6.0 saves/1,000 + zero-view safe message
        with self.db.transaction():
            target=app.save(self.db,dict(action='analytics_preview',file_path=str(export_file),json_text=''))
        self.assertEqual(target,'/create?analytics_preview=1#analytics')
        self.assertEqual(self.one('SELECT count(*) FROM reel_metrics'),0)

        preview_html=app.render(self.db,'create',{'analytics_preview':'1'})
        self.assertIn('Pending import preview (nothing saved yet)',preview_html)
        self.assertIn('6.0 saves per 1,000 views',preview_html)
        self.assertIn('0 views (rate pending)',preview_html)
        self.assertIn('watch_time_sec',preview_html)

        # Step 2: Confirm import with matching digest persists snapshots, unknown metrics, and work totals
        digest=json.loads((self.path/'outbox/analytics-preview.json').read_text())['digest']
        with self.db.transaction():
            app.save(self.db,dict(action='analytics_import',digest=digest))
        self.assertEqual(self.one('SELECT count(*) FROM reel_metrics'),2)

        r1=self.db.execute("SELECT views,saves FROM work WHERE post_id='reel-overfitting-01'").fetchone()
        r2=self.db.execute("SELECT views,saves FROM work WHERE post_id='reel-split-02'").fetchone()
        self.assertEqual(r1,{'views':'2000','saves':'12'})
        self.assertEqual(r2,{'views':'0','saves':'0'})

        snap1=self.db.execute("SELECT extra FROM reel_metrics WHERE post_id='reel-overfitting-01'").fetchone()
        self.assertEqual(snap1['extra'],{'watch_time_sec':14200,'shares':19,'follows':5})

        after_html=app.render(self.db,'create',{})
        self.assertIn('6.0 saves per 1,000 views',after_html)
        self.assertIn('0 views logged · rate pending',after_html)

        # Step 3: Re-importing the exact same observation (even expressed in UTC Z) is an idempotent no-op, while a conflict raises ValueError
        dup_utc=json.dumps([{'post_id':'reel-overfitting-01','observed_at':'2026-12-24T12:30:00Z','views':2000,'saves':12,'watch_time_sec':14200,'shares':19,'follows':5}])
        with self.db.transaction():
            app.save(self.db,dict(action='analytics_preview',file_path='',json_text=dup_utc))
        noop_digest=json.loads((self.path/'outbox/analytics-preview.json').read_text())['digest']
        with self.db.transaction():
            app.save(self.db,dict(action='analytics_import',digest=noop_digest))
        self.assertEqual(self.one('SELECT count(*) FROM reel_metrics'),2)

        conflict_utc=json.dumps([{'post_id':'reel-overfitting-01','observed_at':'2026-12-24T12:30:00Z','views':9999,'saves':12}])
        with self.assertRaises(ValueError):
            app.save(self.db,dict(action='analytics_preview',file_path='',json_text=conflict_utc))

    def test_study_timer_midnight_kolkata_and_weekly_summary(self):
        import study_timer
        from workflows import week_summary
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        # Start at 23:30 IST on 2026-12-24 with a 60-minute planned estimate
        with self.db.transaction():
            sid=study_timer.start_session(self.db,'DBMS · Joins & Indexing','60',now='2026-12-24T23:30:00+05:30')
            # Second concurrent timer must be blocked
            with self.assertRaises(ValueError):
                study_timer.start_session(self.db,'PDSA · Graphs','30',now='2026-12-24T23:35:00+05:30')
            # Pause at 23:50 IST (20 min active before midnight)
            study_timer.pause_session(self.db,sid,now='2026-12-24T23:50:00+05:30')
            # Resume after midnight at 00:10 IST on 2026-12-25 (20 min break across midnight excluded)
            study_timer.resume_session(self.db,sid,now='2026-12-25T00:10:00+05:30')
            # Stop at 00:35 IST on 2026-12-25 (25 min active after midnight -> 45 min total)
            total_secs=study_timer.stop_session(self.db,sid,now='2026-12-25T00:35:00+05:30')

        self.assertEqual(total_secs,2700)
        sessions=app.rows(self.db,'SELECT * FROM study_sessions')
        self.assertEqual(len(sessions),1)
        self.assertEqual(sessions[0]['state'],'Completed')
        self.assertEqual(sessions[0]['active_seconds'],2700)
        self.assertEqual(sessions[0]['estimated_minutes'],60)

        # Weekly summary on 2026-12-25 includes full 45 min observed separately from 60 min estimate
        rep_both=week_summary(datetime.date(2026,12,25),[],[],[],[],(),sessions)
        self.assertIn('Observed study time (timer, excluding pauses): 45 min across 1 session(s) (DBMS · Joins & Indexing: 45 min)',rep_both)
        self.assertIn('Planned study estimate (unverified estimate, separate from observed timer): 60 min across 1 session(s)',rep_both)

        # Weekly summary on 2026-12-31 (window 2026-12-25..2026-12-31) includes ONLY the 25 min after Asia/Kolkata midnight
        rep_split=week_summary(datetime.date(2026,12,31),[],[],[],[],(),sessions)
        self.assertIn('Observed study time (timer, excluding pauses): 25 min across 1 session(s) (DBMS · Joins & Indexing: 25 min)',rep_split)

    def test_pdf_inbox_scan_preserves_page_numbers_in_approved_cards(self):
        import shutil
        from test_pdf_pages import build_minimal_pdf
        if not shutil.which('pdftotext'):
            self.skipTest('pdftotext not installed')
        pdf_file=self.path/'inbox/study/dbms_slides.pdf'
        pdf_file.write_bytes(build_minimal_pdf([
            'A superkey uniquely identifies each tuple in a relation.',
            'A candidate key is a minimal superkey in relational theory.',
            'In our table assume student_id is unique across rows.',
        ]))
        os.utime(pdf_file,(1,1))
        with self.db.transaction():
            engine.scan(self.db)
        job=self.db.execute("SELECT id,source FROM jobs WHERE kind='study'").fetchone()
        self.assertIn('[Page 1]',job['source'])
        self.assertIn('[Page 2]',job['source'])
        self.assertIn('[Page 3]',job['source'])

        self.config(limit=1,enabled=True)
        engine.step(self.db,lambda *_:contracts.example('study'))
        with self.db.transaction():
            engine.decide(self.db,job['id'],'accept')
        notes=[r['notes'] for r in self.db.execute('SELECT notes FROM cards ORDER BY id').fetchall()]
        self.assertIn('Evidence (Page 1): A superkey uniquely identifies each tuple',notes[0])
        self.assertIn('Evidence (Page 2): A candidate key is a minimal superkey',notes[1])
        self.assertIn('Evidence (Page 3): assume student_id is unique',notes[2])

    def test_interactive_timed_practice_paper_hides_answers_until_clock_stops(self):
        import practice_paper
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())
        with self.db.transaction():
            app.save(self.db,dict(action='card',topic='DBMS · B+ Trees',question='Why are B+ tree leaves linked?',answer='HIDDEN_BPLUS_RANGE_SCAN_KEY',notes=''))
            app.save(self.db,dict(action='card',topic='DBMS · ACID',question='What does Atomicity guarantee?',answer='HIDDEN_ATOMICITY_ALL_OR_NOTHING_KEY',notes=''))
            cards=app.rows(self.db,'SELECT id FROM cards ORDER BY id')
            # Push second card due date forward so neither due box nor writing view reveals its answer
            self.db.execute("UPDATE cards SET due='2026-12-30',streak=1 WHERE id=%s",(cards[1]['id'],))
            pid=practice_paper.start_paper(self.db,now='2026-12-25T10:00:00+05:30')

        writing_html=app.render(self.db,'study',{})
        self.assertIn('Finish writing & stop clock',writing_html)
        self.assertNotIn('HIDDEN_ATOMICITY_ALL_OR_NOTHING_KEY',writing_html)

        # Finish writing after 7 minutes (420 seconds)
        c1,c2=cards[0]['id'],cards[1]['id']
        with self.db.transaction():
            elapsed=practice_paper.finish_writing(
                self.db,pid,
                {f'response_{c1}':'For fast range queries',f'response_{c2}':'Not sure'},
                now='2026-12-25T10:07:00+05:30',
            )
        self.assertEqual(elapsed,420)

        review_html=app.render(self.db,'study',{})
        self.assertIn('Clock stopped at <b>7 min</b>',review_html)
        self.assertIn('HIDDEN_BPLUS_RANGE_SCAN_KEY',review_html)
        self.assertIn('HIDDEN_ATOMICITY_ALL_OR_NOTHING_KEY',review_html)

        with self.db.transaction():
            score,total=practice_paper.grade_paper(
                self.db,pid,
                {f'grade_{c1}':'yes',f'mistake_{c1}':'',f'grade_{c2}':'no',f'mistake_{c2}':'Forgot rollback rule'},
                today=datetime.date(2026,12,25),
            )
        self.assertEqual((score,total),(1,2))
        graded_html=app.render(self.db,'study',{})
        self.assertIn('Score: 1 / 2',graded_html)
        self.assertIn('7 min',graded_html)

    def test_calendar_ics_export_for_approved_goals_has_no_duplicates_on_reimport(self):
        import calendar_ics
        review_id=self.put('review')
        self.config(limit=1,enabled=True)
        engine.step(self.db,lambda *_:contracts.example('review'))
        with self.db.transaction():
            engine.decide(self.db,review_id,'accept')
            app.save(self.db,dict(action='goal',title='Finish 5 B+ tree split exercises'))
            app.save(self.db,dict(action='export_ics'))

        ics_path=self.path/'outbox/goals.ics'
        self.assertTrue(ics_path.exists())
        first_export=ics_path.read_text(encoding='utf-8')

        # Re-exporting produces the exact same UIDs; importing twice yields zero duplicates
        with self.db.transaction():
            app.save(self.db,dict(action='export_ics'))
        second_export=ics_path.read_text(encoding='utf-8')
        self.assertEqual(first_export,second_export)

        calendar_store={}
        calendar_ics.import_ics_into_calendar(calendar_store,first_export)
        self.assertEqual(len(calendar_store),2)
        calendar_ics.import_ics_into_calendar(calendar_store,second_export)
        self.assertEqual(len(calendar_store),2)

    def test_cloud_wsgi_login_lockout_csrf_and_serverless_analytics_preview(self):
        from io import BytesIO
        from urllib.parse import urlencode
        import database, web_auth, wsgi
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        with self.db.transaction():
            app.save(self.db,dict(action='card',topic='DBMS',question='Confidential card question',answer='Secret answer',notes=''))
            app.save(self.db,dict(
                action='create',title='Cloud Reel',brief='Brief',stage='Published',
                evidence='Posted',next_step='Log',post_id='cloud-reel-1',views='',saves='',
            ))

        pw='StrongOwnerPassphrase2026!'
        pw_hash=web_auth.hash_password(pw)

        class _NoCloseConn:
            def __init__(self, inner): self._inner = inner
            def __getattr__(self, k): return getattr(self._inner, k)
            def close(self): pass

        def call_wsgi(method, path, form_dict=None, cookie='', ip='203.0.113.10', query=''):
            raw_body=urlencode(form_dict or {},doseq=True).encode('utf-8') if form_dict is not None else b''
            env={
                'REQUEST_METHOD':method,
                'PATH_INFO':path,
                'QUERY_STRING':query,
                'CONTENT_LENGTH':str(len(raw_body)),
                'HTTP_COOKIE':cookie,
                'HTTP_X_FORWARDED_FOR':ip,
                'HTTP_X_FORWARDED_PROTO':'https',
                'wsgi.url_scheme':'https',
                'wsgi.input':BytesIO(raw_body),
            }
            meta={}
            def start_resp(status, headers):
                meta['status']=status
                meta['headers']=dict(headers)
            body=b''.join(wsgi.app(env,start_resp)).decode('utf-8')
            return meta['status'], meta['headers'], body

        env_vars={'FOUR_SYSTEMS_AUTH_HASH':pw_hash,'FOUR_SYSTEMS_CSRF_SECRET':'unit-test-csrf-secret','FOUR_SYSTEMS_CLOUD':'1'}
        with patch.dict(os.environ,env_vars,clear=False), patch.object(database,'connect',side_effect=lambda:_NoCloseConn(self.db)):
            # 1. Unauthenticated request redirects to /login and leaks zero private content
            st,hdr,body=call_wsgi('GET','/study')
            self.assertTrue(st.startswith('303'))
            self.assertEqual(hdr['Location'],'/login?next=/study')
            self.assertNotIn('Confidential card question',body)

            # 2. Five wrong password attempts from IP 1 trigger 429 brute-force lockout even on 6th right password
            for _ in range(5):
                st,_,_=call_wsgi('POST','/login',{'password':'WrongPassword999!','next':'/study'},ip='198.51.100.7')
                self.assertTrue(st.startswith('401'))
            st,_,lock_body=call_wsgi('POST','/login',{'password':pw,'next':'/study'},ip='198.51.100.7')
            self.assertTrue(st.startswith('429'))
            self.assertIn('Locked for 15 minutes',lock_body)

            # 3. Valid login from owner's IP sets __Host-fs_session cookie and unlocks /study
            st,hdr,_=call_wsgi('POST','/login',{'password':pw,'next':'/study'},ip='203.0.113.55')
            self.assertTrue(st.startswith('303'))
            set_cookie=hdr['Set-Cookie']
            self.assertTrue(set_cookie.startswith('__Host-fs_session='))
            cookie_pair=set_cookie.split(';',1)[0]

            st,_,study_html=call_wsgi('GET','/study',cookie=cookie_pair)
            self.assertTrue(st.startswith('200'))
            self.assertIn('Confidential card question',study_html)

            # 4. Forged CSRF token on POST /save is rejected with 403
            st,_,_=call_wsgi('POST','/save',{'token':'forged','action':'goal','title':'Attack'},cookie=cookie_pair)
            self.assertTrue(st.startswith('403'))

            # 5. Extract valid HMAC CSRF token and verify serverless H09 analytics preview -> import via web_state (zero disk writes)
            raw_tok=cookie_pair.split('=',1)[1]
            csrf=web_auth.csrf_for_session(web_auth.token_sha256(raw_tok))
            shutil_rm=self.path/'outbox'
            if shutil_rm.exists():
                for child in shutil_rm.iterdir(): child.unlink()
                shutil_rm.rmdir()

            payload=json.dumps([{'post_id':'cloud-reel-1','observed_at':'2026-12-24T18:00:00+05:30','views':2000,'saves':12,'shares':9}])
            st,hdr,_=call_wsgi('POST','/save',{'token':csrf,'action':'analytics_preview','json_text':payload},cookie=cookie_pair)
            self.assertTrue(st.startswith('303'))
            st,_,prev_html=call_wsgi('GET','/create',cookie=cookie_pair,query='analytics_preview=1')
            self.assertIn('6.0 saves per 1,000 views',prev_html)
            saved_digest=self.db.execute("SELECT payload FROM web_state WHERE key='analytics_preview'").fetchone()['payload']['digest']
            st,_,_=call_wsgi('POST','/save',{'token':csrf,'action':'analytics_import','digest':saved_digest},cookie=cookie_pair)
            self.assertTrue(st.startswith('303'))
            self.assertEqual(self.one("SELECT count(*) FROM reel_metrics WHERE post_id='cloud-reel-1'"),1)

            # 6. Sign out all devices revokes active session immediately
            st,_,_=call_wsgi('POST','/logout',{'token':csrf,'all':'1'},cookie=cookie_pair)
            self.assertTrue(st.startswith('303'))
            st,hdr,_=call_wsgi('GET','/study',cookie=cookie_pair)
            self.assertTrue(st.startswith('303'))
            self.assertEqual(hdr['Location'],'/login?next=/study')

    def test_ist_business_date_boundary_and_timestamp_formatting(self):
        import time as _time, study_timer
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())
        old_tz=os.environ.get('TZ')
        os.environ['TZ']='UTC'
        _time.tzset()
        try:
            with self.db.transaction():
                # Card due on 2026-12-25 and a call recorded on 2026-12-25
                self.db.execute(
                    "INSERT INTO cards(topic,notes,question,answer,due) VALUES('DBMS','n','Q25?','A','2026-12-25')"
                )
                jid=engine.put(self.db,'study','Boundary',' Evidence note ')
                self.db.execute("INSERT INTO calls(job,day,provider) VALUES(%s,'2026-12-25','agy')",(jid,))
                sid=study_timer.start_session(self.db,'DBMS · Midnight Check','30',now='2026-12-24T18:10:00Z')
                study_timer.stop_session(self.db,sid,now='2026-12-24T18:25:00Z')
                # Force PostgreSQL session timezone to UTC (matching Supabase cloud connections)
                self.db.execute("SET TIME ZONE 'UTC'")

            # At 18:29 UTC on 24 Dec (= 23:59 IST on 24 Dec): header, summary, due list, and call counter must all say 24 Dec
            with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-24T18:29:00Z')):
                jobs_24=app.render(self.db,'jobs',{})
                rev_24=app.render(self.db,'review',{})
                study_24=app.render(self.db,'study',{})
            self.assertIn('Thu, 24 Dec 2026',jobs_24)
            self.assertIn('0 / 4',jobs_24)
            self.assertIn('Week ending 2026-12-24',rev_24)
            self.assertIn('Due for recall · 0',study_24)
            # Study timer timestamps must render in IST (+05:30), never +00:00, while DB keeps timestamptz
            self.assertNotIn('+00:00',study_24)
            self.assertIn('2026-12-24 23:40:00 IST',study_24)

            # One minute later at 18:30 UTC on 24 Dec (= 00:00 IST on 25 Dec): all 4 views advance together to 25 Dec
            with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-24T18:30:00Z')):
                jobs_25=app.render(self.db,'jobs',{})
                rev_25=app.render(self.db,'review',{})
                study_25=app.render(self.db,'study',{})
            self.assertIn('Fri, 25 Dec 2026',jobs_25)
            self.assertIn('1 / 4',jobs_25)
            self.assertIn('Week ending 2026-12-25',rev_25)
            self.assertIn('Due for recall · 1',study_25)
        finally:
            if old_tz is None: os.environ.pop('TZ',None)
            else: os.environ['TZ']=old_tz
            _time.tzset()

    def test_reel_analytics_reverse_order_noop_future_and_inline_error_preservation(self):
        from io import BytesIO
        from urllib.parse import urlencode
        import database, study_timer, web_auth, wsgi
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T14:00:00+05:30')):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='create',title='Overfitting Reel',brief='Brief',stage='Published',
                    evidence='Posted',next_step='Log',post_id='reel-overfitting-01',views='',saves='',
                ))
                app.save(self.db,dict(
                    action='create',title='Generalisation Reel',brief='Brief 2',stage='Published',
                    evidence='Posted',next_step='Log',post_id='reel-generalisation-02',views='999',saves='77',
                ))
                gid=self.db.execute("SELECT id FROM work WHERE post_id='reel-generalisation-02'").fetchone()['id']
                # Simulate a pre-existing future-dated sample observation from before the fix
                self.db.execute(
                    "INSERT INTO reel_metrics(work_id,post_id,observed_at,views,saves,extra,created) "
                    "VALUES(%s,'reel-generalisation-02','2026-12-26T18:05:00+05:30',999,77,'{}'::jsonb,'2026-12-25')",
                    (gid,),
                )

            pw='StrongOwnerPassphrase2026!'
            pw_hash=web_auth.hash_password(pw)
            class _NoCloseConn:
                def __init__(self, inner): self._inner = inner
                def __getattr__(self, k): return getattr(self._inner, k)
                def close(self): pass

            def call_wsgi(method, path, form_dict=None, cookie='', query=''):
                raw_body=urlencode(form_dict or {},doseq=True).encode('utf-8') if form_dict is not None else b''
                env={
                    'REQUEST_METHOD':method,'PATH_INFO':path,'QUERY_STRING':query,
                    'CONTENT_LENGTH':str(len(raw_body)),'HTTP_COOKIE':cookie,
                    'HTTP_X_FORWARDED_FOR':'203.0.113.88','HTTP_X_FORWARDED_PROTO':'https',
                    'wsgi.url_scheme':'https','wsgi.input':BytesIO(raw_body),
                }
                meta={}
                def start_resp(status, headers):
                    meta['status']=status; meta['headers']=dict(headers)
                body=b''.join(wsgi.app(env,start_resp)).decode('utf-8')
                return meta['status'], meta['headers'], body

            env_vars={'FOUR_SYSTEMS_AUTH_HASH':pw_hash,'FOUR_SYSTEMS_CSRF_SECRET':'unit-test-csrf-secret','FOUR_SYSTEMS_CLOUD':'1'}
            with patch.dict(os.environ,env_vars,clear=False), patch.object(database,'connect',side_effect=lambda:_NoCloseConn(self.db)):
                _,hdr,_=call_wsgi('POST','/login',{'password':pw,'next':'/create'})
                cookie=hdr['Set-Cookie'].split(';',1)[0]
                csrf=web_auth.csrf_for_session(web_auth.token_sha256(cookie.split('=',1)[1]))

                # 1. Pre-existing future-dated snapshot is quarantined from live weekly results
                live_rep=app.summary(self.db)
                self.assertNotIn('999',live_rep)
                _, _, create_init=call_wsgi('GET','/create',cookie=cookie)
                self.assertIn('Quarantined',create_init)

                # 2. Import newest observation first (2000 views, 12 saves on 24 Dec)
                newest=json.dumps([{'post_id':'reel-overfitting-01','observed_at':'2026-12-24T18:00:00+05:30','views':2000,'saves':12}])
                st,_,_=call_wsgi('POST','/save',{'token':csrf,'action':'analytics_preview','json_text':newest},cookie=cookie)
                self.assertTrue(st.startswith('303'))
                dig1=self.db.execute("SELECT payload FROM web_state WHERE key='analytics_preview'").fetchone()['payload']['digest']
                call_wsgi('POST','/save',{'token':csrf,'action':'analytics_import','digest':dig1},cookie=cookie)

                # 3. Repeated identical import reaches preview cleanly as a no-op (no HTTP 400!)
                st,_,_=call_wsgi('POST','/save',{'token':csrf,'action':'analytics_preview','json_text':newest},cookie=cookie)
                self.assertTrue(st.startswith('303'))
                _,_,noop_html=call_wsgi('GET','/create',cookie=cookie,query='analytics_preview=1')
                self.assertIn('Already recorded (no-op)',noop_html)
                self.assertIn('reel-overfitting-01',noop_html)

                # 4. Reverse arrival order: previewing an OLDER snapshot (1000 views, 9 saves on 23 Dec) keeps current metrics at 2000 / 12
                older=json.dumps([{'post_id':'reel-overfitting-01','observed_at':'2026-12-23T18:00:00+05:30','views':1000,'saves':9}])
                st,_,_=call_wsgi('POST','/save',{'token':csrf,'action':'analytics_preview','json_text':older},cookie=cookie)
                self.assertTrue(st.startswith('303'))
                _,_,older_html=call_wsgi('GET','/create',cookie=cookie,query='analytics_preview=1')
                self.assertNotIn('2000 → <b>1000</b>',older_html)
                self.assertIn('Current reel metrics unchanged',older_html)
                self.assertIn('2000 views · 12 saves',older_html)
                dig2=self.db.execute("SELECT payload FROM web_state WHERE key='analytics_preview'").fetchone()['payload']['digest']
                call_wsgi('POST','/save',{'token':csrf,'action':'analytics_import','digest':dig2},cookie=cookie)
                stored_reel=self.db.execute("SELECT views,saves FROM work WHERE post_id='reel-overfitting-01'").fetchone()
                self.assertEqual(stored_reel,{'views':'2000','saves':'12'})
                self.assertEqual(self.one("SELECT count(*) FROM reel_metrics WHERE post_id='reel-overfitting-01'"),2)

                # 5. Future-dated observation (27 Dec) fails with inline HTML message naming post & timestamp and retains user JSON
                future_raw=json.dumps([{'post_id':'reel-overfitting-01','observed_at':'2026-12-27T18:00:00+05:30','views':3000,'saves':20,'marker':'RETAIN_MY_JSON_42'}])
                st,_,err_html=call_wsgi('POST','/save',{'token':csrf,'action':'analytics_preview','json_text':future_raw},cookie=cookie)
                self.assertTrue(st.startswith('400'))
                self.assertIn('Future observation rejected for reel-overfitting-01',err_html)
                self.assertIn('2026-12-27T18:00:00+05:30',err_html)
                self.assertIn('RETAIN_MY_JSON_42',err_html)
                self.assertNotIn('24,000 character limit',err_html)

    def test_provider_route_conflict_worker_heartbeat_and_validation_vs_calls(self):
        import study_timer
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        # 1. Queue a Build job while configured for 'codex', then switch worker route to 'agy'
        (self.path/'settings.json').write_text(json.dumps(dict(
            enable=['study','build','create','review'],
            daily_limit=4,
            route={'study':'agy','build':'codex','create':'agy','review':'codex'},
        )))
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T10:00:00+05:30')):
            with self.db.transaction():
                jid=engine.queue(self.db,'build',(SOURCE/'examples/build.txt').read_text())

            # Change worker config to all-'agy'
            (self.path/'settings.json').write_text(json.dumps(dict(
                enable=['study','build','create','review'],
                daily_limit=4,
                route={'study':'agy','build':'agy','create':'agy','review':'agy'},
            )))
            invoked=[]
            def fake_gen(prov, prompt):
                invoked.append(prov)
                return contracts.example('build')

            # Running step once MUST hold the conflicting job without invoking 'agy' or overwriting requested_provider
            engine.step(self.db,fake_gen)
            self.assertEqual(invoked,[])
            self.assertEqual(self.one('SELECT count(*) FROM calls'),0)
            held=self.db.execute('SELECT state,provider,requested_provider,executed_provider,detail FROM jobs WHERE id=%s',(jid,)).fetchone()
            self.assertEqual(held['state'],'Paused')
            self.assertEqual(held['requested_provider'],'codex')
            self.assertEqual(held['executed_provider'],'')
            self.assertIn('Route conflict',held['detail'])

            jobs_conflict_html=app.render(self.db,'jobs',{})
            self.assertIn('Approve switch to agy',jobs_conflict_html)

            # Explicit user approval allows execution on 'agy' while preserving BOTH route fields
            with self.db.transaction():
                app.save(self.db,dict(action='approve_route',id=str(jid)))
            engine.step(self.db,fake_gen)
            self.assertEqual(invoked,['agy'])
            self.assertEqual(self.one('SELECT count(*) FROM calls'),1)
            done_job=self.db.execute('SELECT state,requested_provider,executed_provider FROM jobs WHERE id=%s',(jid,)).fetchone()
            self.assertEqual(done_job,{'state':'Draft','requested_provider':'codex','executed_provider':'agy'})

            # 2. Local validation failure (secret pattern) must NOT count in calls or invoke provider
            with self.db.transaction():
                bad_id=engine.queue(self.db,'build','Review config: api_key = secret_token_12345')
            engine.step(self.db,lambda *_: self.fail('Provider must not run on local validation hold'))
            self.assertEqual(self.one('SELECT count(*) FROM calls'),1)
            self.assertEqual(self.one('SELECT count(*) FROM validation_holds'),1)
            bad_row=self.db.execute('SELECT state,executed_provider FROM jobs WHERE id=%s',(bad_id,)).fetchone()
            self.assertEqual(bad_row,{'state':'Paused','executed_provider':''})

        # 3. Cloud view reflects synced Mac worker routes/version when fresh, and warns when worker heartbeat is stale
        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T10:05:00+05:30')):
                fresh_cloud_html=app.render(self.db,'jobs',{})
            self.assertIn('Build · agy',fresh_cloud_html)
            self.assertIn('1 / 4 provider invocations today (IST)',fresh_cloud_html)
            self.assertIn('1 local validation hold',fresh_cloud_html)
            self.assertIn('Mac worker active',fresh_cloud_html)

            with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T10:45:00+05:30')):
                stale_cloud_html=app.render(self.db,'jobs',{})
            self.assertIn('Mac worker offline or delayed',stale_cloud_html)

    def test_weekly_priority_dedupe_backlog_draft_links_and_job_char_counter(self):
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        # 1. Pre-populate an existing open commitment that matches the review draft's recommendation + 2 other active goals
        sample_review=contracts.example('review')
        matching_goal=sample_review['goals'][0]
        with self.db.transaction():
            app.save(self.db,dict(action='goal',title=matching_goal))
            app.save(self.db,dict(action='goal',title='Solve 5 DBMS B+ tree split exercises'))
            app.save(self.db,dict(action='goal',title='Record 30s overfitting Hinglish hook'))

        # Queue and generate a Build draft and a Review draft with 3 recommended goals (1 duplicate + 2 new)
        multi_review=dict(sample_review,goals=[
            matching_goal,
            'DBMS B+ tree split exercises and indexing drill',
            'Ship practice paper timer edge-case test',
        ])
        build_id=self.put('build')
        rev_id=self.put('review')
        self.config(limit=4,enabled=True)
        answers=iter([contracts.example('build'),multi_review])
        engine.step(self.db,lambda *_:next(answers))

        # 2. Jobs page renders visible 24,000 character limit, review context consumption, and goal merge preview
        jobs_html=app.render(self.db,'jobs',{})
        self.assertIn('maxlength="24000"',jobs_html)
        self.assertIn('characters remaining',jobs_html)
        self.assertIn('Review prepends',jobs_html)
        self.assertIn('Preview commitments before accepting',jobs_html)
        self.assertIn('Already open',jobs_html)
        self.assertIn('Overlaps',jobs_html)

        # 3. Accepting both jobs must NOT duplicate matching_goal, and excess open commitments (>3) go to Backlog
        with self.db.transaction():
            engine.decide(self.db,build_id,'accept')
            engine.decide(self.db,rev_id,'accept')

        matching_rows=self.db.execute("SELECT count(*) AS count FROM goals WHERE done=0 AND lower(title)=lower(%s)",(matching_goal,)).fetchone()['count']
        self.assertEqual(matching_rows,1)
        active_top3=self.one("SELECT count(*) FROM goals WHERE done=0 AND priority=1")
        backlog_cnt=self.one("SELECT count(*) FROM goals WHERE done=0 AND priority=0")
        self.assertLessEqual(active_top3,3)
        self.assertGreaterEqual(backlog_cnt,1)

        # 4. Review view separates Current weekly priorities (max 3) from Backlog, and dates historical snapshots
        rev_live_html=app.render(self.db,'review',{})
        self.assertIn('Current weekly priorities',rev_live_html)
        self.assertIn('Backlog',rev_live_html)
        saved_rev_id=self.db.execute('SELECT id FROM reviews ORDER BY id DESC LIMIT 1').fetchone()['id']
        rev_old_html=app.render(self.db,'review',{'id':str(saved_rev_id)})
        self.assertIn('Historical snapshot',rev_old_html)

        # 5. Build links accepted feature directly to authenticated job draft (including legacy outbox/job-N text!)
        build_html=app.render(self.db,'build',{})
        self.assertIn(f'/jobs?open={build_id}#job-{build_id}',build_html)
        self.assertIn(f'Open draft (#{build_id})',build_html)
        opened_jobs_html=app.render(self.db,'jobs',{'open':str(build_id)})
        self.assertIn('<details open><summary>Read draft</summary>',opened_jobs_html)

    def test_dbms_sql_joins_omnibox_end_to_end_conflict_missing_notes_and_partial_retry(self):
        import omnibox, study_timer
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())
        # Keep worker asleep (local_only) first to prove slot reservation & single-source capture work while offline!
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='local_only',
            enable=[],
            daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        sql_cmd=(
            'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
            'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on the mistake beginners make with LEFT JOIN. '
            'I have 45 minutes tomorrow.'
        )
        sql_notes=(
            'An INNER JOIN returns only rows with matching keys in both tables. '
            'A LEFT JOIN keeps every row from the left table and fills unmatched right columns with NULL. '
            'Filtering a right-table column in WHERE drops NULL rows and turns LEFT JOIN into INNER JOIN.'
        )

        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T16:00:00+05:30')):
            with self.db.transaction():
                res1=omnibox.submit_command(self.db,sql_cmd,supplied_notes=sql_notes)
                # Second identical submission must NOT duplicate source, slots, or jobs
                res2=omnibox.submit_command(self.db,sql_cmd,supplied_notes=sql_notes)
            self.assertFalse(res1['deduplicated'])
            self.assertTrue(res2['deduplicated'])
            self.assertEqual(res1['command_id'],res2['command_id'])

            self.assertEqual(self.one('SELECT count(*) FROM sources'),1)
            self.assertEqual(self.one('SELECT count(*) FROM schedule_slots'),2)
            # Zero Build jobs created! Only Study + Create queued
            self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='build'"),0)
            self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='study'"),1)
            self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='create'"),1)

            slots=app.rows(self.db,'SELECT duration_minutes,title FROM schedule_slots ORDER BY starts_at')
            self.assertEqual([s['duration_minutes'] for s in slots],[30,15])

            # Wake worker: simulate Study succeeding while Create initially fails -> PartialFailure retains Study!
            (self.path/'settings.json').write_text(json.dumps(dict(
                mode='antigravity_only',
                enable=['study','build','create','review'],
                daily_limit=4,
                route={'study':'agy','build':'agy','create':'agy','review':'agy'},
            )))
            sql_study_draft=dict(
                title='DBMS Week 3 · SQL Joins',
                summary='LEFT JOIN keeps unmatched left rows as NULL unless filtered away in WHERE.',
                cards=[
                    dict(question='What rows does INNER JOIN return?',answer='Only rows with matching keys in both tables.',quote='An INNER JOIN returns only rows with matching keys'),
                    dict(question='How does LEFT JOIN handle unmatched right rows?',answer='Keeps every left row and fills right columns with NULL.',quote='fills unmatched right columns with NULL'),
                    dict(question='Why does WHERE r.col > 0 break LEFT JOIN?',answer='It drops NULL right rows, turning it into INNER JOIN.',quote='drops NULL rows and turns LEFT JOIN into INNER JOIN'),
                ],
            )
            call_num={'n':0}
            def partial_gen(prov, prompt):
                call_num['n']+=1
                if call_num['n']==1:
                    return sql_study_draft
                raise ValueError('Simulated transient CLI failure on reel')

            engine.step(self.db,partial_gen)
            cmd_row=self.db.execute('SELECT state FROM commands WHERE id=%s',(res1['command_id'],)).fetchone()
            self.assertEqual(cmd_row['state'],'PartialFailure')
            study_job=self.db.execute("SELECT id,state FROM jobs WHERE kind='study'").fetchone()
            create_job=self.db.execute("SELECT id,state FROM jobs WHERE kind='create'").fetchone()
            self.assertEqual(study_job['state'],'Draft')
            self.assertEqual(create_job['state'],'Paused')

            # Retry ONLY failed Create step and approve both drafts
            with self.db.transaction():
                engine.decide(self.db,create_job['id'],'retry')
            engine.step(self.db,lambda *_:contracts.example('create'))
            with self.db.transaction():
                engine.decide(self.db,study_job['id'],'accept')
                engine.decide(self.db,create_job['id'],'accept')

            self.assertEqual(self.one('SELECT count(*) FROM cards WHERE course=%s' % "'DBMS'"),3)
            today_html=app.render(self.db,'today',{})
            self.assertIn('DBMS Week 3',today_html)
            self.assertIn('30m',today_html)
            self.assertIn('15m',today_html)
            self.assertIn('Optional exam-app suggestion (not queued)',today_html)

            # Conflict check: requesting another slot at 2026-12-26 7:00 pm does NOT move existing 7 pm slots
            with self.db.transaction():
                conf_res=omnibox.submit_command(
                    self.db,
                    'Finished PDSA Week 2 on Merge Sort. Schedule practice tomorrow at 7 pm.',
                    supplied_notes='Merge sort divides the array in half and merges in O(n log n) worst-case time.',
                )
            self.assertIsNotNone(conf_res['plan']['conflict'])
            # Existing 2 slots stay untouched until owner accepts suggested alternative
            self.assertEqual(self.one('SELECT count(*) FROM schedule_slots'),2)
            with self.db.transaction():
                omnibox.accept_conflict_alternative(self.db,conf_res['command_id'])
            self.assertEqual(self.one('SELECT count(*) FROM schedule_slots'),3)

            # Missing notes check: reserves non-conflicting 9 pm slot immediately and asks once for notes
            with self.db.transaction():
                miss_res=omnibox.submit_command(
                    self.db,
                    'Finished BDM Week 1 on Balance Sheets. Here are my notes. Schedule practice tomorrow at 9 pm.',
                    supplied_notes='',
                )
            self.assertEqual(miss_res['state'],'NeedsInput')
            self.assertEqual(self.one('SELECT count(*) FROM schedule_slots'),4)

    def test_study_tutor_split_selective_approval_learning_mode_and_double_weekly_review(self):
        import calendar_ics, datetime as dt
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        # 1. Long >24k lecture intake splits cleanly without losing the final section
        long_notes=('Section A: A superkey uniquely identifies each tuple.\n\n' * 450) + 'FINAL_SECTION_MARKER: B+ tree leaves are linked.'
        self.assertGreater(len(long_notes),24000)
        with self.db.transaction():
            app.save(self.db,dict(
                action='study_intake',course='DBMS',week_label='Week 4',
                lecture_title='Keys and B+ Trees',notes_text=long_notes,auto_split='1',
            ))
        queued_sources=[r['source'] for r in self.db.execute("SELECT source FROM jobs WHERE kind='study' ORDER BY id").fetchall()]
        self.assertGreaterEqual(len(queued_sources),2)
        self.assertTrue(any('FINAL_SECTION_MARKER' in s for s in queued_sources))

        # 2. Rich Study draft with 3 cards + 1 MCQ supports selective per-item approval (2 of 3 cards + 1 MCQ)
        first_jid=self.db.execute("SELECT id FROM jobs WHERE kind='study' ORDER BY id LIMIT 1").fetchone()['id']
        rich_draft=dict(
            title='DBMS Week 4 · Keys',
            summary='Superkeys identify rows uniquely.',
            cards=[
                dict(question='Q1 superkey?',answer='A1',quote='A superkey uniquely identifies each tuple',hint='Row uniqueness'),
                dict(question='Q2 skip me?',answer='A2',quote='Section A: A superkey uniquely identifies'),
                dict(question='Q3 keep me?',answer='A3',quote='uniquely identifies each tuple'),
            ],
            mcqs=[dict(
                question='What identifies each tuple uniquely?',
                choice_a='Superkey',choice_b='Foreign key',choice_c='Null key',choice_d='View',
                correct_option='A',explanation='By definition of superkey.',
            )],
        )
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',enable=['study','review'],daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        engine.step(self.db,lambda *_:rich_draft)
        with self.db.transaction():
            app.save(self.db,dict(action='accept',id=str(first_jid),study_preview='1',card_idx=['0','2'],mcq_idx=['0']))
        self.assertEqual(self.one('SELECT count(*) FROM cards'),2)
        self.assertEqual(self.one('SELECT count(*) FROM quizzes'),1)

        # 3. Learning mode records student's own attempt, staged hints render, and repeat miss increments miss_count
        study_html=app.render(self.db,'study',{})
        self.assertIn('Hint stage 1',study_html)
        self.assertIn('Write your own explanation or attempt first',study_html)
        cid=self.db.execute('SELECT id FROM cards ORDER BY id LIMIT 1').fetchone()['id']
        with self.db.transaction():
            app.save(self.db,dict(action='grade',id=str(cid),grade='no',own_attempt='My first try',mistake='Confused minimal with composite'))
        c_after=self.db.execute('SELECT miss_count,last_misconception FROM cards WHERE id=%s',(cid,)).fetchone()
        self.assertEqual(c_after['miss_count'],1)
        self.assertEqual(c_after['last_misconception'],'Confused minimal with composite')

        # 4. Running the scheduled weekly review TWICE produces ONE scheduled job and ZERO duplicate accepted goals; manual revision stays distinguishable
        cfg_wk=dict(mode='antigravity_only',paused=False,weekly=True,enable=['review'],route={'study':'agy','build':'agy','create':'agy','review':'agy'})
        with self.db.transaction():
            engine.routine(self.db,dt.datetime(2026,12,27,18,15),cfg_wk)
            engine.routine(self.db,dt.datetime(2026,12,27,19,0),cfg_wk)
        rev_jobs=app.rows(self.db,"SELECT id FROM jobs WHERE kind='review'")
        self.assertEqual(len(rev_jobs),1)
        engine.step(self.db,lambda *_:contracts.example('review'))
        with self.db.transaction():
            engine.decide(self.db,rev_jobs[0]['id'],'accept')
            # Manual reflection saved alongside accepted AI review stays distinguishable by origin
            app.save(self.db,dict(action='reflection',reflection='Manual Sunday reflection: 5h free next week.'))
            # Re-submitting identical goal text does not create a duplicate
            app.save(self.db,dict(action='goal',title=contracts.example('review')['goals'][0]))
            app.save(self.db,dict(action='protect_focus',focus_title='DBMS Joins Deep Work'))
            app.save(self.db,dict(action='export_ics'))

        self.assertEqual(self.one('SELECT count(*) FROM goals WHERE done=0'),1)
        origins={r['origin'] for r in self.db.execute('SELECT origin FROM reviews').fetchall()}
        self.assertEqual(origins,{'accepted_ai','manual'})

        ics_txt=(self.path/'outbox/goals.ics').read_text(encoding='utf-8')
        self.assertIn('TZID=Asia/Kolkata',ics_txt)
        cal={}
        calendar_ics.import_ics_into_calendar(cal,ics_txt)
        calendar_ics.import_ics_into_calendar(cal,ics_txt)
        self.assertEqual(len(cal),2)

    def test_build_fixed_test_runner_create_csv_conflict_and_offline_local_mode(self):
        import sys, git_inspect, providers, study_timer
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        # 1. Build fixed test command blocks shell injection & inline eval, runs failing repo test, blocks Shipped, and loop-guards diagnostics
        for unsafe in ('python3 -m unittest; echo pwned', 'python3 -c "import os"', 'bash -c ls'):
            with self.assertRaises(ValueError):
                git_inspect.validate_fixed_test_command(unsafe)

        repo=self.path/'trusted_exam_repo'
        repo.mkdir()
        subprocess.run(['git','-C',str(repo),'init','-b','main'],check=True,capture_output=True)
        subprocess.run(['git','-C',str(repo),'config','user.email','dev@example.com'],check=True)
        subprocess.run(['git','-C',str(repo),'config','user.name','Dev'],check=True)
        (repo/'test_retry.py').write_text(
            'import unittest\nclass T(unittest.TestCase):\n    def test_fail(self): self.assertEqual(1, 2)\n'
        )
        subprocess.run(['git','-C',str(repo),'add','test_retry.py'],check=True)
        subprocess.run(['git','-C',str(repo),'commit','-m','Failing test'],check=True,capture_output=True)

        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T17:00:00+05:30')):
            with self.db.transaction():
                app.save(self.db,dict(action='select_repo',repo_path=str(repo)))
                app.save(self.db,dict(action='save_trusted_test_cmd',trusted_test_cmd=f'{sys.executable} -m unittest'))
                b_dest=app.save(self.db,dict(
                    action='build',title='Retry missed exam items',brief='Return only False flags',
                    stage='In progress',evidence='',next_step='Run tests',
                ))
                bid=int(b_dest.split('id=')[1])
                app.save(self.db,dict(action='run_trusted_tests',id=str(bid)))

            b_row=self.db.execute('SELECT stage,evidence,meta FROM work WHERE id=%s',(bid,)).fetchone()
            self.assertEqual(b_row['stage'],'In progress')
            self.assertFalse(b_row['meta']['last_test_run']['ok'])
            self.assertIn('FAILED',b_row['evidence'])

            # Failed test must NOT be allowed to transition to Shipped
            with self.assertRaises(ValueError):
                app.save(self.db,dict(
                    action='build',id=str(bid),title='Retry missed exam items',brief='Return only False flags',
                    stage='Shipped',evidence=b_row['evidence'],next_step='',
                ))

            # First diagnostic draft succeeds; immediate duplicate diagnostic draft hits loop guard
            with self.db.transaction():
                app.save(self.db,dict(action='diagnose_test_failure',id=str(bid)))
            with self.assertRaisesRegex(ValueError,'loop guard'):
                app.save(self.db,dict(action='diagnose_test_failure',id=str(bid)))

            # 2. Create: Published reel schedules 48h reminder, CSV import + conflict comparison + cancel + older backfill
            with self.db.transaction():
                c_dest=app.save(self.db,dict(
                    action='create',title='LEFT JOIN NULL trap',brief='30s Roman Hinglish',
                    stage='Published',evidence='Posted',next_step='Check 48h',post_id='reel-leftjoin-01',views='',saves='',
                ))
                cid=int(c_dest.split('id=')[1])
            self.assertEqual(self.one("SELECT count(*) FROM schedule_slots WHERE slot_kind='metrics_48h' AND work_id=%s" % cid),1)

            csv_2000='post_id,observed_at,views,saves,shares,follows,window\nreel-leftjoin-01,2026-12-24T18:00:00+05:30,2000,12,18,4,48h\n'
            with self.db.transaction():
                app.save(self.db,dict(action='analytics_preview',json_text=csv_2000,allow_conflict_review='1'))
                # Cancel leaves recorded values untouched
                app.save(self.db,dict(action='analytics_preview',cancel='1'))
            self.assertEqual(self.one("SELECT count(*) FROM reel_metrics WHERE post_id='reel-leftjoin-01'"),0)

            with self.db.transaction():
                app.save(self.db,dict(action='analytics_preview',json_text=csv_2000,allow_conflict_review='1'))
            dig=json.loads((self.path/'outbox/analytics-preview.json').read_text())['digest']
            with self.db.transaction():
                app.save(self.db,dict(action='analytics_import',digest=dig))

            # Conflicting value at same instant shows comparison table & Keep leaves 2000 untouched
            csv_conflict='post_id,observed_at,views,saves\nreel-leftjoin-01,2026-12-24T18:00:00+05:30,2500,19\n'
            with self.db.transaction():
                app.save(self.db,dict(action='analytics_preview',json_text=csv_conflict,allow_conflict_review='1'))
            conf_html=app.render(self.db,'create',{'analytics_preview':'1'})
            self.assertIn('Conflicting values at same instant',conf_html)
            conf_dig=json.loads((self.path/'outbox/analytics-preview.json').read_text())['digest']
            # Importing without picking Keep/Replace raises ValueError
            with self.assertRaises(ValueError):
                app.save(self.db,dict(action='analytics_import',digest=conf_dig))
            with self.db.transaction():
                app.save(self.db,dict(action='analytics_import',digest=conf_dig,conflict_decision_0='keep'))

            # Backfilling an older 1000-view snapshot keeps current view count at 2000
            csv_older='post_id,observed_at,views,saves\nreel-leftjoin-01,2026-12-23T18:00:00+05:30,1000,9\n'
            with self.db.transaction():
                app.save(self.db,dict(action='analytics_preview',json_text=csv_older,allow_conflict_review='1'))
            old_dig=json.loads((self.path/'outbox/analytics-preview.json').read_text())['digest']
            with self.db.transaction():
                app.save(self.db,dict(action='analytics_import',digest=old_dig))
            cur_reel=self.db.execute("SELECT views,saves FROM work WHERE id=%s",(cid,)).fetchone()
            self.assertEqual(cur_reel,{'views':'2000','saves':'12'})

            # 3. Scenario 5: Disable generation & simulate both providers unavailable — local features + local media preview continue, new AI waits
            (self.path/'settings.json').write_text(json.dumps(dict(
                mode='local_only',paused=True,enable=[],daily_limit=4,
                route={'study':'agy','build':'codex','create':'agy','review':'codex'},
            )))
            with patch.object(providers,'generate',side_effect=RuntimeError('Both providers offline')):
                with self.db.transaction():
                    sample_create_id=engine.put(self.db,'create','Offline sample',(SOURCE/'examples/create.txt').read_text(),demo=True)
                    wait_job_id=engine.queue(self.db,'study',(SOURCE/'examples/study.txt').read_text())
                    app.save(self.db,dict(action='card',topic='PDSA · Graphs',question='BFS queue or stack?',answer='Queue',notes=''))
                    app.save(self.db,dict(action='check',task='A10'))
                engine.step(self.db)
                self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(wait_job_id,)).fetchone()['state'],'Queued')
                media_res=app.serve_private_media(self.db,f'media/job-{sample_create_id}/subtitles.srt')
                self.assertIsNotNone(media_res)
                self.assertIn(b'00:00:00,000 --> 00:00:06,000',media_res[1])
                today_offline=app.render(self.db,'today',{})
                self.assertIn('AI paused',today_offline)

    def test_z_two_concurrent_workers_leases_cache_and_unknown_outcome_recovery(self):
        import threading, database
        # Runs last on the disposable cluster using two independent restricted connections to test real FOR UPDATE SKIP LOCKED!
        self.tx.__exit__(RuntimeError,RuntimeError(),None)
        db1=database.session(PARAMS)
        db2=database.session(PARAMS)
        try:
            (self.path/'settings.json').write_text(json.dumps(dict(
                mode='antigravity_only',
                enable=['study','build','create','review'],
                daily_limit=4,
                route={'study':'agy','build':'agy','create':'agy','review':'agy'},
            )))
            jid=engine.queue(db1,'build',(SOURCE/'examples/build.txt').read_text())
            launches=[]
            barrier=threading.Barrier(2)
            def slow_fake_gen(prov, prompt):
                launches.append(prov)
                return contracts.example('build')

            def run_worker(conn, wid):
                barrier.wait(timeout=5)
                engine.step(conn,slow_fake_gen,worker_id=wid,now='2026-12-25T12:00:00+05:30')

            t1=threading.Thread(target=run_worker,args=(db1,'mac-worker-1'))
            t2=threading.Thread(target=run_worker,args=(db2,'mac-worker-2'))
            t1.start(); t2.start()
            t1.join(timeout=10); t2.join(timeout=10)

            # Exactly ONE launch occurred across two simultaneous workers!
            self.assertEqual(len(launches),1)
            self.assertEqual(db1.execute('SELECT count(*) AS n FROM calls').fetchone()['n'],1)
            self.assertEqual(db1.execute('SELECT state FROM jobs WHERE id=%s',(jid,)).fetchone()['state'],'Draft')

            # Queueing another job with identical source+route reuses verified cache with ZERO extra launches
            jid2=engine.put(db1,'build','Cache check',(SOURCE/'examples/build.txt').read_text(),key='distinct-fingerprint-2')
            engine.step(db1,lambda *_: self.fail('Cache hit must spend 0 launches'),now='2026-12-25T12:05:00+05:30')
            self.assertEqual(db1.execute('SELECT count(*) AS n FROM calls').fetchone()['n'],1)
            j2_row=db1.execute('SELECT state,detail FROM jobs WHERE id=%s',(jid2,)).fetchone()
            self.assertEqual(j2_row['state'],'Draft')
            self.assertIn('0 launches spent',j2_row['detail'])

            # Simulate a crashed worker whose lease expired AFTER provider dispatch started -> UnknownOutcome (never auto-retried!)
            jid3=engine.put(db1,'study','Crash simulation',(SOURCE/'examples/study.txt').read_text(),key='crash-sim')
            db1.execute(
                "UPDATE jobs SET state='Running',executed_provider='agy',lease_owner='dead-worker',"
                "lease_expires_at='2026-12-25T11:50:00+05:30',dispatch_uncertain=1 WHERE id=%s",
                (jid3,),
            )
            engine.step(db1,lambda *_: self.fail('Uncertain job must wait for owner decision'),now='2026-12-25T12:10:00+05:30')
            j3_row=db1.execute('SELECT state,detail FROM jobs WHERE id=%s',(jid3,)).fetchone()
            self.assertEqual(j3_row['state'],'UnknownOutcome')
            self.assertIn('model may have run',j3_row['detail'])
        finally:
            db1.close(); db2.close()
            self.tx=self.db.transaction()
            self.tx.__enter__()
