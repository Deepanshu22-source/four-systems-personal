"""A local study, project, and content journal. Run with python3 app.py."""
import contextvars
from datetime import date, timedelta
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import json, os, re
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl, urlencode
import secrets
import database, psycopg
from psycopg.types.json import Jsonb
import webbrowser
import ui, engine, git_inspect, analytics, study_timer, practice_paper, calendar_ics
from workflows import (
    STAGES, QUIZ_OPTIONS, next_review, study_prompt, work_prompt,
    week_summary, coach_prompt, validate_quiz, grade_quiz,
    normalize_goal, classify_goal_match,
)

BASE = Path(__file__).resolve().parent
TOKEN = secrets.token_urlsafe()
TOKEN_CTX = contextvars.ContextVar('csrf_token', default=TOKEN)
CLOUD_CTX = contextvars.ContextVar('cloud_mode', default=False)
PAGES = {'study':'Study', 'build':'Build', 'create':'Create', 'review':'Review','jobs':'Jobs','tasks':'Checklist'}

def _in_cloud():
    return CLOUD_CTX.get() or database.is_cloud()

def connect():
    db=database.connect()
    if not _in_cloud():
        engine.init(db)
    return db

def rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args)]

def summary(db):
    snaps = rows(db, 'SELECT * FROM reel_metrics')
    effective_work = analytics.effective_work_items(rows(db, 'SELECT * FROM work'), snaps)
    return week_summary(study_timer.today_ist(),
        rows(db, 'SELECT a.*,c.topic,c.question FROM attempts a JOIN cards c ON a.card=c.id ORDER BY a.id DESC'),
        rows(db, 'SELECT * FROM cards'), effective_work,
        rows(db, 'SELECT * FROM goals ORDER BY id DESC'),
        rows(db, 'SELECT * FROM quiz_attempts ORDER BY id DESC'),
        rows(db, 'SELECT * FROM study_sessions ORDER BY id DESC'))

def _get_preview(db):
    if db.execute("SELECT to_regclass('four_systems.web_state') AS r").fetchone()['r']:
        row = db.execute("SELECT payload FROM web_state WHERE key='analytics_preview'").fetchone()
        if row and isinstance(row['payload'],dict):
            return row['payload']
    if not _in_cloud():
        pfile = engine.BASE / 'outbox' / 'analytics-preview.json'
        if pfile.exists():
            return json.loads(pfile.read_text())
    return None

def _set_preview(db, obj):
    if db.execute("SELECT to_regclass('four_systems.web_state') AS r").fetchone()['r']:
        db.execute(
            "INSERT INTO web_state(key,payload,updated_at) VALUES('analytics_preview',%s,%s) "
            "ON CONFLICT (key) DO UPDATE SET payload=EXCLUDED.payload,updated_at=EXCLUDED.updated_at",
            (Jsonb(obj),study_timer.now_ist().isoformat(timespec='seconds')),
        )
    if not _in_cloud():
        pfile = engine.BASE / 'outbox' / 'analytics-preview.json'
        if pfile.parent.exists():
            pfile.write_text(json.dumps(obj,ensure_ascii=False))

def _clear_preview(db):
    if db.execute("SELECT to_regclass('four_systems.web_state') AS r").fetchone()['r']:
        db.execute("DELETE FROM web_state WHERE key='analytics_preview'")
    if not _in_cloud():
        (engine.BASE / 'outbox' / 'analytics-preview.json').unlink(missing_ok=True)
