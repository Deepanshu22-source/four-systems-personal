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

    def test_repair1_web_pause_launch_limits_and_between_job_hold(self):
        import study_timer
        from psycopg.types.json import Jsonb
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        # Local Mac settings: Study + Create enabled on agy, unpaused, daily_limit=4
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',
            paused=False,
            enable=['study','create'],
            daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        with self.db.transaction():
            j1=engine.put(self.db,'study','Repair1 J1',(SOURCE/'examples/study.txt').read_text(),key='r1-j1')

        # 1. Exact reproduction: Save Global Pause + daily_limit=0 via cloud branch of app.save
        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T10:00:00+05:30')):
                with self.db.transaction():
                    app.save(self.db,dict(
                        action='save_mode_controls',
                        mode='antigravity_only',
                        paused='1',
                        daily_limit='0',
                        daily_budget_minutes='90',
                        quiet_hours='23:00-06:30',
                        enable_kinds=['study','create'],
                    ))
                cloud_eff=engine.effective_settings(self.db)
                self.assertTrue(cloud_eff['paused'])
                self.assertEqual(cloud_eff['daily_limit'],0)
                # Saving web settings must NOT fake a worker poll / last_seen_at!
                w_before=engine.worker_status(self.db,now='2026-12-25T10:00:00+05:30')
                self.assertEqual(w_before['last_seen_at'],'')
                rules_pending_html=app.render(self.db,'rules',{})
                self.assertIn('Requested controls',rules_pending_html)
                self.assertIn('Pending Mac worker acknowledgement',rules_pending_html)
                self.assertIn('in-flight',rules_pending_html.lower())

        # Local note editing & scheduling remain available while AI dispatch is held
        with self.db.transaction():
            app.save(self.db,dict(action='card',topic='DBMS · Hold Test',question='Does local editing work?',answer='Yes',notes='Local note'))
            app.save(self.db,dict(action='protect_focus',focus_title='Local Focus Slot'))
        self.assertEqual(self.one("SELECT count(*) FROM cards WHERE topic='DBMS · Hold Test'"),1)
        self.assertEqual(self.one("SELECT count(*) FROM schedule_slots WHERE slot_kind='focus'"),1)

        # Both together (pause=True, cap=0): Mac worker poll must make 0 launches and acknowledge controls
        launches=[]
        engine.step(self.db,lambda prov,_: (launches.append(prov),contracts.example('study'))[1],now='2026-12-25T10:05:00+05:30')
        self.assertEqual(launches,[])
        self.assertEqual(self.one('SELECT count(*) FROM calls'),0)
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(j1,)).fetchone()['state'],'Queued')
        w_after=engine.worker_status(self.db,now='2026-12-25T10:05:00+05:30')
        self.assertNotEqual(w_after['last_seen_at'],'')
        self.assertTrue(w_after['payload']['paused'])
        self.assertEqual(w_after['payload']['daily_limit'],0)

        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T10:06:00+05:30')):
                rules_acked_html=app.render(self.db,'rules',{})
                self.assertIn('Applied on Mac worker',rules_acked_html)
                self.assertNotIn('Pending Mac worker acknowledgement',rules_acked_html)

        # 2. Cloud pause alone (paused=True, daily_limit=4) -> 0 launches
        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='save_mode_controls',mode='antigravity_only',paused='1',
                    daily_limit='4',daily_budget_minutes='90',quiet_hours='23:00-06:30',enable_kinds=['study','create'],
                ))
        engine.step(self.db,lambda *_: self.fail('Cloud pause alone must hold dispatch'),now='2026-12-25T10:10:00+05:30')
        self.assertEqual(self.one('SELECT count(*) FROM calls'),0)

        # 3. Cloud cap zero alone (paused=False, daily_limit=0) -> 0 launches
        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='save_mode_controls',mode='antigravity_only',paused='0',
                    daily_limit='0',daily_budget_minutes='90',quiet_hours='23:00-06:30',enable_kinds=['study','create'],
                ))
        engine.step(self.db,lambda *_: self.fail('Cloud cap 0 alone must hold dispatch'),now='2026-12-25T10:15:00+05:30')
        self.assertEqual(self.one('SELECT count(*) FROM calls'),0)

        # 4. Local pause + remote resume (paused=True locally, paused=False & cap=4 remotely) -> stays paused!
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',paused=True,enable=['study'],daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='save_mode_controls',mode='custom',paused='0',
                    daily_limit='4',daily_budget_minutes='90',quiet_hours='23:00-06:30',
                    enable_kinds=['study','build','create'],route_build='codex',
                ))
        engine.step(self.db,lambda *_: self.fail('Remote resume must not override local pause'),now='2026-12-25T10:20:00+05:30')
        self.assertEqual(self.one('SELECT count(*) FROM calls'),0)

        # 5. Remote cannot grant access to a module ('build') or provider ('codex') disabled locally
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',paused=False,enable=['study'],daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        with self.db.transaction():
            jb=engine.put(self.db,'build','Repair1 Build',(SOURCE/'examples/build.txt').read_text(),key='r1-build',requested_provider='codex')
            # Cancel j1 temporarily so only jb is queued
            self.db.execute("UPDATE jobs SET state='Cancelled' WHERE id=%s",(j1,))
        engine.step(self.db,lambda *_: self.fail('Locally disabled build module must never be enabled remotely'),now='2026-12-25T10:25:00+05:30')
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(jb,)).fetchone()['state'],'Queued')
        with self.db.transaction():
            self.db.execute("UPDATE jobs SET state='Cancelled' WHERE id=%s",(jb,))

        # 6. Stale worker + pending acknowledgement rendered clearly
        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T11:30:00+05:30')):
                with self.db.transaction():
                    app.save(self.db,dict(
                        action='save_mode_controls',mode='antigravity_only',paused='0',
                        daily_limit='4',daily_budget_minutes='90',quiet_hours='23:00-06:30',enable_kinds=['study','create'],
                    ))
                stale_rules=app.render(self.db,'rules',{})
                self.assertIn('Pending Mac worker acknowledgement',stale_rules)
                self.assertIn('overdue',stale_rules.lower())

        # 7. Corrupt / unreadable owner controls must fail closed (hold dispatch)
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',paused=False,enable=['study','create'],daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        with self.db.transaction():
            j_hold=engine.put(self.db,'study','Repair1 Corrupt Hold',(SOURCE/'examples/study.txt').read_text(),key='r1-corrupt')
            self.db.execute(
                "UPDATE web_state SET payload=%s WHERE key='owner_controls'",
                (Jsonb({'paused':'not-a-bool','daily_limit':'invalid'}),),
            )
        engine.step(self.db,lambda *_: self.fail('Corrupt owner_controls must fail closed'),now='2026-12-25T11:35:00+05:30')
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(j_hold,)).fetchone()['state'],'Queued')
        self.assertEqual(self.one('SELECT count(*) FROM calls'),0)

        # 8. Cloud pause saved BETWEEN two queued jobs in a single worker poll:
        # Job A (in-flight) finishes as Draft (1 call), Job B stays Queued (0 extra calls)!
        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='save_mode_controls',mode='antigravity_only',paused='0',
                    daily_limit='4',daily_budget_minutes='90',quiet_hours='23:00-06:30',enable_kinds=['study','create'],
                ))
                j_second=engine.put(self.db,'create','Repair1 Second Job',(SOURCE/'examples/create.txt').read_text(),key='r1-second')

        between_calls=[]
        def mid_poll_pause_gen(prov, prompt):
            between_calls.append(prov)
            # While Job A is executing, owner taps Global Pause on phone!
            with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
                with self.db.transaction():
                    app.save(self.db,dict(
                        action='save_mode_controls',mode='antigravity_only',paused='1',
                        daily_limit='4',daily_budget_minutes='90',quiet_hours='23:00-06:30',enable_kinds=['study','create'],
                    ))
            return contracts.example('study')

        engine.step(self.db,mid_poll_pause_gen,now='2026-12-25T11:40:00+05:30')
        self.assertEqual(len(between_calls),1)
        self.assertEqual(self.one('SELECT count(*) FROM calls'),1)
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(j_hold,)).fetchone()['state'],'Draft')
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(j_second,)).fetchone()['state'],'Queued')

    def test_repair2_existing_007_to_008_upgrade_rollback_fresh_and_dbcheck(self):
        import secrets, socket, psycopg, setup_db, database, manage
        from psycopg import sql
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            adminpw=secrets.token_urlsafe(24)
            pwfile=base/'pass'
            pwfile.write_text(adminpw+'\n')
            with socket.socket() as probe:
                probe.bind(('127.0.0.1',0))
                port=probe.getsockname()[1]
            datadir=str(base/'pg007')
            subprocess.run(['initdb','-U','postgres','-D',datadir,'-A','scram-sha-256','--pwfile='+str(pwfile),'--no-locale','-E','UTF8'],check=True,stdout=subprocess.DEVNULL)
            pg=['pg_ctl','-D',datadir]
            subprocess.run(pg+['-o',f"-c unix_socket_directories='' -h 127.0.0.1 -p {port}",'-l',str(base/'pg.log'),'start'],check=True)
            try:
                admin=dict(host='127.0.0.1',port=port,user='postgres',password=adminpw,dbname='postgres',sslmode='disable')
                app_pw=secrets.token_urlsafe(30)
                # 1. Provision ONLY migrations 001 through 007 on the default 'postgres' database
                with psycopg.connect(**admin) as owner:
                    owner.execute('CREATE ROLE anon')
                    owner.execute('CREATE ROLE authenticated')
                    verifier=owner.pgconn.encrypt_password(app_pw.encode(),database.ROLE.encode(),b'scram-sha-256').decode()
                    owner.execute(sql.SQL('CREATE ROLE four_systems_app LOGIN PASSWORD {}').format(sql.Literal(verifier)))
                    for mpath in setup_db.migration_files():
                        if mpath.name<'008_':
                            owner.execute(mpath.read_text(),prepare=False)

                app_params=dict(admin,user=database.ROLE,password=app_pw)
                with database.session(app_params) as db007:
                    # Populate 007 database with cards, goals, work, checklist, and jobs
                    with db007.transaction():
                        cid=db007.execute(
                            "INSERT INTO cards(topic,notes,question,answer,due) VALUES('DBMS 007','Legacy note','What is 3NF?','No transitive dependency','2026-12-25') RETURNING id"
                        ).fetchone()['id']
                        gid=db007.execute(
                            "INSERT INTO goals(title,updated,priority) VALUES('Preserve 007 goal','2026-12-25',1) RETURNING id"
                        ).fetchone()['id']
                        wid=db007.execute(
                            "INSERT INTO work(title,brief,stage,evidence,next_step,views,saves,post_id,updated,created,kind) "
                            "VALUES('Legacy Reel','Brief','Script','','Record','','','legacy-01','2026-12-25','2026-12-25','create') RETURNING id"
                        ).fetchone()['id']
                        db007.execute("INSERT INTO checks(task) VALUES('A01'),('B02')")
                        jid=db007.execute(
                            "INSERT INTO jobs(kind,label,fingerprint,source,state,provider,requested_provider,executed_provider,route_approved,result,created,demo) "
                            "VALUES('study','Legacy job','fp-legacy-007','Legacy source','Queued','agy','agy','',0,'','2026-12-25',0) RETURNING id"
                        ).fetchone()['id']

                # 2. Simulated mid-migration failure must roll back completely without leaving partial 008 tables
                real_files=setup_db.migration_files()
                broken_008=base/'008_personal_os.sql'
                broken_008.write_text(
                    (SOURCE/'supabase/migrations/008_personal_os.sql').read_text()
                    + '\nSELECT * FROM nonexistent_table_forcing_rollback;\n'
                )
                broken_list=[broken_008 if p.name=='008_personal_os.sql' else p for p in real_files]
                with patch.object(setup_db,'migration_files',return_value=broken_list):
                    with self.assertRaises(psycopg.Error):
                        setup_db.migrate(admin)
                with database.session(app_params) as db007_check:
                    self.assertFalse(database.has_os_schema(db007_check))
                    # Before 008: dbcheck MUST explicitly flag missing OS tables/columns and NOT report unconditional ready
                    audit_before,report_before=manage.run_dbcheck(db007_check)
                    self.assertFalse(audit_before['ready'])
                    self.assertIn('sources',audit_before['missing_tables'])
                    self.assertIn('commands',audit_before['missing_tables'])
                    self.assertIn('jobs.command_id',audit_before['missing_columns'])
                    self.assertNotIn('Database ready.',report_before)
                    self.assertIn('Missing required OS tables',report_before)
                    self.assertIn('Missing required OS columns',report_before)

                # 4. Real 007 -> 008 migration returns ['008_personal_os.sql'], and second invocation returns []
                applied_first=setup_db.migrate(admin)
                self.assertEqual(applied_first,['008_personal_os.sql'])
                applied_second=setup_db.migrate(admin)
                self.assertEqual(applied_second,[])

                # 5. Verify all original IDs and rows survived, and dbcheck now explicitly confirms OS tables & columns
                with database.session(app_params) as db008:
                    self.assertEqual(db008.execute('SELECT id,topic,course FROM cards WHERE id=%s',(cid,)).fetchone(),{'id':cid,'topic':'DBMS 007','course':''})
                    self.assertEqual(db008.execute('SELECT id,title,goal_status FROM goals WHERE id=%s',(gid,)).fetchone(),{'id':gid,'title':'Preserve 007 goal','goal_status':'Planned'})
                    self.assertEqual(db008.execute('SELECT id,title,meta FROM work WHERE id=%s',(wid,)).fetchone(),{'id':wid,'title':'Legacy Reel','meta':{}})
                    self.assertEqual({r['task'] for r in db008.execute('SELECT task FROM checks').fetchall()},{'A01','B02'})
                    self.assertEqual(db008.execute('SELECT id,state,command_id FROM jobs WHERE id=%s',(jid,)).fetchone(),{'id':jid,'state':'Queued','command_id':None})

                    audit_after,report_after=manage.run_dbcheck(db008)
                    self.assertTrue(audit_after['ready'])
                    self.assertEqual(audit_after['missing_tables'],[])
                    self.assertEqual(audit_after['missing_columns'],[])
                    self.assertIn('all required OS tables and columns exist',report_after)
                    self.assertIn('Database ready.',report_after)
            finally:
                subprocess.run(pg+['-m','fast','stop'],check=True)

        # 6. Fresh setup test via setup_db.provision on a brand-new cluster
        with tempfile.TemporaryDirectory() as tmp2:
            b2=Path(tmp2)
            pw2=secrets.token_urlsafe(24)
            (b2/'pass').write_text(pw2+'\n')
            with socket.socket() as probe:
                probe.bind(('127.0.0.1',0))
                port2=probe.getsockname()[1]
            d2=str(b2/'pgfresh')
            subprocess.run(['initdb','-U','postgres','-D',d2,'-A','scram-sha-256','--pwfile='+str(b2/'pass'),'--no-locale','-E','UTF8'],check=True,stdout=subprocess.DEVNULL)
            pg2=['pg_ctl','-D',d2]
            subprocess.run(pg2+['-o',f"-c unix_socket_directories='' -h 127.0.0.1 -p {port2}",'-l',str(b2/'pg.log'),'start'],check=True)
            try:
                adm2=dict(host='127.0.0.1',port=port2,user='postgres',password=pw2,dbname='postgres',sslmode='disable')
                with psycopg.connect(**adm2) as o2:
                    o2.execute('CREATE ROLE anon')
                    o2.execute('CREATE ROLE authenticated')
                app_pw2=secrets.token_urlsafe(30)
                setup_db.provision(adm2,app_pw2)
                self.assertEqual(setup_db.migrate(adm2),[])
                with database.session(dict(adm2,user=database.ROLE,password=app_pw2)) as dbfresh:
                    aud_fresh,_=manage.run_dbcheck(dbfresh)
                    self.assertTrue(aud_fresh['ready'])
            finally:
                subprocess.run(pg2+['-m','fast','stop'],check=True)

    def test_repair3_automation_rule_switches_enforced_across_triggers_and_monday_catchup(self):
        import datetime as dt, rules_engine, study_timer
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        cfg_active=dict(
            mode='antigravity_only',
            paused=False,
            weekly=True,
            enable=['study','build','create','review'],
            daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
            quiet_hours='23:00-06:30',
        )
        (self.path/'settings.json').write_text(json.dumps(cfg_active))

        # Disable automatic rules through app.save('toggle_rule')
        with self.db.transaction():
            rules_engine.ensure_rules(self.db)
            for rkey in ('inbox_lecture','sunday_6pm_review','published_48h_metrics','repeat_mistake','concept_to_reel','feature_or_failure','morning_7am_plan','evening_9pm_checkin'):
                app.save(self.db,dict(action='toggle_rule',rule_key=rkey,enabled='0'))

        # Synthetic inbox files (>3 seconds old)
        study_file=self.path/'inbox/study/week3_joins.txt'
        study_file.write_text('A LEFT JOIN preserves all left rows even when right columns are NULL.')
        os.utime(study_file,(1,1))
        build_file=self.path/'inbox/build/patch.diff'
        build_file.write_text('--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-x=1\n+x=2\n')
        os.utime(build_file,(1,1))

        # 1. Exact reproduction: scan + routine at Sunday 18:01 IST while rules are disabled
        sun_1801=study_timer.parse_ts('2026-12-27T18:01:00+05:30')
        dry_disabled=rules_engine.evaluate_periodic_rules(self.db,cfg_active,now=sun_1801,dry_run=True)
        self.assertFalse(any('Sunday 18:00 IST review eligible' in x for x in dry_disabled))
        self.assertFalse(any('week3_joins.txt' in x for x in dry_disabled))

        with self.db.transaction():
            engine.scan(self.db)
            engine.routine(self.db,sun_1801,cfg_active)

        # Must queue ZERO jobs, create ZERO sources, reserve ZERO weekly ticks, leave files untouched, and report Never run
        self.assertTrue(study_file.exists())
        self.assertEqual(self.one('SELECT count(*) FROM jobs'),0)
        self.assertEqual(self.one('SELECT count(*) FROM sources'),0)
        self.assertEqual(self.one('SELECT count(*) FROM ticks'),0)
        outcomes={r['rule_key']:r['last_outcome'] for r in self.db.execute('SELECT rule_key,last_outcome FROM automation_rules').fetchall()}
        self.assertEqual(outcomes['inbox_lecture'],'Never run')
        self.assertEqual(outcomes['sunday_6pm_review'],'Never run')

        # 2. Check other disabled toggles against their triggers while keeping explicit manual actions working:
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T14:00:00+05:30')):
            with self.db.transaction():
                # Publishing a reel manually succeeds, but disabled published_48h_metrics creates 0 metrics_48h slots!
                c_url=app.save(self.db,dict(
                    action='create',title='Disabled 48h Rule Reel',brief='Hook',stage='Published',
                    evidence='Posted',next_step='',post_id='reel-rule-off-1',views='',saves='',
                ))
                off_work_id=int(c_url.split('id=')[1])
                # Manual card save + manual grading works, but disabled repeat_mistake does NOT boost miss_count!
                app.save(self.db,dict(action='card',course='DBMS',topic='DBMS · Joins',question='Q?',answer='A',notes='N'))
                cid=self.db.execute('SELECT id FROM cards').fetchone()['id']
                app.save(self.db,dict(action='grade',id=str(cid),grade='no',mistake='Forgot NULL rule'))
                # Explicit manual job submission still works even when automatic inbox rules are disabled!
                manual_jid=engine.put(self.db,'create','Manual reel','Manual brief text',key='manual-explicit-1')
                self.db.execute("UPDATE jobs SET state='Cancelled' WHERE id=%s",(manual_jid,))

            self.assertEqual(self.one("SELECT count(*) FROM schedule_slots WHERE slot_kind='metrics_48h'"),0)
            self.assertEqual(self.db.execute('SELECT miss_count FROM cards WHERE id=%s',(cid,)).fetchone()['miss_count'],0)
            # Disabled concept_to_reel suppresses automatic reel suggestion banner on /study
            study_html_off=app.render(self.db,'study',{})
            self.assertNotIn('1 teachable reel idea from your study log',study_html_off)
            rules_html=app.render(self.db,'rules',{})
            self.assertIn('Explicit manual actions',rules_html)

        # 3. Re-enable rules: verify preview matches execution, Monday catch-up runs because Sunday tick wasn't consumed, and duplicate polls queue at most 1 job each!
        with self.db.transaction():
            for rkey in ('inbox_lecture','sunday_6pm_review','published_48h_metrics','repeat_mistake','concept_to_reel','morning_7am_plan'):
                app.save(self.db,dict(action='toggle_rule',rule_key=rkey,enabled='1'))

        mon_0900=study_timer.parse_ts('2026-12-28T09:00:00+05:30')
        dry_enabled=rules_engine.evaluate_periodic_rules(self.db,cfg_active,now=mon_0900,dry_run=True)
        self.assertTrue(any('Sunday 18:00 IST review eligible for week ending 2026-12-27' in x for x in dry_enabled))
        self.assertTrue(any('week3_joins.txt' in x for x in dry_enabled))
        # Dry-run must perform 0 writes
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE state='Queued'"),0)
        self.assertEqual(self.one('SELECT count(*) FROM ticks'),0)

        with self.db.transaction():
            # First poll on Monday catch-up + duplicate poll right after
            engine.scan(self.db)
            engine.routine(self.db,mon_0900,cfg_active)
            engine.scan(self.db)
            engine.routine(self.db,study_timer.parse_ts('2026-12-28T09:15:00+05:30'),cfg_active)

        # Expect exactly 1 Study job (from inbox/study), 0 Build jobs (feature_or_failure still disabled!), and 1 Review job (Monday catch-up)
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='study' AND state='Queued'"),1)
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='build' AND state='Queued'"),0)
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='review' AND state='Queued'"),1)
        self.assertEqual(self.one('SELECT count(*) FROM sources'),1)
        self.assertEqual(self.one('SELECT count(*) FROM ticks'),1)

        # Publishing a reel after re-enabling published_48h_metrics schedules 1 reminder slot (and re-saving creates 0 duplicates)
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-28T10:00:00+05:30')):
            with self.db.transaction():
                c2_url=app.save(self.db,dict(
                    action='create',title='Enabled 48h Rule Reel',brief='Hook 2',stage='Published',
                    evidence='Posted',next_step='',post_id='reel-rule-on-2',views='',saves='',
                ))
                on_work_id=int(c2_url.split('id=')[1])
                app.save(self.db,dict(
                    action='create',id=str(on_work_id),title='Enabled 48h Rule Reel',brief='Hook 2',stage='Published',
                    evidence='Posted updated',next_step='',post_id='reel-rule-on-2',views='',saves='',
                ))
            self.assertEqual(self.one("SELECT count(*) FROM schedule_slots WHERE slot_kind='metrics_48h'"),1)

    def test_repair4_isolated_single_job_smoke_test(self):
        import io, contextlib, sys, database, manage, study_timer
        # Non-transactional multi-connection check for real advisory-lock busy-worker guard; clean up via savepoint/rollback or isolated state.
        sample_study=(SOURCE/'examples/study.txt').read_text().strip()
        sample_create=(SOURCE/'examples/create.txt').read_text().strip()

        # Seed 1 pre-existing daily call from earlier today + 1 pending Create job + 1 pending user Study job with identical text + 1 inbox file
        inbox_f=self.path/'inbox/study/unwanted_during_smoke.txt'
        inbox_f.write_text('Smoke test must never scan inbox folders.')
        os.utime(inbox_f,(1,1))

        with self.db.transaction():
            prior_job=engine.put(self.db,'build','Earlier job',(SOURCE/'examples/build.txt').read_text(),key='r4-prior')
            self.db.execute("UPDATE jobs SET state='Accepted' WHERE id=%s",(prior_job,))
            self.db.execute("INSERT INTO calls(job,day,provider,outcome) VALUES(%s,%s,'agy','succeeded')",(prior_job,study_timer.today_ist().isoformat()))
            pending_create=engine.put(self.db,'create','Pre-existing reel',sample_create,key='r4-pending-create')
            identical_user_study=engine.queue(self.db,'study',sample_study,label='User Study with identical sample text')

        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',
            paused=False,
            weekly=True,
            enable=['study','create','review'],
            daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))

        # 1. Dry-run must be 100% side-effect free (0 jobs added, 0 calls added, 0 inbox scans)
        jobs_before=self.one('SELECT count(*) FROM jobs')
        calls_before=self.one('SELECT count(*) FROM calls')
        dry_res,dry_out=manage.run_smoke_test_command(self.db,execute=False,confirmed=False,gen=lambda *_: self.fail('Dry run must never invoke provider'))
        self.assertEqual(dry_res['launch_delta'],0)
        self.assertEqual(self.one('SELECT count(*) FROM jobs'),jobs_before)
        self.assertEqual(self.one('SELECT count(*) FROM calls'),calls_before)
        self.assertIn('Smoke launch delta: 0',dry_out)

        # 2. Disabled study module -> 0 launches, 0 jobs added
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',paused=False,enable=['create'],daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        dis_res,_=manage.run_smoke_test_command(self.db,execute=True,confirmed=True,gen=lambda *_: self.fail('Disabled module must not launch'))
        self.assertEqual(dis_res['launch_delta'],0)
        self.assertEqual(dis_res['state'],'Held')
        self.assertEqual(self.one('SELECT count(*) FROM calls'),calls_before)

        # 3. Zero daily limit -> 0 launches, 0 jobs added
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',paused=False,enable=['study','create'],daily_limit=0,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        zero_res,_=manage.run_smoke_test_command(self.db,execute=True,confirmed=True,gen=lambda *_: self.fail('Zero cap must not launch'))
        self.assertEqual(zero_res['launch_delta'],0)
        self.assertEqual(zero_res['state'],'Held')

        # 4. Busy worker lock (simulated via worker.lock held by another process/descriptor) -> 0 launches
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',paused=False,enable=['study','create'],daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        with patch.object(database,'exclusive',return_value=False):
            busy_res,busy_out=manage.run_smoke_test_command(self.db,execute=True,confirmed=True,gen=lambda *_: self.fail('Busy worker must not launch'))
        self.assertEqual(busy_res['launch_delta'],0)
        self.assertEqual(busy_res['state'],'BusyWorker')
        self.assertIn('Smoke launch delta: 0',busy_out)

        # 5. Exact reproduction case: Study enabled, cap 4, pre-existing Create + identical-text Study queued + inbox file waiting.
        # Must dispatch ONLY the new isolated smoke Study job (1 launch), leaving pending_create AND identical_user_study Queued, and skipping inbox!
        invocations=[]
        def fake_smoke_gen(prov, prompt):
            invocations.append(prov)
            return contracts.example('study')

        live_res,live_out=manage.run_smoke_test_command(self.db,execute=True,confirmed=True,gen=fake_smoke_gen)
        self.assertEqual(len(invocations),1)
        self.assertEqual(live_res['launch_delta'],1)
        self.assertEqual(live_res['daily_count_before'],1)
        self.assertEqual(live_res['daily_count_after'],2)
        self.assertEqual(live_res['state'],'Draft')
        self.assertNotEqual(live_res['job_id'],identical_user_study)
        self.assertNotEqual(live_res['job_id'],pending_create)
        self.assertIn('Smoke launch delta: 1',live_out)
        self.assertIn('Daily total',live_out)

        # Pre-existing jobs and inbox file MUST remain completely untouched!
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(pending_create,)).fetchone()['state'],'Queued')
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(identical_user_study,)).fetchone()['state'],'Queued')
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE label LIKE 'Inbox %'"),0)

        # 6. Second smoke-test run hits verified cache -> 0 new launches (launch_delta=0), still creates isolated Draft without touching user queue
        cached_res,cached_out=manage.run_smoke_test_command(self.db,execute=True,confirmed=True,gen=lambda *_: self.fail('Cached smoke test must spend 0 launches'))
        self.assertEqual(cached_res['launch_delta'],0)
        self.assertTrue(cached_res['cached'])
        self.assertEqual(cached_res['state'],'Draft')
        self.assertEqual(cached_res['daily_count_before'],2)
        self.assertEqual(cached_res['daily_count_after'],2)
        self.assertIn('Smoke launch delta: 0',cached_out)

        # 7. CLI entrypoint manage.main() smoke-test dry-run performs 0 writes and leaves pending_create Queued
        class _NoClose:
            def __init__(self, inner): self._inner=inner
            def __getattr__(self, k): return getattr(self._inner, k)
            def close(self): pass
        buf=io.StringIO()
        with patch.object(app,'connect',return_value=_NoClose(self.db)), patch.object(sys,'argv',['manage.py','smoke-test']), contextlib.redirect_stdout(buf):
            manage.main()
        self.assertIn('Smoke launch delta: 0',buf.getvalue())
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(pending_create,)).fetchone()['state'],'Queued')

    def test_repair5_today_preview_confirm_preserves_notes_identity_uploads_and_time(self):
        from html.parser import HTMLParser
        import shutil, omnibox, study_timer
        from test_pdf_pages import build_minimal_pdf
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        class _ConfirmFormParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.forms=[]
                self._cur=None
                self._btn=None
            def handle_starttag(self, tag, attrs):
                ad=dict(attrs)
                if tag=='form':
                    self._cur={'inputs':{},'buttons':[]}
                elif self._cur is not None and tag=='input':
                    if ad.get('name'):
                        self._cur['inputs'][ad['name']]=ad.get('value','')
                elif self._cur is not None and tag=='button':
                    self._btn={'name':ad.get('name',''),'value':ad.get('value',''),'text':''}
            def handle_data(self, data):
                if self._btn is not None:
                    self._btn['text']+=data
            def handle_endtag(self, tag):
                if tag=='button' and self._cur is not None and self._btn is not None:
                    self._cur['buttons'].append(self._btn)
                    self._btn=None
                elif tag=='form' and self._cur is not None:
                    self.forms.append(self._cur)
                    self._cur=None

        def extract_confirm_payload(html_text):
            p=_ConfirmFormParser()
            p.feed(html_text)
            for f in p.forms:
                for b in f['buttons']:
                    if 'Confirm' in b['text'] and 'start plan' in b['text']:
                        payload=dict(f['inputs'])
                        if b['name']:
                            payload[b['name']]=b['value']
                        return payload
            self.fail('Confirm & start plan form not found on /today')

        dbms_cmd=(
            'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
            'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on the mistake beginners make with LEFT JOIN. '
            'I have 45 minutes tomorrow.'
        )
        dbms_notes='LEFT JOIN preserves all left rows even without any right match.'

        # 1. Exact reproduction: Preview at 23:50 IST on 25 Dec (spends 0 calls, creates 0 active slots, leaks 0 private notes in HTML)
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T23:50:00+05:30')):
            with self.db.transaction():
                prev_url=app.save(self.db,dict(
                    action='omnibox',
                    command_text=dbms_cmd,
                    notes_text=dbms_notes,
                    submit_mode='preview',
                ))
            self.assertTrue(prev_url.startswith('/today#cmd-'))
            self.assertEqual(self.one('SELECT count(*) FROM commands'),1)
            self.assertEqual(self.one('SELECT count(*) FROM schedule_slots'),0)
            self.assertEqual(self.one('SELECT count(*) FROM jobs'),0)
            self.assertEqual(self.one('SELECT count(*) FROM calls'),0)

            preview_html=app.render(self.db,'today',{})
            # Private notes MUST NOT be embedded in hidden HTML inputs or URLs!
            self.assertNotIn(dbms_notes,preview_html)
            confirm_fields=extract_confirm_payload(preview_html)

        # 2. Confirm AFTER midnight (00:05 IST on 26 Dec) using the exact rendered Confirm form fields!
        # Previewed absolute time (2026-12-26 19:00–19:30 & 19:30–19:45 IST) must stay stable across midnight!
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-26T00:05:00+05:30')):
            # Refreshing GET /today before confirming must also spend 0 calls and create 0 extra commands
            _ = app.render(self.db,'today',{})
            with self.db.transaction():
                app.save(self.db,dict(confirm_fields))
            # Double-clicking / resubmitting the exact same Confirm form must be an idempotent no-op!
            with self.db.transaction():
                app.save(self.db,dict(confirm_fields))

        self.assertEqual(self.one('SELECT count(*) FROM commands'),1)
        cmd1=self.db.execute('SELECT * FROM commands').fetchone()
        self.assertEqual(cmd1['state'],'Active')
        self.assertIsNotNone(cmd1['source_id'])
        self.assertEqual(self.one('SELECT count(*) FROM sources'),1)
        stored_src=self.db.execute('SELECT content FROM sources WHERE id=%s',(cmd1['source_id'],)).fetchone()
        self.assertEqual(stored_src['content'],dbms_notes)

        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='study'"),1)
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='create'"),1)
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='build'"),0)

        booked_slots=app.rows(self.db,'SELECT slot_kind,starts_at,duration_minutes FROM schedule_slots ORDER BY starts_at')
        self.assertEqual(len(booked_slots),2)
        self.assertEqual(study_timer.format_ist(booked_slots[0]['starts_at']),'2026-12-26 19:00:00 IST')
        self.assertEqual(booked_slots[0]['duration_minutes'],30)
        self.assertEqual(study_timer.format_ist(booked_slots[1]['starts_at']),'2026-12-26 19:30:00 IST')
        self.assertEqual(booked_slots[1]['duration_minutes'],15)

        # 3. TXT file upload through Preview -> Confirm
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-26T10:00:00+05:30')):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='omnibox',
                    command_text='I finished PDSA Week 2 on Merge Sort. Prepare revision questions and schedule practice tomorrow at 8 pm.',
                    notes_text='',
                    source_file_filename='mergesort.txt',
                    source_file_bytes=b'Merge sort runs in O(n log n) time and O(n) auxiliary space.',
                    submit_mode='preview',
                ))
            txt_confirm=extract_confirm_payload(app.render(self.db,'today',{}))
            with self.db.transaction():
                app.save(self.db,txt_confirm)
        cmd2=self.db.execute('SELECT * FROM commands ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(cmd2['state'],'Active')
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE command_id=%s" % cmd2['id']),1)

        # 4. PDF file upload through Preview -> Confirm
        pdf_bytes=build_minimal_pdf(['B+ tree leaf nodes are linked for fast range queries.'])
        def fake_pdftotext_run(cmd_args,*a,**kw):
            return subprocess.CompletedProcess(cmd_args,0,'B+ tree leaf nodes are linked for fast range queries.\f','')
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-26T10:15:00+05:30')):
            if shutil.which('pdftotext'):
                with self.db.transaction():
                    app.save(self.db,dict(
                        action='omnibox',
                        command_text='I finished DBMS Week 4 on B+ Trees. Prepare revision questions.',
                        notes_text='',
                        source_file_filename='btree.pdf',
                        source_file_bytes=pdf_bytes,
                        submit_mode='preview',
                    ))
            else:
                with patch.object(shutil,'which',side_effect=lambda x:'/usr/local/bin/pdftotext' if x=='pdftotext' else None), patch.object(subprocess,'run',side_effect=fake_pdftotext_run):
                    with self.db.transaction():
                        app.save(self.db,dict(
                            action='omnibox',
                            command_text='I finished DBMS Week 4 on B+ Trees. Prepare revision questions.',
                            notes_text='',
                            source_file_filename='btree.pdf',
                            source_file_bytes=pdf_bytes,
                            submit_mode='preview',
                        ))
            pdf_confirm=extract_confirm_payload(app.render(self.db,'today',{}))
            with self.db.transaction():
                app.save(self.db,pdf_confirm)
        cmd3=self.db.execute('SELECT * FROM commands ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(cmd3['state'],'Active')
        src3=self.db.execute('SELECT source_kind,content FROM sources WHERE id=%s',(cmd3['source_id'],)).fetchone()
        self.assertEqual(src3['source_kind'],'pdf')
        self.assertIn('[Page 1]',src3['content'])

        # 5. True missing notes through Preview -> Confirm keeps single command ID and transitions to NeedsInput
        cmds_before_miss=self.one('SELECT count(*) FROM commands')
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-26T10:30:00+05:30')):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='omnibox',
                    command_text='I finished BDM Week 1 on Balance Sheets. Here are my notes. Schedule practice tomorrow at 9 pm.',
                    notes_text='',
                    submit_mode='preview',
                ))
            miss_confirm=extract_confirm_payload(app.render(self.db,'today',{}))
            with self.db.transaction():
                app.save(self.db,miss_confirm)
        self.assertEqual(self.one('SELECT count(*) FROM commands'),cmds_before_miss+1)
        cmd_miss=self.db.execute('SELECT * FROM commands ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(cmd_miss['state'],'NeedsInput')

        # 6. Conflict recheck on Confirm + expired slot rejection + abandoned draft cleanup
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-26T11:00:00+05:30')):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='omnibox',
                    command_text='I finished MAD Week 1 on HTTP REST. Prepare revision questions and schedule practice today at 5 pm.',
                    notes_text='HTTP PUT is idempotent while POST is not guaranteed idempotent.',
                    submit_mode='preview',
                ))
            mad_confirm=extract_confirm_payload(app.render(self.db,'today',{}))

        # Confirming AFTER 5 pm (e.g. at 6 pm) must ask for a new preview because the previewed slot expired
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-26T18:00:00+05:30')):
            with self.assertRaisesRegex(ValueError,'passed|preview'):
                app.save(self.db,dict(mad_confirm))

        # If a conflicting 5 pm slot is booked before 11:05 am confirm, Confirm rechecks conflicts without overwriting existing slot!
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-26T11:05:00+05:30')):
            with self.db.transaction():
                self.db.execute(
                    "INSERT INTO schedule_slots(slot_kind,title,starts_at,duration_minutes,status,notes,created_at) "
                    "VALUES('focus','Existing 5pm Focus','2026-12-26T17:00:00+05:30',30,'Planned','','2026-12-26T11:02:00+05:30')"
                )
                app.save(self.db,dict(mad_confirm))
            cmd_mad=self.db.execute('SELECT * FROM commands ORDER BY id DESC LIMIT 1').fetchone()
            self.assertIsNotNone((cmd_mad['parsed_plan'] or {}).get('conflict'))

        # Abandoned preview older than 24h is safely expired and its private web_state draft deleted
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-24T08:00:00+05:30')):
            with self.db.transaction():
                ab_res=omnibox.submit_command(self.db,'Finished STATS Week 1 on Bayes theorem.',supplied_notes='PRIVATE_ABANDONED_NOTE_99',preview_only=True)
        ab_cid=ab_res['command_id']
        with self.db.transaction():
            omnibox.cleanup_expired_previews(self.db,now='2026-12-26T12:00:00+05:30')
        ab_cmd=self.db.execute('SELECT state FROM commands WHERE id=%s',(ab_cid,)).fetchone()
        self.assertEqual(ab_cmd['state'],'Cancelled')
        self.assertIsNone(self.db.execute('SELECT 1 FROM web_state WHERE key=%s',(f'command_preview_draft:{ab_cid}',)).fetchone())

    def test_repair6_saved_draft_export_study_create_empty_and_missing(self):
        import shutil, sys, manage
        class _NoClose:
            def __init__(self, inner): self._inner=inner
            def __getattr__(self, k): return getattr(self._inner, k)
            def close(self): pass

        with self.db.transaction():
            study_sample_id=engine.put(self.db,'study','Study sample',(SOURCE/'examples/study.txt').read_text(),demo=True)
            create_job_id=engine.put(self.db,'create','Saved reel',(SOURCE/'examples/create.txt').read_text(),key='r6-create')
            raw_create=json.dumps(contracts.validate('create',contracts.example('create'),(SOURCE/'examples/create.txt').read_text()),ensure_ascii=False)
            self.db.execute("UPDATE jobs SET state='Draft',result=%s,detail='Previous export warning' WHERE id=%s",(raw_create,create_job_id))
            empty_job_id=engine.put(self.db,'build','Empty queued',(SOURCE/'examples/build.txt').read_text(),key='r6-empty')

        calls_before=self.one('SELECT count(*) FROM calls')
        with patch.object(app,'connect',side_effect=lambda:_NoClose(self.db)), patch.object(providers,'generate',side_effect=AssertionError('Re-export must spend 0 provider calls')):
            # 1. Valid Study sample export creates draft.txt & result.json
            with patch.object(sys,'argv',['manage.py','export',str(study_sample_id)]):
                manage.main()
            sample_dir=self.path/f'outbox/sample-{study_sample_id}'
            self.assertTrue((sample_dir/'draft.txt').is_file())
            self.assertTrue((sample_dir/'result.json').is_file())

            # 2. Saved Create draft export with --video renders SRT/scenes/PNG cards (and MP4 when ffmpeg is available) and clears stale detail
            with patch.object(sys,'argv',['manage.py','export',str(create_job_id),'--video']):
                manage.main()
            create_dir=self.path/f'outbox/job-{create_job_id}'
            self.assertTrue((create_dir/'draft.txt').is_file())
            self.assertTrue((create_dir/'result.json').is_file())
            self.assertTrue((create_dir/'subtitles.srt').is_file())
            self.assertTrue((create_dir/'scenes.txt').is_file())
            self.assertTrue((create_dir/'card-0.png').is_file())
            if shutil.which('ffmpeg'):
                self.assertTrue((create_dir/'storyboard.mp4').is_file())
            self.assertEqual(self.db.execute('SELECT detail FROM jobs WHERE id=%s',(create_job_id,)).fetchone()['detail'],'')

            # 3. Empty result job raises SystemExit cleanly (not SyntaxError)
            with patch.object(sys,'argv',['manage.py','export',str(empty_job_id)]):
                with self.assertRaises(SystemExit):
                    manage.main()

            # 4. Missing job ID raises SystemExit cleanly
            with patch.object(sys,'argv',['manage.py','export','9999999']):
                with self.assertRaises(SystemExit):
                    manage.main()

        # Re-export used ZERO provider calls
        self.assertEqual(self.one('SELECT count(*) FROM calls'),calls_before)

    def test_repair7_small_time_budgets_visible_deferral_choice_and_conflict(self):
        import omnibox, study_timer
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())
        notes='LEFT JOIN preserves all left rows even without any right match.'

        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T16:00:00+05:30')):
            # 1. Preview 15-minute budget, then Confirm choosing 'create' (Reel review today, Study practice visibly deferred)
            cmd_15=(
                'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
                'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on the mistake beginners make with LEFT JOIN. '
                'I have 15 minutes tomorrow.'
            )
            with self.db.transaction():
                res15=omnibox.submit_command(self.db,cmd_15,supplied_notes=notes,preview_only=True)
            self.assertEqual(sum(s['duration_minutes'] for s in res15['plan']['planned_slots']),15)
            self.assertTrue(res15['plan']['deferred_tasks'])
            prev15_html=app.render(self.db,'today',{})
            self.assertIn('15-minute budget choice',prev15_html)
            self.assertIn('Deferred',prev15_html)

            with self.db.transaction():
                app.save(self.db,dict(
                    action='omnibox_confirm',
                    id=str(res15['command_id']),
                    revision=str(res15['plan']['preview_revision']),
                    task_choice='create',
                ))
            slots_15=app.rows(self.db,'SELECT slot_kind,duration_minutes FROM schedule_slots WHERE command_id=%s',(res15['command_id'],))
            self.assertEqual(slots_15,[{'slot_kind':'create','duration_minutes':15}])

            # 2. Direct run with 20-minute budget colliding with existing 19:00 slot -> 20m total, conflict preserved, alternative books 20m (<=20m)
            cmd_20=(
                'I finished PDSA Week 2 on Merge Sort. Here are my notes. Prepare revision questions, '
                'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on Merge Sort. '
                'I have 20 minutes tomorrow.'
            )
            with self.db.transaction():
                res20=omnibox.submit_command(self.db,' ' + cmd_20,supplied_notes='Merge sort runs in O(n log n) worst-case time.')
            self.assertEqual(sum(s['duration_minutes'] for s in res20['plan']['planned_slots']),20)
            self.assertIsNotNone(res20['plan']['conflict'])
            self.assertTrue(res20['plan']['deferred_tasks'])

            with self.db.transaction():
                omnibox.accept_conflict_alternative(self.db,res20['command_id'])
            slots_20=app.rows(self.db,'SELECT slot_kind,duration_minutes FROM schedule_slots WHERE command_id=%s',(res20['command_id'],))
            self.assertEqual(slots_20,[{'slot_kind':'study','duration_minutes':20}])

            # Switch focus on active 20m command from Study to Reel review via web action
            with self.db.transaction():
                app.save(self.db,dict(action='command_budget_choice',id=str(res20['command_id']),task_choice='create'))
            slots_20_switched=app.rows(self.db,'SELECT slot_kind,duration_minutes FROM schedule_slots WHERE command_id=%s',(res20['command_id'],))
            self.assertEqual(slots_20_switched,[{'slot_kind':'create','duration_minutes':20}])

            today_after=app.render(self.db,'today',{})
            self.assertIn('Deferred',today_after)

    def test_recheck1_web_vs_mac_provider_conflicts_both_directions_mixed_and_smoke(self):
        import manage
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())

        # Direction 1: Mac allows Codex for Study, Web selects Antigravity only -> hold before quota (0 calls)
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='custom',paused=False,enable=['study'],daily_limit=4,codex_confirmed=True,
            route={'study':'codex','build':'codex','create':'codex','review':'codex'},
        )))
        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='save_mode_controls',mode='antigravity_only',paused='0',
                    daily_limit='4',daily_budget_minutes='90',quiet_hours='23:00-06:30',enable_kinds=['study'],
                ))
                jid1=engine.queue(self.db,'study',(SOURCE/'examples/study.txt').read_text())

        calls=[]
        engine.step(self.db,lambda prov,_:(calls.append(prov),contracts.example('study'))[1],now='2026-12-26T10:00:00+05:30')
        self.assertEqual(calls,[])
        self.assertEqual(self.one('SELECT count(*) FROM calls'),0)
        held1=self.db.execute('SELECT state,requested_provider,executed_provider,detail FROM jobs WHERE id=%s',(jid1,)).fetchone()
        self.assertEqual(held1['state'],'Paused')
        self.assertEqual(held1['requested_provider'],'agy')
        self.assertEqual(held1['executed_provider'],'')
        self.assertIn('Study is on hold. The Mac allows Codex and the web requests Antigravity.',held1['detail'])

        # Smoke test uses identical route conflict check and stays held before quota
        s_res,_=manage.run_smoke_test_command(self.db,execute=True,confirmed=True,gen=lambda *_:self.fail(),now='2026-12-26T10:01:00+05:30')
        self.assertEqual(s_res['state'],'Held')
        self.assertEqual(s_res['launch_delta'],0)
        self.assertIn('Study is on hold. The Mac allows Codex and the web requests Antigravity.',s_res['detail'])

        # Resolving by updating web preference + retry (still blocked if paused or cap 0, then runs once on codex and preserves requested_provider='agy')
        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='save_mode_controls',mode='custom',paused='1',daily_limit='0',
                    daily_budget_minutes='90',quiet_hours='23:00-06:30',enable_kinds=['study'],route_study='codex',
                ))
                app.save(self.db,dict(action='retry',id=str(jid1)))
        engine.step(self.db,lambda *_:self.fail('Pause/0 cap must block resolved route'),now='2026-12-26T10:05:00+05:30')
        self.assertEqual(self.one('SELECT count(*) FROM calls'),0)

        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='save_mode_controls',mode='custom',paused='0',daily_limit='4',
                    daily_budget_minutes='90',quiet_hours='23:00-06:30',enable_kinds=['study'],route_study='codex',
                ))
        engine.step(self.db,lambda prov,_:(calls.append(prov),contracts.example('study'))[1],now='2026-12-26T10:10:00+05:30')
        self.assertEqual(calls,['codex'])
        done1=self.db.execute('SELECT state,requested_provider,executed_provider FROM jobs WHERE id=%s',(jid1,)).fetchone()
        self.assertEqual(done1,{'state':'Draft','requested_provider':'agy','executed_provider':'codex'})

        # Direction 2 + Mixed setup: Mac allows Study->agy & Build->codex; Web requests Study->codex & Build->codex
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='custom',paused=False,enable=['study','build'],daily_limit=4,codex_confirmed=True,
            route={'study':'agy','build':'codex','create':'agy','review':'codex'},
        )))
        with patch.dict(os.environ,{'FOUR_SYSTEMS_CLOUD':'1'},clear=False):
            with self.db.transaction():
                app.save(self.db,dict(
                    action='save_mode_controls',mode='custom',paused='0',daily_limit='4',
                    daily_budget_minutes='90',quiet_hours='23:00-06:30',
                    enable_kinds=['study','build'],route_study='codex',route_build='codex',
                ))
                j_study_hold=engine.put(self.db,'study','Dir2 Study',(SOURCE/'examples/study.txt').read_text(),key='dir2-study',requested_provider='codex')
                j_build_run=engine.put(self.db,'build','Mixed Build',(SOURCE/'examples/build.txt').read_text(),key='mixed-build',requested_provider='codex')

        mixed_provs=[]
        engine.step(self.db,lambda p,pr:(mixed_provs.append(p),contracts.example('build' if 'tasks' in pr else 'study'))[1],now='2026-12-26T10:15:00+05:30')
        self.assertEqual(mixed_provs,['codex'])
        held2=self.db.execute('SELECT state,requested_provider,detail FROM jobs WHERE id=%s',(j_study_hold,)).fetchone()
        self.assertEqual(held2['state'],'Paused')
        self.assertEqual(held2['requested_provider'],'codex')
        self.assertIn('Study is on hold. The Mac allows Antigravity and the web requests Codex.',held2['detail'])
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(j_build_run,)).fetchone()['state'],'Draft')

    def test_recheck2_invalid_inbox_files_savepoint_isolation_and_db_outage_separation(self):
        import psycopg
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',paused=False,enable=['study','build'],daily_limit=4,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        with self.db.transaction():
            valid_study=engine.queue(self.db,'study',(SOURCE/'examples/study.txt').read_text())

        big=self.path/'inbox/build/big.diff'
        big.write_text('+' + ('a'*27199),encoding='utf-8')
        empty=self.path/'inbox/build/empty.txt'
        empty.write_text('',encoding='utf-8')
        spaces=self.path/'inbox/build/spaces.txt'
        spaces.write_text('   \n\t ',encoding='utf-8')
        over1=self.path/'inbox/build/over24001.diff'
        over1.write_text('b'*24001,encoding='utf-8')
        exact=self.path/'inbox/build/exact24000.diff'
        exact.write_text('c'*24000,encoding='utf-8')
        for f in (big,empty,spaces,over1,exact):
            os.utime(f,(1,1))

        ran=[]
        engine.step(self.db,lambda p,pr:(ran.append('build' if 'tasks' in pr else 'study'),contracts.example('build' if 'tasks' in pr else 'study'))[1],now='2026-12-26T12:00:00+05:30')
        self.assertEqual(ran.count('study'),1)
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE id=%s',(valid_study,)).fetchone()['state'],'Draft')
        # Zero partial sources from the 4 rejected files; only exact24000.diff saved 1 source and 1 build job
        self.assertEqual(self.one('SELECT count(*) FROM sources'),1)
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='build'"),1)
        self.assertEqual(len(big.read_text(encoding='utf-8')),27200)

        errs=(self.path/'outbox/inbox-errors.txt').read_text(encoding='utf-8')
        for fname in ('big.diff','over24001.diff','empty.txt','spaces.txt'):
            self.assertIn(fname,errs)

        # Correcting big.diff queues it once on the next scan without truncating
        for f in (empty,spaces,over1):
            f.unlink()
        fixed_diff='--- a/f.py\n+++ b/f.py\n@@ -1 +1 @@\n-1\n+2\n'
        big.write_text(fixed_diff,encoding='utf-8')
        os.utime(big,(2,2))
        with self.db.transaction():
            engine.scan(self.db)
            engine.scan(self.db)
        self.assertEqual(self.one("SELECT count(*) FROM jobs WHERE kind='build'"),2)

        # Genuine database outages (OperationalError) must propagate separately, never swallowed as file errors
        another=self.path/'inbox/build/outage_check.diff'
        another.write_text('valid diff',encoding='utf-8')
        os.utime(another,(3,3))
        with patch.object(engine,'store_source',side_effect=psycopg.OperationalError('Simulated DB disconnect')):
            with self.assertRaises(psycopg.OperationalError):
                engine.scan(self.db)

    def test_recheck3_consecutive_days_command_linking_double_confirm_and_cache_reuse(self):
        import omnibox, study_timer
        (self.path/'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only',paused=False,enable=['study','create'],daily_limit=6,
            route={'study':'agy','build':'agy','create':'agy','review':'agy'},
        )))
        cmd_txt=(
            'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
            'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on LEFT JOIN. I have 45 minutes tomorrow.'
        )
        notes_txt=(
            'An INNER JOIN returns only rows with matching keys in both tables. '
            'A LEFT JOIN keeps every row from the left table and fills unmatched right columns with NULL. '
            'Filtering a right-table column in WHERE drops NULL rows and turns LEFT JOIN into INNER JOIN.'
        )
        study_draft=dict(
            title='DBMS Week 3 · SQL Joins',
            summary='LEFT JOIN keeps unmatched left rows as NULL.',
            cards=[
                dict(question='Q1?',answer='A1',quote='An INNER JOIN returns only rows with matching keys'),
                dict(question='Q2?',answer='A2',quote='fills unmatched right columns with NULL'),
                dict(question='Q3?',answer='A3',quote='drops NULL rows and turns LEFT JOIN into INNER JOIN'),
            ],
        )

        # Day 1: Preview + double Confirm
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-25T14:00:00+05:30')):
            with self.db.transaction():
                p1=omnibox.submit_command(self.db,cmd_txt,supplied_notes=notes_txt,preview_only=True)
                omnibox.confirm_preview_command(self.db,p1['command_id'],p1['plan']['preview_revision'])
                omnibox.confirm_preview_command(self.db,p1['command_id'],p1['plan']['preview_revision'])
        c1=p1['command_id']

        # Day 2: Preview + double Confirm
        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-26T14:00:00+05:30')):
            with self.db.transaction():
                p2=omnibox.submit_command(self.db,cmd_txt,supplied_notes=notes_txt,preview_only=True)
                omnibox.confirm_preview_command(self.db,p2['command_id'],p2['plan']['preview_revision'])
                omnibox.confirm_preview_command(self.db,p2['command_id'],p2['plan']['preview_revision'])
        c2=p2['command_id']
        self.assertEqual([r['kind'] for r in self.db.execute('SELECT kind FROM jobs WHERE command_id=%s ORDER BY id',(c1,)).fetchall()],['study','create'])
        self.assertEqual([r['kind'] for r in self.db.execute('SELECT kind FROM jobs WHERE command_id=%s ORDER BY id',(c2,)).fetchall()],['study','create'])

        launches=[]
        engine.step(self.db,lambda p,pr:(launches.append(p),contracts.example('create') if 'scenes' in pr else study_draft)[1],now='2026-12-26T14:10:00+05:30')
        self.assertEqual(len(launches),2)

        # Accept Day 1 drafts -> Day 1 Completed, then repeat on Day 3 -> 0 new model calls and both jobs linked under Day 3!
        for r in self.db.execute('SELECT id FROM jobs WHERE command_id=%s ORDER BY id',(c1,)).fetchall():
            with self.db.transaction():
                engine.decide(self.db,r['id'],'accept')
        self.assertEqual(self.db.execute('SELECT state FROM commands WHERE id=%s',(c1,)).fetchone()['state'],'Completed')

        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-27T14:00:00+05:30')):
            with self.db.transaction():
                p3=omnibox.submit_command(self.db,cmd_txt,supplied_notes=notes_txt,preview_only=True)
                omnibox.confirm_preview_command(self.db,p3['command_id'],p3['plan']['preview_revision'])
                omnibox.confirm_preview_command(self.db,p3['command_id'],p3['plan']['preview_revision'])
        c3=p3['command_id']
        self.assertEqual([r['kind'] for r in self.db.execute('SELECT kind FROM jobs WHERE command_id=%s ORDER BY id',(c3,)).fetchall()],['study','create'])
        engine.step(self.db,lambda *_:self.fail('Day 3 cache reuse must spend 0 calls'),now='2026-12-27T14:10:00+05:30')
        self.assertEqual(len(launches),2)

    def test_recheck4_time_budget_only_combined_units_and_unclear_budget_resolution(self):
        import omnibox, study_timer
        (self.path/'style.css').write_text((SOURCE/'style.css').read_text())
        notes='LEFT JOIN preserves all left rows even without any right match.'

        with patch.object(study_timer,'now_ist',return_value=study_timer.parse_ts('2026-12-26T10:00:00+05:30')):
            with self.db.transaction():
                r15=omnibox.submit_command(
                    self.db,
                    'I finished DBMS Week 3 on SQL joins. Here are my notes. Prepare revision questions, '
                    'schedule practice tomorrow at 6 pm and draft a 30-second Hinglish reel on LEFT JOIN. I have only 15 minutes tomorrow.',
                    supplied_notes=notes,
                )
                r90=omnibox.submit_command(
                    self.db,
                    'I finished PDSA Week 2 on Merge Sort. Here are my notes. Prepare revision questions, '
                    'schedule practice tomorrow at 8 pm and draft a 30-second Hinglish reel on Merge Sort. I have 1 hour 30 minutes tomorrow.',
                    supplied_notes='Merge sort runs in O(n log n) worst-case time.',
                )
                r_unclear=omnibox.submit_command(
                    self.db,
                    'I finished BDM Week 1 on Balance Sheets. Here are my notes. Prepare revision questions, '
                    'schedule practice tomorrow at 10 pm and draft a 30-second Hinglish reel. I have only a little time tomorrow.',
                    supplied_notes='Assets equal liabilities plus equity.',
                )

            self.assertEqual(self.db.execute('SELECT coalesce(sum(duration_minutes),0) AS m FROM schedule_slots WHERE command_id=%s',(r15['command_id'],)).fetchone()['m'],15)
            self.assertEqual(self.db.execute('SELECT coalesce(sum(duration_minutes),0) AS m FROM schedule_slots WHERE command_id=%s',(r90['command_id'],)).fetchone()['m'],90)
            self.assertEqual(r_unclear['state'],'NeedsInput')
            self.assertEqual(self.one('SELECT count(*) FROM schedule_slots WHERE command_id=%s' % r_unclear['command_id']),0)

            today_html=app.render(self.db,'today',{})
            self.assertIn('Confirm budget &amp; book slots',today_html)

            # Owner supplies exact 20-minute budget -> books 20m (<=20m) and transitions to Active
            with self.db.transaction():
                app.save(self.db,dict(action='command_supply_budget',id=str(r_unclear['command_id']),budget_minutes='20'))
            self.assertEqual(self.db.execute('SELECT state FROM commands WHERE id=%s',(r_unclear['command_id'],)).fetchone()['state'],'Active')
            self.assertEqual(self.db.execute('SELECT coalesce(sum(duration_minutes),0) AS m FROM schedule_slots WHERE command_id=%s',(r_unclear['command_id'],)).fetchone()['m'],20)

    def test_notes_and_time_clarifications_in_either_order(self):
        import omnibox, study_timer
        (self.path / 'style.css').write_text((SOURCE / 'style.css').read_text())
        cmd = ('I finished DBMS Week 3 on SQL joins. Here are my notes. Prepare revision questions, '
               'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on LEFT JOIN. '
               'I have only a little time tomorrow.')
        now = study_timer.parse_ts('2026-12-26T10:00:00+05:30')
        for first in ('notes', 'time'):
            with self.subTest(first=first), self.db.transaction(force_rollback=True), patch.object(study_timer, 'now_ist', return_value=now):
                cid = omnibox.submit_command(self.db, cmd)['command_id']
                notes = dict(action='command_supply_notes', id=str(cid), notes_text='LEFT JOIN keeps all rows on the left.')
                time_input = dict(action='command_supply_budget', id=str(cid), budget_minutes='20')
                a, b = (notes, time_input) if first == 'notes' else (time_input, notes)
                app.save(self.db, a)
                def status():
                    return self.db.execute('SELECT state FROM commands WHERE id=%s', (cid,)).fetchone()['state']
                self.assertEqual(status(), 'NeedsInput')
                self.assertEqual(self.one('SELECT count(*) FROM jobs'), 0)
                if first == 'notes':
                    self.assertEqual(self.one('SELECT count(*) FROM schedule_slots'), 0)
                    self.assertIn('command_supply_budget', app.render(self.db, 'today', {}))
                with self.assertRaises(ValueError):
                    app.save(self.db, a)
                app.save(self.db, b)
                self.assertEqual(status(), 'Active')
                slots = self.db.execute('SELECT duration_minutes,source_id FROM schedule_slots WHERE command_id=%s', (cid,)).fetchall()
                self.assertEqual([s['duration_minutes'] for s in slots], [20])
                self.assertIsNotNone(slots[0]['source_id'])
                jobs = self.db.execute('SELECT kind FROM jobs WHERE command_id=%s ORDER BY kind', (cid,)).fetchall()
                self.assertEqual([r['kind'] for r in jobs], ['create', 'study'])
                self.assertEqual(self.one('SELECT count(*) FROM calls'), 0)

    def test_preview_confirm_notes_and_range_budget_either_order_no_premature_ai_or_duplicates(self):
        import omnibox, study_timer
        (self.path / 'style.css').write_text((SOURCE / 'style.css').read_text())
        (self.path / 'settings.json').write_text(json.dumps(dict(
            mode='antigravity_only', paused=False, enable=['study', 'create'], daily_limit=4,
            route={'study': 'agy', 'build': 'agy', 'create': 'agy', 'review': 'agy'},
        )))
        cmd = (
            'I finished DBMS Week 3 on SQL joins. Here are my notes. Prepare revision questions, '
            'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on LEFT JOIN. '
            'I have 15 or 30 minutes tomorrow.'
        )
        now = study_timer.parse_ts('2026-12-26T10:30:00+05:30')
        for first in ('notes', 'time'):
            with self.subTest(first=first), self.db.transaction(force_rollback=True), patch.object(study_timer, 'now_ist', return_value=now):
                prev = omnibox.submit_command(self.db, cmd, preview_only=True)
                cid = prev['command_id']
                rev = prev['plan']['preview_revision']
                omnibox.confirm_preview_command(self.db, cid, rev)

                notes_act = dict(action='command_supply_notes', id=str(cid), notes_text='LEFT JOIN keeps all rows on the left even without a right match.')
                time_act = dict(action='command_supply_budget', id=str(cid), budget_minutes='45')
                a, b = (notes_act, time_act) if first == 'notes' else (time_act, notes_act)

                app.save(self.db, a)
                # Active worker polling after only 1 of the 2 clarifications MUST NOT run premature AI calls!
                engine.step(self.db, lambda *_: self.fail('Worker must not run AI before both notes and budget are supplied'), now=now)
                self.assertEqual(self.one('SELECT count(*) FROM jobs'), 0)
                self.assertEqual(self.one('SELECT count(*) FROM calls'), 0)

                app.save(self.db, b)
                # Duplicate confirmations or repeated attempts must raise ValueError and create 0 duplicate jobs
                with self.assertRaises(ValueError):
                    app.save(self.db, notes_act)
                with self.assertRaises(ValueError):
                    app.save(self.db, time_act)
                omnibox.confirm_preview_command(self.db, cid, rev)

                self.assertEqual(self.db.execute('SELECT state FROM commands WHERE id=%s', (cid,)).fetchone()['state'], 'Active')
                slots = self.db.execute('SELECT duration_minutes,source_id FROM schedule_slots WHERE command_id=%s ORDER BY starts_at', (cid,)).fetchall()
                self.assertEqual([s['duration_minutes'] for s in slots], [30, 15])
                self.assertTrue(all(s['source_id'] is not None for s in slots))
                jobs = self.db.execute('SELECT kind FROM jobs WHERE command_id=%s ORDER BY kind', (cid,)).fetchall()
                self.assertEqual([r['kind'] for r in jobs], ['create', 'study'])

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