def save(db, data):
    """All edits happen here. The return value selects the next screen."""
    action = data['action']
    today = study_timer.today_ist()
    day = today.isoformat()
    ident = int(data.get('id') or 0)
    def required(key):
        if not data.get(key):
            raise ValueError(key)
        return data[key]

    if action=='check':
        key=required('task')
        if not key.isalnum(): raise ValueError('task')
        if not db.execute('DELETE FROM checks WHERE task=%s',(key,)).rowcount:
            db.execute('INSERT INTO checks VALUES(%s)',(key,))
        return '/tasks#'+key
    if action=='submit':
        kind=required('kind')
        req_prov=data.get('requested_provider') or data.get('route_'+kind) or None
        engine.queue(db,kind,required('source'),requested_provider=req_prov)
        return '/jobs'
    if action in ['retry','dismiss','accept','approve_route']:
        selected_indices=None
        if action=='accept' and data.get('goal_preview')=='1':
            raw_idxs=data.get('goal_idx') or []
            if isinstance(raw_idxs,str):
                raw_idxs=[raw_idxs] if raw_idxs else []
            selected_indices={int(x) for x in raw_idxs if str(x).isdecimal()}
        engine.decide(db,ident,action,selected_indices=selected_indices)
        return '/jobs'
    if action == 'card':
        values = (required('topic'),data['notes'],required('question'),required('answer'))
        if ident:
            db.execute('UPDATE cards SET topic=%s,notes=%s,question=%s,answer=%s WHERE id=%s', values+(ident,))
        else:
            db.execute('INSERT INTO cards(topic,notes,question,answer,due) VALUES(%s,%s,%s,%s,%s)',values+(day,))
        return '/study'
    if action == 'grade':
        card = db.execute('SELECT * FROM cards WHERE id=%s FOR UPDATE',(ident,)).fetchone()
        if not card or card['due'] > day:
            return '/study'
        right = int(data['grade'] == 'yes')
        streak,due = next_review(today,right,card['streak'])
        db.execute('INSERT INTO attempts(card,day,correct,mistake) VALUES(%s,%s,%s,%s)',
                   (ident,day,right,data['mistake']))
        db.execute('UPDATE cards SET streak=%s,due=%s WHERE id=%s',(streak,due,ident))
        return '/study'
    if action == 'quiz':
        q = validate_quiz(data)
        values = (q['topic'],q['question'],q['choice_a'],q['choice_b'],
                  q['choice_c'],q['choice_d'],q['correct_option'],q['explanation'])
        if ident:
            db.execute('UPDATE quizzes SET topic=%s,question=%s,choice_a=%s,choice_b=%s,choice_c=%s,choice_d=%s,correct_option=%s,explanation=%s WHERE id=%s',
                       values+(ident,))
        else:
            db.execute('INSERT INTO quizzes(topic,question,choice_a,choice_b,choice_c,choice_d,correct_option,explanation,created) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                       values+(day,))
        return '/study#quizzes'
    if action == 'quiz_attempt':
        quiz = db.execute('SELECT id,correct_option FROM quizzes WHERE id=%s',(ident,)).fetchone()
        if not quiz:
            raise ValueError('quiz')
        chosen = data.get('chosen_option','').strip()
        right = grade_quiz(quiz['correct_option'],chosen)
        attempt_id = db.execute('INSERT INTO quiz_attempts(quiz,day,chosen_option,correct) VALUES(%s,%s,%s,%s) RETURNING id',
                                (ident,day,chosen,right)).fetchone()['id']
        return f'/study?attempt={attempt_id}#quiz-{ident}'
    if action in STAGES:
        if data['stage'] not in STAGES[action]:
            raise ValueError('stage')
        for key in ['views','saves']:
            if data.get(key) and (not data[key].isascii() or not data[key].isdecimal() or len(data[key])>18):
                raise ValueError(key)
        post_id = analytics.validate_post_id(data.get('post_id',''),allow_empty=True) if action == 'create' else ''
        source_job = int(data['source_job']) if str(data.get('source_job','')).isdecimal() else None
        values = (required('title'),required('brief'),data['stage'],data['evidence'],
                  data['next_step'],data.get('views',''),data.get('saves',''),post_id,day)
        if ident:
            db.execute('UPDATE work SET title=%s,brief=%s,stage=%s,evidence=%s,next_step=%s,views=%s,saves=%s,post_id=%s,updated=%s WHERE id=%s AND kind=%s',
                       values+(ident,action))
        else:
            ident = db.execute('INSERT INTO work(title,brief,stage,evidence,next_step,views,saves,post_id,updated,created,kind,source_job) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id',
                               values+(day,action,source_job)).fetchone()['id']
        return f'/{action}?id={ident}'
    if action == 'goal':
        title = required('title')
        norm = normalize_goal(title)
        if not norm:
            raise ValueError('title')
        existing_open = rows(db,'SELECT id,title,priority FROM goals WHERE done=0')
        dup = next((g for g in existing_open if normalize_goal(g['title']) == norm), None)
        if dup:
            db.execute('UPDATE goals SET updated=%s WHERE id=%s',(day,dup['id']))
        else:
            active_open = sum(1 for g in existing_open if g.get('priority',1) == 1)
            prio = 1 if active_open < 3 else 0
            db.execute('INSERT INTO goals(title,updated,priority) VALUES(%s,%s,%s)',(title,day,prio))
    elif action == 'goal_priority':
        mode = data.get('mode','')
        if mode == 'backlog':
            db.execute('UPDATE goals SET priority=0,updated=%s WHERE id=%s AND done=0',(day,ident))
        elif mode == 'promote':
            active_open = db.execute('SELECT count(*) AS n FROM goals WHERE done=0 AND priority=1 AND id<>%s',(ident,)).fetchone()['n']
            if active_open >= 3:
                raise ValueError('Choose at most 3 active weekly priorities. Move one priority to Backlog or mark it Done first.')
            db.execute('UPDATE goals SET priority=1,updated=%s WHERE id=%s AND done=0',(day,ident))
        else:
            raise ValueError('action')
    elif action == 'toggle':
        db.execute('UPDATE goals SET done=1-done,updated=%s WHERE id=%s',(day,ident))
    elif action == 'reflection':
        ident = db.execute('INSERT INTO reviews(day,summary,reflection) VALUES(%s,%s,%s) RETURNING id',
                           (day,summary(db),required('reflection'))).fetchone()['id']
        return f'/review?id={ident}'
    elif action == 'select_repo':
        cfg = engine.settings()
        if data.get('clear') == '1':
            cfg['repo'] = ''
            engine.save_settings(cfg)
            return '/build#git-summary'
        root = git_inspect.validate_repo(required('repo_path'))
        cfg['repo'] = str(root)
        engine.save_settings(cfg)
        return '/build#git-summary'
    elif action == 'git_build':
        repo = engine.settings()['repo']
        if not repo:
            raise ValueError('repo')
        selected = data.get('files') or []
        if isinstance(selected,str):
            selected = [selected] if selected else []
        if data.get('mode') == 'preview':
            git_inspect.extract_excerpts(repo,selected)
            query = urlencode([('preview','1'),*[('files',f) for f in selected]])
            return f'/build?{query}#git-summary'
        source = git_inspect.build_git_job_source(data.get('brief',''),repo,selected)
        engine.queue(db,'build',source,label='Git '+Path(repo).name)
        return '/jobs'
    elif action == 'analytics_preview':
        if data.get('cancel') == '1':
            _clear_preview(db)
            return '/create#analytics'
        file_arg = '' if _in_cloud() else data.get('file_path','')
        raw = analytics.load_export_text(data.get('json_text',''),file_arg)
        reels = rows(db,"SELECT * FROM work WHERE kind='create'")
        snaps = rows(db,'SELECT post_id,observed_at,views,saves,extra FROM reel_metrics')
        plan = analytics.plan_import(raw,reels,snaps)
        _set_preview(db,{'raw':raw,'digest':plan['digest']})
        return '/create?analytics_preview=1#analytics'
    elif action == 'analytics_import':
        saved = _get_preview(db)
        if not saved:
            raise ValueError('Preview changes before importing.')
        if not data.get('digest') or data.get('digest') != saved.get('digest'):
            raise ValueError('Preview mismatch. Preview changes again before importing.')
        reels = rows(db,"SELECT * FROM work WHERE kind='create' FOR UPDATE")
        snaps = rows(db,'SELECT post_id,observed_at,views,saves,extra FROM reel_metrics')
        plan = analytics.plan_import(saved['raw'],reels,snaps)
        if plan['digest'] != saved['digest']:
            raise ValueError('Records changed since preview. Preview again.')
        for item in plan['items']:
            if item['is_noop']:
                continue
            db.execute(
                'INSERT INTO reel_metrics(work_id,post_id,observed_at,views,saves,extra,created) VALUES(%s,%s,%s,%s,%s,%s,%s)',
                (item['work_id'],item['post_id'],item['observed_at'],item['views'],item['saves'],Jsonb(item['extra']),day),
            )
            if item['updates_reel']:
                db.execute(
                    "UPDATE work SET views=%s,saves=%s,updated=%s WHERE id=%s AND kind='create'",
                    (str(item['views']),str(item['saves']),day,item['work_id']),
                )
        _clear_preview(db)
        return '/create#analytics'
    elif action == 'timer_start':
        study_timer.start_session(db,required('topic'),data.get('estimated_minutes',''))
        return '/study#timer'
    elif action == 'timer_pause':
        study_timer.pause_session(db,ident)
        return '/study#timer'
    elif action == 'timer_resume':
        study_timer.resume_session(db,ident)
        return '/study#timer'
    elif action == 'timer_stop':
        study_timer.stop_session(db,ident)
        return '/study#timer'
    elif action == 'paper_start':
        practice_paper.start_paper(db)
        return '/study#practice-paper'
    elif action == 'paper_finish':
        practice_paper.finish_writing(db,ident,data)
        return '/study#practice-paper'
    elif action == 'paper_grade':
        practice_paper.grade_paper(db,ident,data)
        return '/study#practice-paper'
    elif action == 'export_ics':
        if _in_cloud():
            return '/goals.ics'
        goals = rows(db,'SELECT * FROM goals WHERE done=0 ORDER BY id')
        calendar_ics.write_goals_ics(goals,engine.BASE/'outbox'/'goals.ics')
        return '/review?ics=1'
    else:
        raise ValueError('action')
    return '/review'

def h(value):
    return escape(str(value),quote=True)

def field(key, label, value='', lines=0, needed=False, hint=''):
    attrs = f'name="{key}" placeholder="{h(hint)}" ' + ('required' if needed else '')
    if lines:
        widget = f'<textarea {attrs} rows="{lines}">{h(value)}</textarea>'
    else:
        numeric = 'type="number" min="0"' if key in ('views','saves','estimated_minutes') else ''
        widget = f'<input {numeric} {attrs} value="{h(value)}">'
    return f'<label>{h(label)}{widget}</label>'

def form(action, ident=0):
    return f"""<form method="post" action="/save">
    <input type="hidden" name="token" value="{TOKEN_CTX.get()}">
    <input type="hidden" name="action" value="{action}">
    <input type="hidden" name="id" value="{ident}">"""

def prompt_box(prompt):
    return f"""<details><summary>Get AI prompt</summary>
    <p>Check for private details before pasting this into your chat.</p>
    <textarea readonly aria-label="AI prompt" rows="7">{h(prompt)}</textarea>
    <button type="button" class="alt copy">Copy prompt</button></details>"""

def grid(left, right):
    return f'<div class="grid"><div>{left}</div><div>{right}</div></div>'

def timer_section(db):
    active = db.execute("SELECT * FROM study_sessions WHERE state IN ('Running','Paused') LIMIT 1").fetchone()
    completed = rows(db,"SELECT * FROM study_sessions WHERE state='Completed' ORDER BY ended_at DESC,id DESC LIMIT 12")
    all_completed = rows(db,"SELECT * FROM study_sessions WHERE state='Completed'")
    tstat = study_timer.summarize_window(study_timer.today_ist(),all_completed)

    left = '<section id="timer"><h2>Study session timer</h2>'
    left += '<small>Measures active study time excluding pauses in Asia/Kolkata (IST). Planned estimates stay separate from observed time.</small>'
    if not active:
        left += form('timer_start')
        left += field('topic','Study topic',needed=True,hint='DBMS · B+ Tree Indexing')
        left += field('estimated_minutes','Optional planned estimate (minutes, stored separately)',hint='45')
        left += '<button>Start timer</button></form>'
    else:
        sid = active['id']
        live_secs = active['active_seconds']
        if active['state'] == 'Running' and active['segment_started_at']:
            delta = max(0,int((study_timer.now_ist() - study_timer.parse_ts(active['segment_started_at'])).total_seconds()))
            live_secs += delta
        est_note = (
            f" · Separate estimate: {active['estimated_minutes']} min"
            if active['estimated_minutes'] is not None else ''
        )
        left += f"""<article><div class="split"><b>{h(active['topic'])}</b><span class="tag">{h(active['state'])}</span></div>
        <p>Observed active time: <strong id="live-timer" class="live-clock" data-base="{active['active_seconds']}" data-start="{h(active['segment_started_at'] or '')}">{h(study_timer.minutes_label(live_secs))}</strong>{h(est_note)}</p>
        <div class="row">"""
        if active['state'] == 'Running':
            left += form('timer_pause',sid) + '<button class="alt">Pause</button></form>'
        else:
            left += form('timer_resume',sid) + '<button class="alt">Resume</button></form>'
        left += form('timer_stop',sid) + '<button>Stop & log session</button></form></div></article>'
    left += '</section>'

    right = '<section><h2>Observed study time (7 days)</h2>'
    right += f"<p><b>{h(tstat['observed_label'])}</b> active across {tstat['completed_sessions']} completed session(s) (pauses excluded)."
    if tstat['estimated_sessions']:
        right += f"<br><small>Separate planned estimates: {tstat['estimated_minutes']} min across {tstat['estimated_sessions']} session(s) (not added to observed time).</small>"
    right += '</p>'
    if not completed:
        right += '<small>Start, pause, resume and stop a session on the left to record observed study time for your weekly review.</small>'
    for s in completed[:6]:
        est_txt = f" · Planned estimate: {s['estimated_minutes']} min" if s['estimated_minutes'] is not None else ''
        right += (
            f"<article><div class=\"split\"><b>{h(s['topic'])}</b>"
            f"<span class=\"tag\">{h(study_timer.minutes_label(s['active_seconds']))} observed</span></div>"
            f"<small>{h(study_timer.format_ist(s['started_at']))} → {h(study_timer.format_ist(s['ended_at']))}{h(est_txt)}</small></article>"
        )
    right += '</section>'
    return grid(left,right)

def quiz_section(db, args):
    attempt_id = int(args.get('attempt',0) or 0)
    sample = {}
    if 'quiz_example' in args:
        sample = dict(
            topic='DBMS · Keys & Normalisation',
            question='In R(student_id, email, course_id) where student_id -> email and (student_id, course_id) is the primary key, why does R violate 2NF?',
            choice_a='email has a partial dependency on part of the candidate key',
            choice_b='course_id is a foreign key to another relation',
            choice_c='student_id contains repeating multi-valued groups',
            choice_d='Every attribute is already functionally dependent on the full key',
            correct_option='A',
            explanation='email depends on student_id alone, which is a proper subset of the composite candidate key (student_id, course_id).',
        )
    left = '<section id="quizzes"><div class="split"><h2>New multiple-choice quiz</h2><a href="/study?quiz_example=1#quizzes">Try quiz example</a></div>'
    left += form('quiz') + field('topic','Topic',sample.get('topic',''),needed=True)
    left += field('question','Four-choice question',sample.get('question',''),3,True)
    for letter in QUIZ_OPTIONS:
        k = 'choice_' + letter.lower()
        left += field(k,f'Option {letter}',sample.get(k,''),needed=True)
    opts = '<option value="">Choose one option</option>' + ''.join(
        f'<option value="{letter}" {"selected" if sample.get("correct_option")==letter else ""}>Option {letter}</option>'
        for letter in QUIZ_OPTIONS
    )
    left += f'<label>Correct option (hidden until submission)<select name="correct_option" required>{opts}</select></label>'
    left += field('explanation','Explanation (shown only after submission)',sample.get('explanation',''),2)
    left += '<button>Save quiz</button></form></section>'

    # Never select correct_option or explanation for unsubmitted quiz display.
    quizzes = rows(db,'SELECT id,topic,question,choice_a,choice_b,choice_c,choice_d,created FROM quizzes ORDER BY id DESC')
    history = rows(db,'SELECT id,quiz,day,correct FROM quiz_attempts ORDER BY id DESC')
    feedback = None
    if attempt_id > 0:
        feedback = db.execute(
            'SELECT qa.id,qa.quiz,qa.day,qa.chosen_option,qa.correct,q.correct_option,q.explanation,'
            'q.choice_a,q.choice_b,q.choice_c,q.choice_d '
            'FROM quiz_attempts qa JOIN quizzes q ON q.id=qa.quiz WHERE qa.id=%s',
            (attempt_id,),
        ).fetchone()

    right = '<section><h2>Multiple-choice quizzes</h2><small>Answers remain hidden until you submit an attempt.</small>'
    if not quizzes:
        right += '<p>Add a four-choice question on the left (or click Try quiz example) to build your quiz bank.</p>'
    for q in quizzes:
        qid = q['id']
        q_hist = [a for a in history if a['quiz'] == qid]
        right += f'<article id="quiz-{qid}"><b>{h(q["topic"])}</b><p>{h(q["question"])}</p>'
        right += form('quiz_attempt',qid)
        for letter in QUIZ_OPTIONS:
            text = q['choice_' + letter.lower()]
            right += f'<label class="choice"><input type="radio" name="chosen_option" value="{letter}" required><span><b>{letter}.</b> {h(text)}</span></label>'
        right += '<button>Submit answer</button></form>'
        if feedback and feedback['quiz'] == qid:
            ans_letter = feedback['correct_option']
            ans_text = feedback['choice_' + ans_letter.lower()]
            verdict = (
                f"Correct — Option {ans_letter} ({ans_text})."
                if feedback['correct']
                else f"Incorrect — you chose {feedback['chosen_option']}. Correct answer: Option {ans_letter} ({ans_text})."
            )
            detail = verdict + ('\n' + feedback['explanation'] if feedback['explanation'] else '')
            right += f'<p><div class="answer">{h(detail)}</div></p>'
        if q_hist:
            wins = sum(a['correct'] for a in q_hist)
            latest = 'Correct' if q_hist[0]['correct'] else 'Missed'
            right += f'<p><small>Attempts: {wins}/{len(q_hist)} correct · Latest ({q_hist[0]["day"]}): {latest}</small></p>'
        right += '</article>'
    return grid(left,right+'</section>')

def practice_paper_section(db):
    active = db.execute("SELECT * FROM practice_papers WHERE state IN ('Writing','Reviewing') LIMIT 1").fetchone()
    graded = rows(db,"SELECT * FROM practice_papers WHERE state='Graded' ORDER BY submitted_at DESC,id DESC LIMIT 6")

    left = '<section id="practice-paper"><h2>Timed weekly practice paper</h2>'
    left += '<small>Practise up to 10 recall cards (prioritising recent mistakes) under a timer. Answers stay hidden until you stop the clock.</small>'
    if not active:
        candidates = practice_paper.select_practice_cards(db)
        if not candidates:
            left += '<p>Add recall cards above to generate your first timed practice paper.</p>'
        else:
            left += f'<p>Ready: <b>{len(candidates)}</b> question(s) prioritised by 7-day mistakes and due dates.</p>'
            left += form('paper_start') + '<button>Start timed practice paper</button></form>'
    elif active['state'] == 'Writing':
        pid = active['id']
        elapsed = max(0,int((study_timer.now_ist() - study_timer.parse_ts(active['started_at'])).total_seconds()))
        # Deliberately omit answer column while Writing.
        card_map = {
            r['id']: r for r in rows(db,'SELECT id,topic,question FROM cards WHERE id = ANY(%s)',(list(active['card_ids']),))
        }
        left += f"""<p><span class="tag">Writing</span> Elapsed time: <strong id="paper-timer" class="live-clock" data-base="0" data-start="{h(active['started_at'])}">{h(study_timer.minutes_label(elapsed))}</strong></p>"""
        left += form('paper_finish',pid)
        for idx,cid in enumerate(active['card_ids'],1):
            c = card_map.get(cid)
            if not c:
                continue
            left += f'<article><b>{idx}. {h(c["topic"])}</b><p>{h(c["question"])}</p>'
            left += field(f'response_{cid}','Your written answer (unaided)',lines=2) + '</article>'
        left += '<button>Finish writing & stop clock</button></form>'
    else:
        pid = active['id']
        card_map = {
            r['id']: r for r in rows(db,'SELECT id,topic,question,answer FROM cards WHERE id = ANY(%s)',(list(active['card_ids']),))
        }
        left += f"""<p><span class="tag">Reviewing</span> Clock stopped at <b>{h(study_timer.minutes_label(active['duration_seconds']))}</b>. Compare each answer and grade honestly.</p>"""
        left += form('paper_grade',pid)
        for idx,cid in enumerate(active['card_ids'],1):
            c = card_map.get(cid)
            if not c:
                continue
            written = (active['responses'] or {}).get(str(cid),'') or '(left blank)'
            left += f'<article><b>{idx}. {h(c["topic"])}</b><p>{h(c["question"])}</p>'
            left += f'<p><small>Your written response:</small><br>{h(written)}</p>'
            left += f'<div class="answer">{h(c["answer"])}</div>'
            left += (
                f'<div class="row">'
                f'<label class="choice"><input type="radio" name="grade_{cid}" value="yes" required><span>Got it</span></label>'
                f'<label class="choice"><input type="radio" name="grade_{cid}" value="no" required><span>Missed it</span></label>'
                f'</div>'
            )
            left += field(f'mistake_{cid}','Optional misconception note') + '</article>'
        left += '<button>Save practice paper grades</button></form>'
    left += '</section>'

    right = '<section><h2>Practice paper history</h2>'
    if not graded:
        right += '<p>Completed practice papers record your score and completion time here (and update due cards automatically).</p>'
    for p in graded:
        right += (
            f"<article><div class=\"split\"><b>Score: {p['score']} / {p['total']}</b>"
            f"<span class=\"tag\">{h(study_timer.minutes_label(p['duration_seconds']))}</span></div>"
            f"<small>Completed {h(study_timer.format_ist(p['submitted_at']))}</small></article>"
        )
    right += '</section>'
    return grid(left,right)

def study(db, ident, example, args=None):
    args = args or {}
    cards = rows(db,'SELECT * FROM cards ORDER BY due,id')
    due = [c for c in cards if c['due'] <= study_timer.today_ist().isoformat()]
    card = next((c for c in cards if c['id']==ident),{})
    if example:
        card = dict(topic='DBMS · Keys',notes='A candidate key is a minimal superkey. I often forget what minimal means.',
                    question='If student_id alone uniquely identifies a row, is (student_id, name) a candidate key? Why?',
                    answer='No. It is a superkey, but removing name still leaves a unique identifier. A candidate key must be minimal.')
    left = '<section><div class="split"><h2>' + ('Edit card' if ident else 'New recall card') + '</h2><a href="/study?example=1">Try example</a></div>'
    left += form('card',ident) + field('topic','Topic',card.get('topic',''),needed=True)
    left += field('notes','Your explanation and source notes',card.get('notes',''),4)
    left += field('question','Recall question',card.get('question',''),2,True)
    left += field('answer','Answer checked against your material',card.get('answer',''),3,True)
    left += '<button>Save card</button></form>'
    if ident:
        left += '<a href="/study">Cancel edit</a>'
    left += '</section>'
    right = f'<section class="tinted"><h2>Due for recall · {len(due)}</h2>'
    if due:
        c = due[0]
        right += f"""<small>{h(c['topic'])}</small><h3>{h(c['question'])}</h3>
        <p>Answer aloud or on paper before opening the answer.</p>
        <details><summary>Reveal answer and score</summary><div class="answer">{h(c['answer'])}</div>
        {form('grade',c['id'])}{field('mistake','What did you miss?',lines=2)}
        <div class="row"><button name="grade" value="no" class="alt">Missed it</button>
        <button name="grade" value="yes">Got it</button></div></form></details>"""
    elif cards:
        right += f"All caught up. Next review on {cards[0]['due']}."
    else:
        right += 'Start with the sample DBMS card. Save it, try the question, then mark your recall.'
    right += '</section><section><h2>Card library</h2><small>Misses return tomorrow. Correct answers return in 3, 7, 14 and then 30 days.</small>'
    for c in cards:
        right += f"""<article><div class="split"><b>{h(c['topic'])}</b><a href="/study?id={c['id']}">Edit</a></div>
        <p>{h(c['question'])}</p><small>Due {c['due']} · {c['streak']} correct in a row</small>
        {prompt_box(study_prompt(c['topic'],c['notes']+'\nPractice question: '+c['question']))}</article>"""
    return grid(left,right+'</section>') + timer_section(db) + practice_paper_section(db) + quiz_section(db,args)

def git_section(args):
    if _in_cloud():
        left = '<section id="git-summary"><div class="split"><h2>Read-only Git repository</h2><span class="tag">Mac-only</span></div>'
        left += '<p>Local Mac Git directory inspection runs on your MacBook dashboard (<code>http://127.0.0.1:4747</code>).</p>'
        left += '<small>From your phone or cloud browser, paste a sanitised diff or feature brief directly into Build above or Jobs.</small></section>'
        right = '<section><h2>Mac worker bridge</h2><p>Any Build job queued from your phone is stored in Supabase and processed automatically by your Mac worker when your laptop wakes.</p></section>'
        return grid(left,right)
    args = args or {}
    repo = engine.settings()['repo']
    prechecked = args.get('files') or []
    if isinstance(prechecked,str):
        prechecked = [prechecked] if prechecked else []

    left = '<section id="git-summary"><h2>Read-only Git repository</h2>'
    left += '<small>Inspect one local repository without modifying files, running code or pushing changes. Private settings and generated files are excluded.</small>'
    left += form('select_repo') + field('repo_path','Local Git repository path',repo,hint='/Users/.../my-repo')
    left += '<div class="row"><button>Inspect repository</button>'
    if repo:
        left += '<button name="clear" value="1" class="alt">Clear selection</button>'
    left += '</div></form>'

    info = None
    repo_error = ''
    if repo:
        try:
            info = git_inspect.summarize_repo(repo)
        except (ValueError,OSError) as err:
            repo_error = str(err)

    if info and args.get('preview') == '1' and prechecked:
        try:
            bundle = git_inspect.extract_excerpts(repo,prechecked)
            left += f'<details open><summary>Selected excerpt preview ({len(bundle["selected"])} file(s))</summary><pre>{h(bundle["excerpts"])}</pre></details>'
        except ValueError as err:
            repo_error = str(err)
    left += '</section>'

    right = '<section><h2>Git change summary</h2>'
    if repo_error:
        right += f'<p>{h(repo_error)}</p>'
    elif not info:
        right += '<p>Choose one local Git repository on the left to view changed filenames and line counts before selecting excerpts.</p>'
    else:
        right += f'<div class="split"><b>{h(info["name"])} · branch {h(info["branch"])}</b><span class="tag">{len(info["files"])} eligible</span></div>'
        if info['excluded']:
            shown = ', '.join(info['excluded'][:5]) + (' …' if len(info['excluded']) > 5 else '')
            right += f'<p><small>Excluded {len(info["excluded"])} private/generated file(s): {h(shown)}</small></p>'
        if not info['files']:
            right += '<p>No eligible uncommitted text changes found in this repository.</p>'
        else:
            right += '<small>Select specific file excerpts to preview or include in a Build job:</small>'
            right += form('git_build')
            for f in info['files']:
                checked = 'checked' if f['path'] in prechecked else ''
                right += (
                    f'<label class="choice"><input type="checkbox" name="files" value="{h(f["path"])}" {checked}>'
                    f'<span><b>{h(f["path"])}</b> · {h(f["status"])} (+{f["added"]} / -{f["deleted"]})</span></label>'
                )
            right += field('brief','Feature goal or review focus (required to queue)',lines=3,
                           hint='Verify missed-question filtering skips None values and preserves attempt score.')
            right += '<div class="row"><button name="mode" value="preview" class="alt">Preview selected excerpts</button>'
            right += '<button name="mode" value="queue">Queue Build job</button></div></form>'
    right += '</section>'
    return grid(left,right)

def analytics_section(db, args, form_data=None):
    args = args or {}
    form_data = form_data or {}
    saved_preview = _get_preview(db)
    sample_json = ''
    sample_file = ''
    if form_data.get('action') == 'analytics_preview':
        sample_json = form_data.get('json_text','')
        sample_file = form_data.get('file_path','')
    elif 'analytics_example' in args:
        sample_day = (study_timer.today_ist() - timedelta(days=1)).isoformat()
        existing_posts = [
            r['post_id'] for r in rows(db,"SELECT post_id FROM work WHERE kind='create' AND post_id<>'' ORDER BY id")
        ]
        p1 = existing_posts[0] if existing_posts else 'reel-overfitting-01'
        p2 = existing_posts[1] if len(existing_posts) > 1 else None
        posts = [
            {
                'post_id': p1,
                'observed_at': f'{sample_day}T18:00:00+05:30',
                'views': 2000,
                'saves': 12,
                'watch_time_sec': 14200,
                'shares': 19,
                'follows': 5,
            }
        ]
        if p2:
            posts.append({
                'post_id': p2,
                'observed_at': f'{sample_day}T18:05:00+05:30',
                'views': 0,
                'saves': 0,
                'shares': 0,
                'window': '0h-initial',
            })
        sample_json = json.dumps({'posts': posts}, indent=2)
    elif args.get('analytics_preview') == '1' and saved_preview:
        sample_json = saved_preview.get('raw','')

    left = '<section id="analytics"><div class="split"><h2>Local JSON reel analytics</h2><a href="/create?analytics_example=1#analytics">Try sample JSON</a></div>'
    left += '<small>Match exports by Stable post ID, capture observation time (10-minute clock tolerance), treat identical re-imports as no-ops, preserve unknown metrics and preview before import.</small>'
    left += form('analytics_preview')
    if not _in_cloud():
        left += field('file_path','Optional local .json file path',sample_file,hint='/path/to/reels-export.json')
    left += field('json_text','Paste JSON export' if _in_cloud() else 'Or paste local JSON export',sample_json,lines=8)
    left += '<button>Preview changes</button></form></section>'

    right = '<section><h2>Analytics preview & snapshots</h2>'
    if args.get('analytics_preview') == '1' and saved_preview:
        try:
            reels = rows(db,"SELECT * FROM work WHERE kind='create'")
            snaps = rows(db,'SELECT post_id,observed_at,views,saves,extra FROM reel_metrics')
            plan = analytics.plan_import(saved_preview['raw'],reels,snaps)
            new_count = sum(1 for i in plan['items'] if not i['is_noop'])
            noop_count = sum(1 for i in plan['items'] if i['is_noop'])
            right += f'<b>Pending import preview (nothing saved yet) · {new_count} new, {noop_count} unchanged no-op</b>'
            for item in plan['items']:
                rate_label = (
                    f"{item['rate_per_1000']:.1f} saves per 1,000 views"
                    if item['rate_per_1000'] is not None
                    else '0 views (rate pending)'
                )
                extra_txt = json.dumps(item['extra'],ensure_ascii=False,sort_keys=True) if item['extra'] else 'none'
                obs_ist = study_timer.format_ist(item['observed_at'])
                if item['is_noop']:
                    change_line = (
                        f"<b>Already recorded (no-op):</b> {item['views']} views · {item['saves']} saves "
                        f"matches existing snapshot at {h(obs_ist)}. Current reel metrics stay "
                        f"<b>{h(item['current_views'])} views · {h(item['current_saves'])} saves</b>."
                    )
                elif not item['updates_reel']:
                    change_line = (
                        f"Historical snapshot to record: <b>{item['views']} views · {item['saves']} saves</b> ({h(rate_label)})<br>"
                        f"<b>Current reel metrics unchanged:</b> kept at latest observation "
                        f"(<b>{h(item['current_views'])} views · {h(item['current_saves'])} saves</b> from {h(item['newest_observed_at'])})."
                    )
                else:
                    change_line = (
                        f"Views: {h(item['old_views'])} → <b>{item['views']}</b> · "
                        f"Saves: {h(item['old_saves'])} → <b>{item['saves']}</b> · <b>{h(rate_label)}</b>"
                    )
                right += (
                    f"<article><b>{h(item['title'])}</b> · <span class=\"tag\">{h(item['post_id'])}</span>"
                    f"<p><small>Observed: {h(obs_ist)}</small><br>"
                    f"{change_line}<br>"
                    f"<small>Preserved extra metrics: {h(extra_txt)}</small></p></article>"
                )
            btn_label = 'Acknowledge no-op' if new_count == 0 else 'Confirm and import'
            right += '<div class="row">'
            right += form('analytics_import') + f'<input type="hidden" name="digest" value="{h(plan["digest"])}"><button>{btn_label}</button></form>'
            right += form('analytics_preview') + '<button name="cancel" value="1" class="alt">Cancel preview</button></form></div>'
        except ValueError as err:
            right += f'<div class="notice error" role="alert"><p>{h(err)}</p></div>'

    recent = rows(db,'SELECT rm.*,w.title FROM reel_metrics rm JOIN work w ON w.id=rm.work_id ORDER BY rm.observed_at DESC,rm.id DESC LIMIT 10')
    if not recent and args.get('analytics_preview') != '1':
        right += '<p>Assign a Stable post ID to a reel above, then preview a local JSON export to inspect changes before importing.</p>'
    for snap in recent:
        rate = analytics.saves_per_1000(snap['views'],snap['saves'])
        rate_str = f'{rate:.1f} saves per 1,000 views' if rate is not None else '0 views (rate pending)'
        extra_str = json.dumps(snap['extra'],ensure_ascii=False,sort_keys=True) if snap['extra'] else ''
        quarantined = analytics.is_future_observation(snap['observed_at'])
        q_badge = ' <span class="tag warn">Quarantined · future timestamp</span>' if quarantined else ''
        right += f"<article><div class=\"split\"><b>{h(snap['title'])}</b><span><span class=\"tag\">{h(snap['post_id'])}</span>{q_badge}</span></div>"
        right += f"<small>Observed {h(study_timer.format_ist(snap['observed_at']))} · {snap['views']} views · {snap['saves']} saves · <b>{h(rate_str)}</b></small>"
        if extra_str:
            right += f"<br><small>Extra metrics: {h(extra_str)}</small>"
        right += '</article>'
    right += '</section>'
    return grid(left,right)

def work(db, kind, ident, example, args=None, form_data=None):
    form_data = form_data or {}
    build = kind == 'build'
    raw_items = rows(db,'SELECT * FROM work WHERE kind=%s ORDER BY updated DESC,id DESC',(kind,))
    items = raw_items if build else analytics.effective_work_items(raw_items,rows(db,'SELECT * FROM reel_metrics'))
    record = next((w for w in items if w['id']==ident),{})
    if form_data.get('action') == kind:
        record = {**record, **form_data}
    elif example:
        if build:
            record = dict(title='Retry missed questions',brief='After a mock test, show only incorrect answers for that attempt. Keep the original score. Handle a perfect score with an empty state.',
                          next_step='Write a test with two wrong answers and one correct answer.')
        else:
            record = dict(title='Why a model fails on new data',brief='Explain overfitting to beginners in Hinglish. Show a student memorising a practice paper and then facing a new one.',
                          post_id='reel-overfitting-01',
                          next_step='Compare two opening lines and storyboard the first five seconds.')
    noun = 'feature' if build else 'reel'
    left = f'<section><div class="split"><h2>{"Edit" if ident else "New"} {noun}</h2><a href="/{kind}?example=1">Try example</a></div>'
    left += form(kind,ident) + field('title','Title',record.get('title',''),needed=True)
    left += field('brief','User need and acceptance criteria' if build else 'Audience, idea and sources',record.get('brief',''),4,True)
    left += '<label>Stage<select name="stage">' + ''.join(f'<option {"selected" if s==record.get("stage") else ""}>{s}</option>' for s in STAGES[kind]) + '</select></label>'
    left += field('evidence','Code changes and actual test results' if build else 'Script, fact checks and audience response',record.get('evidence',''),3)
    if not build:
        left += field('post_id','Stable post ID (optional, for JSON analytics import)',record.get('post_id',''),hint='reel-overfitting-01')
        left += '<div class="row">'+field('views','Views',record.get('views',''))+field('saves','Saves',record.get('saves',''))+'</div>'
    left += field('next_step','Next action',record.get('next_step',''),2)
    left += f'<div class="row"><button>Save {noun}</button><a href="/{kind}">Clear form</a></div></form></section>'
    right = '<section class="tinted"><h2>'+('Test before shipping' if build else 'Run one experiment')+'</h2>'
    if build:
        right += 'Save a small feature. Use its prompt to plan tests, implement one change, then record what passed and what failed.'
    else:
        right += 'Save a topic, then use its prompt to draft a script. After publishing, log results at a consistent age, such as 48 hours.'
    right += '</section><section><h2>'+('Feature log' if build else 'Reel log')+'</h2>'
    if not items:
        right += '<p>Your first saved entry and its AI prompt will appear here.</p>'
    known_jobs = {r['id'] for r in rows(db,'SELECT id FROM jobs')}
    for w in sorted(items,key=lambda w:w['id']!=ident):
        right += f"""<article><div class="split"><span class="tag">{h(w['stage'])}</span>
        <a href="/{kind}?id={w['id']}">Edit</a></div><h3>{h(w['title'])}</h3>"""
        if not build and w.get('post_id'):
            q_note = ' · <span class="tag warn">Quarantined future/demo snapshot</span>' if w.get('quarantined_metrics') else ''
            right += f'<small>Post ID: <b>{h(w["post_id"])}</b>{q_note}</small>'
        right += f"<p>{h(w['next_step']) or 'Choose a next action'}</p>"
        ev_raw = (w.get('evidence') or '').strip()
        linked_jid = w.get('source_job')
        if not linked_jid and ev_raw:
            m = re.search(r'(?:outbox/job-|Job #)(\d+)',ev_raw)
            if m:
                linked_jid = int(m.group(1))
        if linked_jid and linked_jid not in known_jobs:
            linked_jid = None
        if ev_raw:
            clean_ev = re.sub(r'Draft in outbox/job-(\d+)/draft\.txt\.',r'Accepted from Job #\1 draft.',ev_raw)
            right += f'<p><small>{h(clean_ev)}</small></p>'
        if linked_jid:
            right += f'<p><a class="btn alt" href="/jobs?open={linked_jid}#job-{linked_jid}">Open draft (#{linked_jid})</a></p>'
        if not build and w['views'] != '':
            if int(w['views']) > 0 and w['saves'] != '':
                right += f"<b>{1000*int(w['saves'])/int(w['views']):.1f} saves per 1,000 views</b> <small>({h(w['views'])} views · {h(w['saves'])} saves)</small>"
            elif int(w['views']) == 0:
                right += '<b>0 views logged · rate pending</b>'
        right += prompt_box(work_prompt(w)) + '</article>'
    extra = git_section(args) if build else analytics_section(db,args,form_data)
    return grid(left,right+'</section>') + extra

def review(db,ident,args=None):
    args = args or {}
    reports = rows(db,'SELECT * FROM reviews ORDER BY id DESC')
    old = next((r for r in reports if r['id']==ident),{})
    report = old.get('summary') or summary(db)
    if old:
        left = (
            f'<section class="tinted"><h2>Saved review · Historical snapshot ({h(old["day"])})</h2>'
            f'<small>Recorded on {h(old["day"])} — due-card counts and logs below reflect that date, not today\'s live queue.</small>'
            f'<pre>{h(report)}</pre>'
            f'<p>{h(old["reflection"])}</p><a href="/review">Return to live summary</a>'
        )
    else:
        left = f'<section class="tinted"><h2>Last seven days (live · IST)</h2><pre>{h(report)}</pre>'
    left += prompt_box(coach_prompt(report,old.get('reflection',''))) + '</section>'
    if not old:
        left += '<section><h2>Sunday check-in</h2>'+form('reflection')
        left += field('reflection','What slowed you down? How much time do you have next week?',lines=4,needed=True)
        left += '<button>Save review</button></form></section>'

    all_goals = rows(db,'SELECT * FROM goals ORDER BY done,priority DESC,id ASC')
    open_goals = [g for g in all_goals if not g['done']]
    done_goals = [g for g in all_goals if g['done']]
    active_goals = [g for g in open_goals if g.get('priority',1) == 1][:3]
    active_ids = {g['id'] for g in active_goals}
    backlog_goals = [g for g in open_goals if g['id'] not in active_ids]
    open_count = len(open_goals)

    right = (
        f'<section><h2>Current weekly priorities ({len(active_goals)} of 3)</h2>'
        f'<p>Focus on at most three outcomes this week. Extra open commitments stay safely in Backlog below.</p>'
        + form('goal')
        + field('title','Outcome',needed=True,hint='Solve 5 SQL joins unaided')
        + '<button>Add commitment</button></form>'
    )
    if open_count:
        right += '<div class="row" style="margin-top:12px">'
        if not _in_cloud():
            right += form('export_ics') + '<button class="alt">Save outbox/goals.ics</button></form>'
        right += '<a class="btn alt" href="/goals.ics">Download goals.ics</a></div>'
        if args.get('ics') == '1':
            right += f'<p><small>Saved {open_count} open commitment(s) to outbox/goals.ics with stable UIDs (safe to re-import without duplicates).</small></p>'
    if not active_goals:
        right += '<p><small>No active priority selected yet. Add an outcome above or promote one from Backlog.</small></p>'
    for g in active_goals:
        others = [o for o in open_goals if o['id'] != g['id']]
        mk, matched = classify_goal_match(g['title'], others)
        overlap_tag = f' <span class="tag warn">Overlaps "{h(matched["title"])}"</span>' if mk in ('exact','overlap') and matched else ''
        right += (
            f'<article><div class="split"><span>{h(g["title"])}{overlap_tag}</span>'
            f'<div class="row">'
            f'{form("goal_priority",g["id"])}<input type="hidden" name="mode" value="backlog"><button class="alt">Park in backlog</button></form>'
            f'{form("toggle",g["id"])}<button>Done</button></form>'
            f'</div></div></article>'
        )
    right += '</section>'

    right += f'<section><h2>Backlog ({len(backlog_goals)} parked)</h2>'
    if not backlog_goals:
        right += '<small>Commitments beyond your top 3 park here automatically so your weekly plan stays focused.</small>'
    for g in backlog_goals:
        others = [o for o in open_goals if o['id'] != g['id']]
        mk, matched = classify_goal_match(g['title'], others)
        overlap_tag = f' <span class="tag warn">Overlaps "{h(matched["title"])}"</span>' if mk in ('exact','overlap') and matched else ''
        promote_btn = (
            f'{form("goal_priority",g["id"])}<input type="hidden" name="mode" value="promote"><button class="alt">Promote to top 3</button></form>'
            if len(active_goals) < 3 else ''
        )
        right += (
            f'<article><div class="split"><span>{h(g["title"])}{overlap_tag}</span>'
            f'<div class="row">{promote_btn}{form("toggle",g["id"])}<button class="alt">Done</button></form></div></div></article>'
        )
    if done_goals:
        right += '<hr style="border:none;border-top:1px solid var(--line);margin:16px 0"><small><b>Completed commitments</b></small>'
        for g in done_goals[:8]:
            right += (
                f'<article>{form("toggle",g["id"])}<div class="split">'
                f'<span class="done">{h(g["title"])}</span>'
                f'<button class="alt">Reopen</button></div></form></article>'
            )
    right += '</section><section><h2>Saved reviews</h2>'
    if not reports:
        right += '<small>Save a check-in to keep a dated historical snapshot of your week.</small>'
    for r in reports:
        right += f"""<article><a href="/review?id={r['id']}">{r['day']} (historical) · {h(r['reflection'][:55])}</a></article>"""
    return grid(left,right+'</section>')

def page_for_action(action):
    if action == 'check':
        return 'tasks'
    if action in {'card','grade','quiz','quiz_attempt','timer_start','timer_pause','timer_resume','timer_stop','paper_start','paper_finish','paper_grade'}:
        return 'study'
    if action in {'build','select_repo','git_build'}:
        return 'build'
    if action in {'create','analytics_preview','analytics_import'}:
        return 'create'
    if action in {'goal','toggle','goal_priority','reflection','export_ics'}:
        return 'review'
    return 'jobs'

def friendly_error(err, data=None):
    msg = str(err).strip() if err else ''
    field_labels = {
        'topic':'Topic', 'question':'Question', 'answer':'Answer',
        'title':'Title', 'brief':'Brief', 'reflection':'Reflection',
        'source':'Source text', 'kind':'Workflow', 'repo_path':'Repository path',
        'task':'Checklist task ID', 'stage':'Valid workflow stage',
    }
    if msg in field_labels:
        return f'Required or invalid field: {field_labels[msg]}.'
    return msg or 'Validation failed. Review your inputs and try again.'

def render(db,page,args,error='',form_data=None):
    args = args or {}
    form_data = form_data or {}
    ident = int(args.get('id',0) or form_data.get('id',0) or 0)
    example = 'example' in args and not ident
    heading,subtitle = {
        'jobs':('Automation queue','Review each draft before it enters your journal. Dismissed records stay in your private database.'),
        'tasks':('Your build checklist','Follow the setup steps, then verify each workflow. Select a task ID to mark it complete.'),
        'study':('What can you recall?', 'Turn one lecture into a question you can answer without notes.'),
        'build':('Build one small feature.', 'Define success, run your tests and keep the evidence.'),
        'create':('Make one idea clear.', 'Plan a short explainer and track how viewers respond.'),
        'review':('How did the week go?', 'Use your recent work to choose what to do next.')
    }[page]
    nav = ''.join(f'<a class="{"on" if k==page else ""}" href="/{k}">{v}</a>' for k,v in PAGES.items())
    if page == 'jobs':
        body = ui.jobs(db,form,field,h,args=args,form_data=form_data)
    elif page == 'tasks':
        body = ui.checklist(db,form,h)
    elif page == 'study':
        body = study(db,ident,example,args)
    elif page == 'review':
        body = review(db,ident,args)
    else:
        body = work(db,page,ident,example,args,form_data=form_data)
    banner = (
        f'<section class="notice error" role="alert"><b>Submission not saved</b><p>{h(error)}</p></section>'
        if error else ''
    )
    auth_controls = ''
    if _in_cloud():
        tok = h(TOKEN_CTX.get())
        auth_controls = (
            f'<div class="row">'
            f'<form method="post" action="/logout"><input type="hidden" name="token" value="{tok}">'
            f'<button class="alt">Sign out</button></form>'
            f'<form method="post" action="/logout"><input type="hidden" name="token" value="{tok}">'
            f'<input type="hidden" name="all" value="1"><button class="alt">Sign out all</button></form>'
            f'</div>'
        )
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{PAGES[page]} · Four Systems</title><style>{(BASE/'style.css').read_text()}</style>
    <main><header><strong>Four Systems</strong><div class="row"><small>{study_timer.today_ist():%a, %d %b %Y} · IST · Supabase Postgres</small>{auth_controls}</div></header>
    <nav>{nav}</nav><h1>{heading}</h1><p>{subtitle}</p>{banner}{body}
    <footer>Supabase Postgres · Queued data in enabled modules goes to the assigned AI service. Save edits before changing tabs.</footer></main>
    <script>
    for (const button of document.querySelectorAll('.copy')) {{
      button.onclick = async () => {{
        const box = button.previousElementSibling;
        box.select();
        try {{ await navigator.clipboard.writeText(box.value); button.textContent='Copied'; }}
        catch {{ button.textContent='Selected · press ⌘C or Ctrl+C'; }}
      }};
    }}
    for (const clock of document.querySelectorAll('.live-clock')) {{
      if (clock.dataset.start) {{
        const base = Number(clock.dataset.base || 0);
        const started = Date.parse(clock.dataset.start);
        setInterval(() => {{
          const secs = Math.max(0, base + Math.floor((Date.now() - started) / 1000));
          clock.textContent = secs < 60 ? `<1 min (${{secs}}s)` : `${{Math.floor(secs / 60)}}m ${{secs % 60}}s`;
        }}, 1000);
      }}
    }}
    const jobSrc = document.getElementById('job-source');
    const jobKind = document.getElementById('job-kind');
    const jobNote = document.getElementById('job-limit-note');
    if (jobSrc && jobKind && jobNote) {{
      const updateLimit = () => {{
        const totalMax = Number(jobNote.dataset.max || 24000);
        const revCtx = Number(jobNote.dataset.reviewCtx || 0);
        const effMax = jobKind.value === 'review' ? Math.max(1, totalMax - revCtx) : totalMax;
        jobSrc.maxLength = effMax;
        const left = Math.max(0, effMax - jobSrc.value.length);
        document.getElementById('job-char-remaining').textContent = left.toLocaleString();
        document.getElementById('job-char-max').textContent = effMax.toLocaleString();
      }};
      jobSrc.addEventListener('input', updateLimit);
      jobKind.addEventListener('change', updateLimit);
      updateLimit();
    }}
    </script></html>"""

class Handler(BaseHTTPRequestHandler):
    def ensure_db(self):
        if self.server.db.closed:
            self.server.db=connect()

    def unavailable(self):
        self.server.db.close()
        self.send_error(503,'Database unavailable. Reload and check the record before submitting again.')

    def do_GET(self):
        url = urlsplit(self.path)
        raw_page = url.path.strip('/')
        if self.headers.get('Host') != self.server.local_host:
            return self.send_error(403)
        if raw_page == 'goals.ics':
            try:
                self.ensure_db()
                ics = calendar_ics.build_goals_ics(rows(self.server.db,'SELECT * FROM goals WHERE done=0 ORDER BY id')).encode('utf-8')
            except psycopg.Error:
                return self.unavailable()
            self.send_response(200)
            self.send_header('Content-Type','text/calendar; charset=utf-8')
            self.send_header('Content-Disposition','attachment; filename="four-systems-goals.ics"')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(ics)))
            self.end_headers()
            self.wfile.write(ics)
            return
        page = raw_page or 'jobs'
        if page not in PAGES:
            return self.send_error(404)
        try:
            self.ensure_db()
            qpairs = parse_qsl(url.query)
            qargs = dict(qpairs)
            if any(k == 'files' for k,_ in qpairs):
                qargs['files'] = [v for k,v in qpairs if k == 'files' and v]
            body = render(self.server.db,page,qargs).encode()
        except psycopg.Error:
            return self.unavailable()
        except ValueError:
            return self.send_error(400)
        self.send_response(200)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != '/save' or self.headers.get('Host') != self.server.local_host:
            return self.send_error(403)
        try:
            length = int(self.headers.get('Content-Length',0))
            if not 0 < length <= 1000000:
                return self.send_error(413)
            pairs = parse_qsl(self.rfile.read(length).decode(),keep_blank_values=True)
            data = {k:v.strip() for k,v in pairs}
            for multi_key in ('files','goal_idx'):
                if any(k == multi_key for k,_ in pairs):
                    data[multi_key] = [v.strip() for k,v in pairs if k == multi_key and v.strip()]
            if data.get('token') != TOKEN:
                return self.send_error(403,'Reload the page and try again')
            self.ensure_db()
            db=self.server.db
            with db.transaction():
                db.execute("SELECT pg_advisory_xact_lock_shared(471933205)")
                target = save(db,data)
        except psycopg.Error:
            return self.unavailable()
        except (ValueError,KeyError) as err:
            err_page = page_for_action(data.get('action','')) if 'data' in locals() and isinstance(data,dict) else 'jobs'
            err_msg = friendly_error(err,data if 'data' in locals() else None)
            try:
                body = render(self.server.db,err_page,{},error=err_msg,form_data=data if 'data' in locals() else None).encode()
            except Exception:
                return self.send_error(400,err_msg)
            self.send_response(400)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Frame-Options','DENY')
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(303)
        self.send_header('Location',target)
        self.end_headers()

def start():
    preferred = int(os.environ.get('FOUR_SYSTEMS_PORT','4747'))
    try:
        srv = HTTPServer(('127.0.0.1',preferred), Handler)
    except OSError:
        srv = HTTPServer(('127.0.0.1',0), Handler)
    with srv as server:
        server.local_host = f'127.0.0.1:{server.server_port}'
        server.db = connect()
        url = 'http://' + server.local_host
        print('Open',url,'· Press Control+C to stop.',flush=True)
        webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.db.close()

def application(environ, start_response):
    import wsgi
    return wsgi.application(environ, start_response)

if __name__ == '__main__':
    start()
