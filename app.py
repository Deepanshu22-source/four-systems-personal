"""A local study, project, and content journal. Run with python3 app.py."""
import contextvars
from datetime import date, timedelta
from email.parser import BytesParser
from email.policy import default as email_default_policy
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import json, os, re
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl, urlencode
import secrets
import database, psycopg
from psycopg.types.json import Jsonb
import webbrowser
import ui, engine, git_inspect, analytics, study_timer, practice_paper, calendar_ics, omnibox, pwa, rules_engine, today_view
from workflows import (
    STAGES, QUIZ_OPTIONS, GOAL_STATUSES, IITM_COURSES,
    next_review, study_prompt, work_prompt,
    week_summary, coach_prompt, validate_quiz, grade_quiz,
    normalize_goal, classify_goal_match, subject_weekly_view,
)

BASE = Path(__file__).resolve().parent
TOKEN = secrets.token_urlsafe()
TOKEN_CTX = contextvars.ContextVar('csrf_token', default=TOKEN)
CLOUD_CTX = contextvars.ContextVar('cloud_mode', default=False)
PRIMARY_PAGES = {'today':'Today', 'study':'Study', 'build':'Build', 'create':'Create', 'review':'Review'}
SECONDARY_PAGES = {'rules':'Rules', 'jobs':'Jobs', 'tasks':'Checklist'}
PAGES = {**PRIMARY_PAGES, **SECONDARY_PAGES}
MULTI_FORM_KEYS = ('files', 'goal_idx', 'enable_kinds', 'card_idx', 'mcq_idx')

def parse_post_body(content_type, raw_bytes):
    ctype = (content_type or '').strip()
    if ctype.lower().startswith('multipart/form-data'):
        header = f'Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n'.encode('utf-8')
        msg = BytesParser(policy=email_default_policy).parsebytes(header + raw_bytes)
        data = {}
        lists = {k: [] for k in MULTI_FORM_KEYS}
        for part in msg.iter_parts():
            if part.get_content_disposition() != 'form-data':
                continue
            name = part.get_param('name', header='content-disposition')
            if not name:
                continue
            filename = part.get_filename()
            payload = part.get_payload(decode=True) or b''
            if filename is not None:
                if filename.strip() and payload:
                    data[name + '_filename'] = filename.strip()
                    data[name + '_bytes'] = payload
                continue
            val = payload.decode('utf-8', errors='replace').strip()
            data[name] = val
            if name in lists and val:
                lists[name].append(val)
        for k, vals in lists.items():
            if vals:
                data[k] = vals
        return data
    pairs = parse_qsl(raw_bytes.decode('utf-8'), keep_blank_values=True)
    data = {k: v.strip() for k, v in pairs}
    for multi_key in MULTI_FORM_KEYS:
        if any(k == multi_key for k, _ in pairs):
            data[multi_key] = [v.strip() for k, v in pairs if k == multi_key and v.strip()]
    return data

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
        rows(db, 'SELECT a.*,c.topic,c.question,c.course FROM attempts a JOIN cards c ON a.card=c.id ORDER BY a.id DESC')
        if database.has_os_schema(db)
        else rows(db, 'SELECT a.*,c.topic,c.question FROM attempts a JOIN cards c ON a.card=c.id ORDER BY a.id DESC'),
        rows(db, 'SELECT * FROM cards'), effective_work,
        rows(db, 'SELECT * FROM goals ORDER BY id DESC'),
        rows(db, 'SELECT * FROM quiz_attempts ORDER BY id DESC'),
        rows(db, 'SELECT * FROM study_sessions ORDER BY id DESC'),
        rows(db, 'SELECT * FROM practice_papers ORDER BY id DESC'))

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

    if action=='omnibox':
        notes_txt=data.get('notes_text','')
        skind='notes'
        if data.get('source_file_bytes'):
            extracted,skind=engine.extract_uploaded_bytes(data.get('source_file_filename','notes.txt'),data['source_file_bytes'])
            notes_txt=(notes_txt+'\n\n'+extracted).strip() if notes_txt else extracted
        res=omnibox.submit_command(
            db,
            data.get('command_text',''),
            supplied_notes=notes_txt,
            source_kind=skind,
            origin_label='Today omnibox',
            preview_only=(data.get('submit_mode')=='preview'),
        )
        return f"/today#cmd-{res['command_id']}"
    if action=='omnibox_confirm':
        rev=int(data.get('revision') or 0)
        res=omnibox.confirm_preview_command(
            db,
            ident,
            rev,
            use_suggested_slot=(data.get('use_suggested_slot')=='1'),
            task_choice=data.get('task_choice',''),
        )
        return f"/today#cmd-{res['command_id']}"
    if action=='command_supply_notes':
        notes_txt=data.get('notes_text','')
        skind='notes'
        if data.get('source_file_bytes'):
            extracted,skind=engine.extract_uploaded_bytes(data.get('source_file_filename','notes.txt'),data['source_file_bytes'])
            notes_txt=(notes_txt+'\n\n'+extracted).strip() if notes_txt else extracted
        omnibox.supply_missing_notes(db,ident,notes_txt,source_kind=skind)
        return f'/today#cmd-{ident}'
    if action=='command_accept_alt':
        omnibox.accept_conflict_alternative(db,ident)
        return f'/today#cmd-{ident}'
    if action=='command_budget_choice':
        omnibox.switch_command_budget_choice(db,ident,required('task_choice'))
        return f'/today#cmd-{ident}'
    if action=='command_supply_budget':
        omnibox.supply_missing_budget(db,ident,required('budget_minutes'))
        return f'/today#cmd-{ident}'
    if action=='slot_status':
        st=required('status')
        if st not in ('Planned','Started','Completed','Overdue','Deferred','Blocked','Cancelled'):
            raise ValueError('status')
        db.execute('UPDATE schedule_slots SET status=%s WHERE id=%s',(st,ident))
        return '/today#schedule'
    if action=='toggle_rule':
        rules_engine.set_rule_enabled(db,required('rule_key'),data.get('enabled')=='1')
        return '/rules'
    if action=='save_mode_controls':
        mode=data.get('mode','local_only')
        if mode not in rules_engine.PROVIDER_MODES:
            raise ValueError('Invalid provider mode.')
        lim=int(data.get('daily_limit') or 4)
        bud=int(data.get('daily_budget_minutes') or 90)
        if not (0<=lim<=20 and 10<=bud<=720):
            raise ValueError('Daily limit must be 0–20 and budget 10–720 minutes.')
        qh=data.get('quiet_hours','23:00-06:30')
        rules_engine.parse_quiet_hours(qh)
        en_raw=data.get('enable_kinds') or []
        if isinstance(en_raw,str):
            en_raw=[en_raw] if en_raw else []
        en_list=[k for k in en_raw if k in engine.rules]
        routes={}
        for k in engine.rules:
            rv=data.get('route_'+k,'agy')
            routes[k]=rv if rv in ('agy','codex') else 'agy'
        if mode=='local_only':
            en_list=[]
        elif mode=='antigravity_only':
            routes={k:'agy' for k in engine.rules}
        paused_flag=(data.get('paused')=='1')
        if not _in_cloud():
            cur=engine.settings()
            cur.update(mode=mode,paused=paused_flag,enable=en_list,route=routes,daily_limit=lim,daily_budget_minutes=bud,quiet_hours=qh)
            saved=engine.save_settings(cur)
            if engine._has_web_state(db):
                engine.save_owner_controls(db,saved,source='local_web')
        else:
            req_cfg=engine.requested_settings(db)
            req_cfg.update(mode=mode,paused=paused_flag,enable=en_list,route=routes,daily_limit=lim,daily_budget_minutes=bud,quiet_hours=qh)
            engine.save_owner_controls(db,req_cfg,source='cloud_web')
        return '/rules'
    if action=='check':
        key=required('task')
        if not key.isalnum(): raise ValueError('task')
        if not db.execute('DELETE FROM checks WHERE task=%s',(key,)).rowcount:
            db.execute('INSERT INTO checks VALUES(%s)',(key,))
        return '/tasks#'+key
    if action=='submit':
        kind=required('kind')
        req_prov=data.get('requested_provider') or data.get('route_'+kind) or None
        src_txt=required('source')
        if kind=='study' and len(src_txt)>24000 and data.get('auto_split')=='1':
            sid=engine.store_source(db,src_txt[:24000],lecture_title='Split Study Notes',origin_label='Jobs split')
            for idx,chunk in enumerate(engine._split_into_bounded_chunks(src_txt,22000),1):
                engine.queue(db,kind,chunk,label=f'Dashboard Part {idx}',requested_provider=req_prov,source_id=sid)
            return '/jobs'
        engine.queue(db,kind,src_txt,requested_provider=req_prov)
        return '/jobs'
    if action=='study_intake':
        course=data.get('course','').strip()
        week_lbl=data.get('week_label','').strip()
        lec_title=required('lecture_title')
        notes_txt=data.get('notes_text','')
        skind='notes'
        if data.get('source_file_bytes'):
            extracted,skind=engine.extract_uploaded_bytes(data.get('source_file_filename','lecture.txt'),data['source_file_bytes'])
            notes_txt=(notes_txt+'\n\n'+extracted).strip() if notes_txt else extracted
        if not notes_txt.strip():
            raise ValueError('Paste lecture notes or upload a .txt, .md, or text .pdf file.')
        if len(notes_txt)>24000 and data.get('auto_split')!='1':
            raise ValueError(f'Lecture has {len(notes_txt):,} characters (>24,000 limit). Tick "Safe-split long lecture" to split by page/heading without losing sections.')
        sid=engine.store_source(db,notes_txt[:24000],lecture_title=lec_title,course=course,week_label=week_lbl,source_kind=skind,origin_label='Study intake')
        header_tag=' · '.join(x for x in (course,week_lbl,lec_title) if x)
        chunks=engine._split_into_bounded_chunks(notes_txt,21000) if len(notes_txt)>23000 else [notes_txt]
        eff=engine.effective_settings(db)
        for idx,ch in enumerate(chunks,1):
            part_lbl=f'{header_tag} (Part {idx}/{len(chunks)})' if len(chunks)>1 else header_tag
            payload=f'{part_lbl}\n{ch}' if len(f'{part_lbl}\n{ch}')<=24000 else ch[:24000]
            engine.queue(db,'study',payload,label=f'Lecture · {part_lbl}',requested_provider=eff['route']['study'],source_id=sid)
        return '/jobs'
    if action in ['retry','dismiss','accept','approve_route','cancel']:
        selected_indices=None
        selected_cards=None
        selected_mcqs=None
        goal_actions=None
        if action=='accept':
            if data.get('goal_preview')=='1':
                raw_idxs=data.get('goal_idx') or []
                if isinstance(raw_idxs,str):
                    raw_idxs=[raw_idxs] if raw_idxs else []
                selected_indices={int(x) for x in raw_idxs if str(x).isdecimal()}
                goal_actions={}
                for k_field,v_field in data.items():
                    if k_field.startswith('goal_act_') and k_field[9:].isdecimal() and v_field in ('merge','keep','defer','skip'):
                        goal_actions[int(k_field[9:])]=v_field
            if data.get('study_preview')=='1':
                raw_c=data.get('card_idx') or []
                if isinstance(raw_c,str): raw_c=[raw_c] if raw_c else []
                selected_cards={int(x) for x in raw_c if str(x).isdecimal()}
                raw_m=data.get('mcq_idx') or []
                if isinstance(raw_m,str): raw_m=[raw_m] if raw_m else []
                selected_mcqs={int(x) for x in raw_m if str(x).isdecimal()}
        engine.decide(db,ident,action,selected_indices=selected_indices,selected_cards=selected_cards,selected_mcqs=selected_mcqs,goal_actions=goal_actions)
        return '/jobs'
    if action == 'card':
        values = (required('topic'),data.get('notes',''),required('question'),required('answer'))
        has_os = database.has_os_schema(db)
        course = data.get('course','').strip()
        week_lbl = data.get('week_label','').strip()
        lec_title = data.get('lecture_title','').strip()
        hint = data.get('hint','').strip()
        ckind = data.get('card_kind','recall')
        if ckind not in ('recall','application','definition'):
            ckind = 'recall'
        src_id = int(data['source_id']) if str(data.get('source_id','')).isdecimal() else None
        sjob = int(data['source_job']) if str(data.get('source_job','')).isdecimal() else None
        if ident:
            if has_os:
                db.execute(
                    'UPDATE cards SET topic=%s,notes=%s,question=%s,answer=%s,course=%s,week_label=%s,lecture_title=%s,hint=%s,card_kind=%s WHERE id=%s',
                    values+(course,week_lbl,lec_title,hint,ckind,ident),
                )
            else:
                db.execute('UPDATE cards SET topic=%s,notes=%s,question=%s,answer=%s WHERE id=%s', values+(ident,))
        else:
            if has_os:
                db.execute(
                    'INSERT INTO cards(topic,notes,question,answer,due,course,week_label,lecture_title,source_id,source_job,hint,card_kind) '
                    'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    values+(day,course,week_lbl,lec_title,src_id,sjob,hint,ckind),
                )
            else:
                db.execute('INSERT INTO cards(topic,notes,question,answer,due) VALUES(%s,%s,%s,%s,%s)',values+(day,))
        return '/study'
    if action == 'grade':
        card = db.execute('SELECT * FROM cards WHERE id=%s FOR UPDATE',(ident,)).fetchone()
        if not card or card['due'] > day:
            return '/study'
        right = int(data['grade'] == 'yes')
        streak,due = next_review(today,right,card['streak'])
        mistake = data.get('mistake','')
        own_attempt = data.get('own_attempt','')
        score_origin = data.get('score_origin','self')
        if score_origin not in ('self','automatic','ai_suggested'):
            score_origin = 'self'
        if database.has_os_schema(db):
            db.execute(
                'INSERT INTO attempts(card,day,correct,mistake,score_origin,own_attempt) VALUES(%s,%s,%s,%s,%s,%s)',
                (ident,day,right,mistake,score_origin,own_attempt),
            )
            if not right and rules_engine.is_rule_enabled(db,'repeat_mistake'):
                db.execute(
                    'UPDATE cards SET streak=%s,due=%s,miss_count=miss_count+1,last_misconception=%s WHERE id=%s',
                    (streak,due,mistake or card.get('last_misconception',''),ident),
                )
                rules_engine.record_rule_outcome(db,'repeat_mistake',f"Prioritised missed card #{ident} ({card['topic']}) for tomorrow")
            else:
                db.execute('UPDATE cards SET streak=%s,due=%s WHERE id=%s',(streak,due,ident))
        else:
            db.execute('INSERT INTO attempts(card,day,correct,mistake) VALUES(%s,%s,%s,%s)',(ident,day,right,mistake))
            db.execute('UPDATE cards SET streak=%s,due=%s WHERE id=%s',(streak,due,ident))
        return '/study'
    if action == 'quiz':
        q = validate_quiz(data)
        values = (q['topic'],q['question'],q['choice_a'],q['choice_b'],
                  q['choice_c'],q['choice_d'],q['correct_option'],q['explanation'])
        has_os = database.has_os_schema(db)
        course = data.get('course','').strip()
        src_id = int(data['source_id']) if str(data.get('source_id','')).isdecimal() else None
        sjob = int(data['source_job']) if str(data.get('source_job','')).isdecimal() else None
        if ident:
            if has_os:
                db.execute('UPDATE quizzes SET topic=%s,question=%s,choice_a=%s,choice_b=%s,choice_c=%s,choice_d=%s,correct_option=%s,explanation=%s,course=%s WHERE id=%s',
                           values+(course,ident))
            else:
                db.execute('UPDATE quizzes SET topic=%s,question=%s,choice_a=%s,choice_b=%s,choice_c=%s,choice_d=%s,correct_option=%s,explanation=%s WHERE id=%s',
                           values+(ident,))
        else:
            if has_os:
                db.execute('INSERT INTO quizzes(topic,question,choice_a,choice_b,choice_c,choice_d,correct_option,explanation,created,course,source_id,source_job) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                           values+(day,course,src_id,sjob))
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
        has_os = database.has_os_schema(db)
        if ident and action == 'build' and has_os and data['stage'] == 'Shipped':
            chk_row = db.execute('SELECT meta FROM work WHERE id=%s AND kind=%s',(ident,'build')).fetchone()
            last_tr = ((chk_row or {}).get('meta') or {}).get('last_test_run')
            if isinstance(last_tr,dict) and last_tr.get('ok') is False:
                raise ValueError('Cannot mark feature Shipped while the latest recorded test run failed. Verify passing tests first.')
        post_id = analytics.validate_post_id(data.get('post_id',''),allow_empty=True) if action == 'create' else ''
        source_job = int(data['source_job']) if str(data.get('source_job','')).isdecimal() else None
        cmd_id = int(data['command_id']) if str(data.get('command_id','')).isdecimal() else None
        src_id = int(data['source_id']) if str(data.get('source_id','')).isdecimal() else None
        has_os = database.has_os_schema(db)
        meta_obj = {}
        if data.get('meta_json'):
            try: meta_obj = json.loads(data['meta_json'])
            except Exception: meta_obj = {}
        for mkey in ('learning_objective','audience','duration_sec','language','rollback_plan','edge_cases_note'):
            if data.get(mkey):
                meta_obj[mkey] = data[mkey]
        now_dt = study_timer.now_ist()
        now_iso = now_dt.isoformat(timespec='seconds')
        due_48h = (now_dt + timedelta(hours=48)).isoformat(timespec='seconds') if (action=='create' and data['stage']=='Published') else None
        values = (required('title'),required('brief'),data['stage'],data.get('evidence',''),
                  data.get('next_step',''),data.get('views',''),data.get('saves',''),post_id,day)
        prev_stage = ''
        if ident:
            prev_row = db.execute('SELECT stage,meta,published_at,metrics_due_at FROM work WHERE id=%s AND kind=%s',(ident,action)).fetchone()
            if prev_row:
                prev_stage = prev_row['stage']
                if has_os and isinstance(prev_row.get('meta'),dict):
                    meta_obj = {**prev_row['meta'], **meta_obj}
            if has_os:
                pub_ts = (prev_row.get('published_at') if prev_row else None) or (now_iso if (action=='create' and data['stage']=='Published') else None)
                due_ts = (prev_row.get('metrics_due_at') if prev_row else None) or due_48h
                db.execute(
                    'UPDATE work SET title=%s,brief=%s,stage=%s,evidence=%s,next_step=%s,views=%s,saves=%s,post_id=%s,updated=%s,published_at=%s,metrics_due_at=%s,meta=%s WHERE id=%s AND kind=%s',
                    values+(pub_ts,due_ts,Jsonb(meta_obj),ident,action),
                )
            else:
                db.execute('UPDATE work SET title=%s,brief=%s,stage=%s,evidence=%s,next_step=%s,views=%s,saves=%s,post_id=%s,updated=%s WHERE id=%s AND kind=%s',
                           values+(ident,action))
        else:
            if has_os:
                pub_ts = now_iso if (action=='create' and data['stage']=='Published') else None
                ident = db.execute(
                    'INSERT INTO work(title,brief,stage,evidence,next_step,views,saves,post_id,updated,created,kind,source_job,command_id,source_id,published_at,metrics_due_at,meta) '
                    'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id',
                    values+(day,action,source_job,cmd_id,src_id,pub_ts,due_48h,Jsonb(meta_obj)),
                ).fetchone()['id']
            else:
                ident = db.execute('INSERT INTO work(title,brief,stage,evidence,next_step,views,saves,post_id,updated,created,kind,source_job) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id',
                                   values+(day,action,source_job)).fetchone()['id']
        # Schedule a 48-hour analytics reminder slot when a reel transitions to Published (only if published_48h_metrics rule is enabled)!
        if action=='create' and due_48h and rules_engine.should_schedule_48h_metrics(db,ident,data['stage'],prev_stage):
            db.execute(
                "INSERT INTO schedule_slots(work_id,slot_kind,title,starts_at,duration_minutes,status,notes,created_at) "
                "VALUES(%s,'metrics_48h',%s,%s,15,'Planned','Collect 48-hour views, saves, shares & follows',%s)",
                (ident,f"48h reel analytics check · {data['title'][:60]}",due_48h,now_iso),
            )
            rules_engine.record_rule_outcome(db,'published_48h_metrics',f"Scheduled 48h metrics check for reel #{ident}")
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
            prio = 0 if data.get('force_backlog') == '1' else (1 if active_open < 3 else 0)
            if database.has_os_schema(db):
                g_status = data.get('goal_status','Planned')
                if g_status not in ('Planned','Started','Completed','Overdue','Deferred','Blocked'):
                    g_status = 'Planned'
                est_raw = data.get('estimated_minutes','')
                est_val = int(est_raw) if str(est_raw).isdecimal() else None
                db.execute(
                    'INSERT INTO goals(title,updated,priority,goal_status,first_action,estimated_minutes,finish_condition) '
                    'VALUES(%s,%s,%s,%s,%s,%s,%s)',
                    (title,day,prio,g_status,data.get('first_action',''),est_val,data.get('finish_condition','')),
                )
            else:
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
        if database.has_os_schema(db):
            db.execute(
                "UPDATE goals SET done=1-done,goal_status=CASE WHEN done=0 THEN 'Completed' ELSE 'Planned' END,updated=%s WHERE id=%s",
                (day,ident),
            )
        else:
            db.execute('UPDATE goals SET done=1-done,updated=%s WHERE id=%s',(day,ident))
    elif action == 'goal_meta':
        if not database.has_os_schema(db):
            raise ValueError('Apply migration 008 to edit goal lifecycle details.')
        g_status = data.get('goal_status','Planned')
        if g_status not in GOAL_STATUSES:
            raise ValueError('Invalid goal status.')
        done_val = 1 if g_status == 'Completed' else 0
        est_raw = data.get('estimated_minutes','')
        est_val = int(est_raw) if str(est_raw).isdecimal() else None
        db.execute(
            'UPDATE goals SET goal_status=%s,done=%s,first_action=%s,estimated_minutes=%s,finish_condition=%s,updated=%s WHERE id=%s',
            (g_status,done_val,data.get('first_action',''),est_val,data.get('finish_condition',''),day,ident),
        )
    elif action == 'goal_reorder':
        if database.has_os_schema(db):
            delta = -1 if data.get('dir') == 'up' else 1
            db.execute('UPDATE goals SET agenda_order=agenda_order+%s WHERE id=%s',(delta,ident))
    elif action == 'protect_focus':
        if database.has_os_schema(db):
            now_dt = study_timer.now_ist()
            start_dt = (now_dt + timedelta(minutes=10)).replace(second=0,microsecond=0)
            db.execute(
                "INSERT INTO schedule_slots(slot_kind,title,starts_at,duration_minutes,status,notes,created_at) "
                "VALUES('focus',%s,%s,45,'Planned','Protected focus block (distractions paused)',%s)",
                (data.get('focus_title') or 'Protected IITM focus block',start_dt.isoformat(timespec='seconds'),now_dt.isoformat(timespec='seconds')),
            )
    elif action == 'reflection':
        if database.has_os_schema(db):
            start_d = (today - timedelta(days=6)).isoformat()
            ident = db.execute(
                "INSERT INTO reviews(day,period_start,period_end,origin,summary,reflection) VALUES(%s,%s,%s,'manual',%s,%s) RETURNING id",
                (day,start_d,day,summary(db),required('reflection')),
            ).fetchone()['id']
        else:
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
    elif action == 'save_trusted_test_cmd':
        if _in_cloud():
            raise ValueError('Fixed local test commands can only be configured on your Mac.')
        cfg = engine.settings()
        raw_cmd = data.get('trusted_test_cmd','').strip()
        if raw_cmd:
            git_inspect.validate_fixed_test_command(raw_cmd)
        cfg['trusted_test_cmd'] = raw_cmd
        engine.save_settings(cfg)
        return '/build#git-summary'
    elif action == 'run_trusted_tests':
        if _in_cloud():
            raise ValueError('Local repository tests run only on your Mac.')
        if not database.has_os_schema(db):
            raise ValueError('Apply migration 008 to record structured test runs.')
        cfg = engine.settings()
        if not cfg.get('repo') or not cfg.get('trusted_test_cmd'):
            raise ValueError('Select a local repository and configure a fixed test command first.')
        wrow = db.execute("SELECT * FROM work WHERE id=%s AND kind='build' FOR UPDATE",(ident,)).fetchone()
        if not wrow:
            raise ValueError('Select a saved Build feature to attach test evidence.')
        tr = git_inspect.run_fixed_repo_tests(cfg['repo'],cfg['trusted_test_cmd'])
        tr['ran_at'] = study_timer.now_ist().isoformat(timespec='seconds')
        meta_obj = dict(wrow.get('meta') or {})
        meta_obj['last_test_run'] = tr
        verdict = 'PASSED' if tr['ok'] else f"FAILED (exit {tr['exit_code']})"
        ev_line = f"[{study_timer.format_ist(tr['ran_at'])}] Commit {tr['commit']} · {tr['command']} → {verdict} ({tr['duration_ms']} ms)"
        new_ev = ((wrow.get('evidence') or '').strip() + '\n' + ev_line).strip()
        # A failed test NEVER advances stage to Tested or Shipped!
        next_stage = wrow['stage']
        if not tr['ok'] and next_stage in ('Tested','Shipped'):
            next_stage = 'In progress'
        db.execute("UPDATE work SET stage=%s,evidence=%s,meta=%s,updated=%s WHERE id=%s AND kind='build'",
                   (next_stage,new_ev,Jsonb(meta_obj),day,ident))
        return f'/build?id={ident}#git-summary'
    elif action == 'diagnose_test_failure':
        if not database.has_os_schema(db):
            raise ValueError('Apply migration 008 to queue diagnostic drafts.')
        wrow = db.execute("SELECT * FROM work WHERE id=%s AND kind='build' FOR UPDATE",(ident,)).fetchone()
        if not wrow:
            raise ValueError('Build feature not found.')
        meta_obj = dict(wrow.get('meta') or {})
        tr = meta_obj.get('last_test_run')
        if not isinstance(tr,dict) or tr.get('ok'):
            raise ValueError('Run the fixed test command and capture a failure before requesting a diagnostic draft.')
        sig_key = f"{tr.get('commit','')}:{tr.get('exit_code','')}"
        if meta_obj.get('last_diag_key') == sig_key:
            open_diag = db.execute(
                "SELECT id FROM jobs WHERE label=%s AND state IN ('Queued','Running','Draft') LIMIT 1",
                (f'Diag feature #{ident} ({sig_key})',),
            ).fetchone()
            if open_diag:
                raise ValueError(f"Diagnostic draft (#{open_diag['id']}) already exists for this failure — review it before queueing another (loop guard).")
        diag_src = (
            f"Feature: {wrow['title']}\nBrief:\n{wrow['brief']}\n\n"
            f"Observed test failure (commit {tr.get('commit')}, command `{tr.get('command')}`, exit {tr.get('exit_code')}):\n"
            f"{tr.get('summary','')}"
        )[:23900]
        jid = engine.queue(db,'build',diag_src,label=f'Diag feature #{ident} ({sig_key})')
        meta_obj['last_diag_key'] = sig_key
        meta_obj['last_diag_job'] = jid
        db.execute('UPDATE work SET meta=%s WHERE id=%s',(Jsonb(meta_obj),ident))
        if rules_engine.is_rule_enabled(db,'feature_or_failure'):
            rules_engine.record_rule_outcome(db,'feature_or_failure',f'Queued diagnostic draft #{jid} for feature #{ident}')
        return '/jobs'
    elif action == 'rerender_reel':
        if _in_cloud():
            raise ValueError('FFmpeg video rendering runs locally on your Mac worker.')
        jrow = db.execute("SELECT * FROM jobs WHERE id=%s AND kind='create' AND result<>''",(ident,)).fetchone()
        if not jrow:
            raise ValueError('No saved Create draft found to re-render.')
        engine.export(jrow,render=True)
        return '/create'
    elif action == 'analytics_preview':
        if data.get('cancel') == '1':
            _clear_preview(db)
            return '/create#analytics'
        file_arg = '' if _in_cloud() else data.get('file_path','')
        raw = analytics.load_export_text(data.get('json_text',''),file_arg)
        reels = rows(db,"SELECT * FROM work WHERE kind='create'")
        snaps = rows(db,'SELECT id,post_id,observed_at,views,saves,extra FROM reel_metrics')
        allow_conf = (data.get('allow_conflict_review') == '1')
        plan = analytics.plan_import(raw,reels,snaps,allow_conflicts=allow_conf)
        _set_preview(db,{'raw':raw,'digest':plan['digest'],'allow_conflicts':allow_conf})
        return '/create?analytics_preview=1#analytics'
    elif action == 'analytics_import':
        saved = _get_preview(db)
        if not saved:
            raise ValueError('Preview changes before importing.')
        if not data.get('digest') or data.get('digest') != saved.get('digest'):
            raise ValueError('Preview mismatch. Preview changes again before importing.')
        reels = rows(db,"SELECT * FROM work WHERE kind='create' FOR UPDATE")
        snaps = rows(db,'SELECT id,post_id,observed_at,views,saves,extra FROM reel_metrics')
        allow_conf = bool(saved.get('allow_conflicts'))
        plan = analytics.plan_import(saved['raw'],reels,snaps,allow_conflicts=allow_conf)
        if plan['digest'] != saved['digest']:
            raise ValueError('Records changed since preview. Preview again.')
        touched_work_ids = set()
        for item in plan['items']:
            if item['is_noop']:
                continue
            if item.get('is_conflict'):
                decision = data.get(f"conflict_decision_{item['index']}",'')
                if decision not in ('keep','replace'):
                    raise ValueError(f"Choose Keep recorded or Replace for conflicting snapshot on {item['post_id']}.")
                if decision == 'keep':
                    continue
                cid_existing = (item.get('conflict') or {}).get('existing_id')
                if cid_existing:
                    db.execute(
                        'UPDATE reel_metrics SET views=%s,saves=%s,extra=%s WHERE id=%s',
                        (item['views'],item['saves'],Jsonb(item['extra']),cid_existing),
                    )
                    touched_work_ids.add(item['work_id'])
                continue
            db.execute(
                'INSERT INTO reel_metrics(work_id,post_id,observed_at,views,saves,extra,created) VALUES(%s,%s,%s,%s,%s,%s,%s)',
                (item['work_id'],item['post_id'],item['observed_at'],item['views'],item['saves'],Jsonb(item['extra']),day),
            )
            if item['updates_reel']:
                touched_work_ids.add(item['work_id'])
        # Recompute latest verified non-future totals for touched reels
        if touched_work_ids:
            fresh_snaps = rows(db,'SELECT id,work_id,post_id,observed_at,views,saves,extra FROM reel_metrics')
            resolved = analytics.effective_work_items(rows(db,"SELECT * FROM work WHERE kind='create'"),fresh_snaps)
            for rw in resolved:
                if rw['id'] in touched_work_ids and rw['views'] != '':
                    db.execute(
                        "UPDATE work SET views=%s,saves=%s,updated=%s WHERE id=%s AND kind='create'",
                        (str(rw['views']),str(rw['saves']),day,rw['id']),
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
        slots = rows(db,"SELECT * FROM schedule_slots WHERE status IN ('Planned','Started') ORDER BY id") if database.has_os_schema(db) else []
        calendar_ics.write_goals_ics(goals,engine.BASE/'outbox'/'goals.ics',slots=slots)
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
            size_note = ' (compact paper tailored to your current bank; scales up to 10 cards)' if len(candidates) < 10 else ''
            left += f'<p>Ready: <b>{len(candidates)}</b> question(s) prioritised by repeat mistakes, 7-day errors and due dates{h(size_note)}.</p>'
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

def study(db, ident, example, args=None, form_data=None):
    args = args or {}
    form_data = form_data or {}
    has_os = database.has_os_schema(db)
    today_d = study_timer.today_ist()
    cards = rows(
        db,
        'SELECT * FROM cards ORDER BY due ASC, miss_count DESC, id ASC' if has_os else 'SELECT * FROM cards ORDER BY due,id',
    )
    due = [c for c in cards if c['due'] <= today_d.isoformat()]
    card = next((c for c in cards if c['id']==ident),{})
    if form_data.get('action') == 'card':
        card = {**card, **form_data}
    elif example:
        card = dict(topic='DBMS · Keys',course='DBMS',week_label='Week 2',lecture_title='Keys & Superkeys',
                    notes='A candidate key is a minimal superkey. I often forget what minimal means.',
                    question='If student_id alone uniquely identifies a row, is (student_id, name) a candidate key? Why?',
                    hint='Check whether removing name still preserves uniqueness.',
                    answer='No. It is a superkey, but removing name still leaves a unique identifier. A candidate key must be minimal.')

    course_datalist = '<datalist id="iitm-courses">' + ''.join(f'<option value="{c}">' for c in IITM_COURSES) + '</datalist>'
    left = '<section><div class="split"><h2>' + ('Edit card' if ident else 'New recall card') + '</h2><a href="/study?example=1">Try example</a></div>'
    left += course_datalist + form('card',ident)
    if has_os:
        left += (
            f'<div class="row">'
            f'<label>Course (DBMS, PDSA, BDM, MAD or custom)<input name="course" list="iitm-courses" value="{h(card.get("course",""))}" placeholder="DBMS"></label>'
            f'<label>Week<input name="week_label" value="{h(card.get("week_label",""))}" placeholder="Week 3"></label>'
            f'</div>'
        )
    left += field('topic','Topic',card.get('topic',''),needed=True)
    left += field('notes','Your explanation and source notes',card.get('notes',''),3)
    left += field('question','Recall question',card.get('question',''),2,True)
    if has_os:
        left += field('hint','Optional staged hint (shown before full answer)',card.get('hint',''))
    left += field('answer','Answer checked against your material',card.get('answer',''),3,True)
    left += '<button>Save card</button></form>'
    if ident:
        left += '<a href="/study">Cancel edit</a>'
    left += '</section>'

    # Authenticated lecture & file intake panel (text, Markdown, transcript, text PDF)
    in_course = form_data.get('course','') if form_data.get('action')=='study_intake' else ''
    in_week = form_data.get('week_label','') if form_data.get('action')=='study_intake' else ''
    in_lec = form_data.get('lecture_title','') if form_data.get('action')=='study_intake' else ''
    in_notes = form_data.get('notes_text','') if form_data.get('action')=='study_intake' else ''
    intake = (
        '<section id="lecture-intake"><h2>Lecture &amp; PDF tutor intake</h2>'
        '<small>Submit lecture notes, Markdown, transcripts or text PDFs. Preserves [Page N] references, checks exact quotes, and splits >24k lectures safely.</small>'
        + form('study_intake').replace('<form method="post" action="/save">','<form method="post" action="/save" enctype="multipart/form-data">')
        + f'<div class="row"><label>Course<input name="course" list="iitm-courses" value="{h(in_course)}" placeholder="DBMS / PDSA / BDM / MAD"></label>'
        + f'<label>Week<input name="week_label" value="{h(in_week)}" placeholder="Week 3"></label></div>'
        + field('lecture_title','Lecture title',in_lec,needed=True,hint='SQL Joins & NULL filtering')
        + field('notes_text','Paste notes or transcript',in_notes,lines=4)
        + '<label>Or upload private file (.txt, .md, text .pdf up to 5 MB)<input type="file" name="source_file" accept=".txt,.md,.pdf"></label>'
        + '<label class="choice"><input type="checkbox" name="auto_split" value="1" checked><span>Safe-split long lectures (&gt;24,000 chars) by page/heading without losing sections</span></label>'
        + '<button>Store lecture &amp; queue tutor draft</button></form></section>'
    )
    left += intake

    right = f'<section class="tinted"><h2>Due for recall · {len(due)} <span class="tag">Self-marked learning mode</span></h2>'
    if due:
        c = due[0]
        c_meta = ' · '.join(x for x in (c.get('course',''), c.get('week_label',''), c['topic']) if x)
        repeat_badge = f' <span class="tag warn">Repeat error ({c.get("miss_count",0)} misses)</span>' if int(c.get('miss_count') or 0) >= 2 else ''
        hint1 = (c.get('hint') or '').strip() or f"Focus on the core definition in {c['topic']} before checking your notes."
        src_clue = ''
        for ln in (c.get('notes') or '').splitlines():
            if 'Evidence' in ln or 'Page ' in ln:
                src_clue = ln
                break
        hint2 = src_clue or ((c.get('notes') or '').splitlines()[0][:160] if c.get('notes') else 'Compare edge cases and constraints.')
        right += (
            f'<small>{h(c_meta)}</small>{repeat_badge}<h3>{h(c["question"])}</h3>'
            f'{form("grade",c["id"])}'
            f'{field("own_attempt","1. Write your own explanation or attempt first (unaided)",lines=2,hint="Explain in your own words before opening hints...")}'
            f'<details><summary>2. Hint stage 1 · Concept cue</summary><p><small>{h(hint1)}</small></p></details>'
            f'<details><summary>3. Hint stage 2 · Source reference</summary><p><small>{h(hint2)}</small></p></details>'
            f'<details><summary>Reveal answer and score</summary><div class="answer">{h(c["answer"])}</div>'
            f'{field("mistake","What misconception or step did you miss?",lines=2)}'
            f'<div class="row"><button name="grade" value="no" class="alt">Missed it (due tomorrow)</button>'
            f'<button name="grade" value="yes">Got it</button></div></details></form>'
        )
    elif cards:
        right += f"All caught up. Next review on {cards[0]['due']}."
    else:
        right += 'Start with the sample DBMS card. Save it, try the question, then mark your recall.'
    right += '</section>'

    # Subject-level 7-day breakdown with small-sample caution & <=1 teachable reel idea
    att_rows = rows(
        db,
        'SELECT a.*,c.topic,c.question,c.course FROM attempts a JOIN cards c ON a.card=c.id ORDER BY a.id DESC'
        if has_os else 'SELECT a.*,c.topic,c.question FROM attempts a JOIN cards c ON a.card=c.id ORDER BY a.id DESC',
    )
    q_rows = rows(db,'SELECT id,topic,course FROM quizzes') if has_os else rows(db,'SELECT id,topic FROM quizzes')
    qa_rows = rows(db,'SELECT * FROM quiz_attempts ORDER BY id DESC')
    sess_rows = rows(db,"SELECT * FROM study_sessions WHERE state='Completed'")
    subj_list, reel_idea = subject_weekly_view(today_d, cards, att_rows, qa_rows, sess_rows, q_rows)

    right += '<section id="subject-progress"><h2>Subject-level weekly progress</h2>'
    if not subj_list:
        right += '<p><small>Add your first DBMS, PDSA, BDM or MAD card to track subject accuracy, time, and misconceptions.</small></p>'
    for sb in subj_list:
        caution = ' · <i>Early sample (&lt;5 attempts — keep practising before assuming mastery)</i>' if sb['small_sample'] and sb['total_attempts'] > 0 else ''
        mistakes_txt = f"<br><small>Watch pattern: {h(sb['repeat_mistakes'][0])}</small>" if sb['repeat_mistakes'] else ''
        right += (
            f'<article><div class="split"><b>{h(sb["subject"])}</b>'
            f'<span class="tag">{sb["due_count"]} due · {h(sb["observed_label"])} timer</span></div>'
            f'<small>7-day accuracy: <b>{h(sb["accuracy_label"])}</b> (Self-marked {sb["recall_correct"]}/{sb["recall_attempts"]} · '
            f'Auto MCQ {sb["mcq_correct"]}/{sb["mcq_attempts"]}){caution}</small>'
            f'{mistakes_txt}<br><small>Next exercise: {h(sb["next_exercise"][:110])}</small></article>'
        )
    if reel_idea and has_os and rules_engine.is_rule_enabled(db,'concept_to_reel'):
        right += (
            f'<div class="notice"><b>1 teachable reel idea from your study log</b>'
            f'<p><small>{h(reel_idea["subject"])}: {h(reel_idea["focus"])}</small></p>'
            f'{form("omnibox")}<input type="hidden" name="command_text" value="{h(reel_idea["command"])}">'
            f'<button class="alt">Draft 30s Hinglish reel from this insight</button></form></div>'
        )
    right += '</section>'

    right += '<section><h2>Card library</h2><small>Misses return tomorrow and boost practice-paper priority. Correct answers return in 3, 7, 14 and then 30 days.</small>'
    known_jobs = {r['id'] for r in rows(db,'SELECT id FROM jobs')}
    for c in cards:
        sjob = c.get('source_job') if has_os else None
        draft_lnk = f' · <a href="/jobs?open={sjob}#job-{sjob}">Open draft (#{sjob})</a>' if (sjob and sjob in known_jobs) else ''
        miss_note = f' · {c.get("miss_count",0)} miss(es)' if has_os and c.get('miss_count') else ''
        right += f"""<article><div class="split"><b>{h(c['topic'])}</b><span><a href="/study?id={c['id']}">Edit</a>{draft_lnk}</span></div>
        <p>{h(c['question'])}</p><small>Due {c['due']} · {c['streak']} correct in a row{h(miss_note)}</small>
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

    cfg_local = engine.settings()
    tcmd = cfg_local.get('trusted_test_cmd','')
    left += '<hr style="border:none;border-top:1px solid var(--line);margin:16px 0"><h3>Fixed local test command (optional)</h3>'
    left += '<small>Disabled until you set a reviewed test command (never derived from model output; shell operators blocked).</small>'
    left += form('save_trusted_test_cmd') + field('trusted_test_cmd','Fixed test command for this trusted repo',tcmd,hint='python3 -m unittest')
    left += '<button class="alt">Save fixed test command</button></form>'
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

    left = '<section id="analytics"><div class="split"><h2>Local JSON / CSV reel analytics</h2><a href="/create?analytics_example=1#analytics">Try sample JSON</a></div>'
    left += '<small>Supports JSON and CSV exports. Matches by Stable post ID, reports "Already imported" for identical duplicates, shows side-by-side comparisons on conflicts, and quarantines future dates (&gt;10m skew).</small>'
    left += form('analytics_preview') + '<input type="hidden" name="allow_conflict_review" value="1">'
    if not _in_cloud():
        left += field('file_path','Optional local .json or .csv file path',sample_file,hint='/path/to/reels-export.json')
    left += field('json_text','Paste JSON or CSV export' if _in_cloud() else 'Or paste local JSON / CSV export',sample_json,lines=8)
    left += '<button>Preview changes</button></form></section>'

    right = '<section><h2>Analytics preview & snapshots</h2>'
    if args.get('analytics_preview') == '1' and saved_preview:
        try:
            reels = rows(db,"SELECT * FROM work WHERE kind='create'")
            snaps = rows(db,'SELECT id,post_id,observed_at,views,saves,extra FROM reel_metrics')
            plan = analytics.plan_import(saved_preview['raw'],reels,snaps,allow_conflicts=bool(saved_preview.get('allow_conflicts')))
            new_count = sum(1 for i in plan['items'] if not i['is_noop'] and not i.get('is_conflict'))
            noop_count = sum(1 for i in plan['items'] if i['is_noop'])
            conf_count = sum(1 for i in plan['items'] if i.get('is_conflict'))
            right += f'<b>Pending import preview (nothing saved yet) · {new_count} new, {noop_count} already imported, {conf_count} conflict(s)</b>'
            import_form = form('analytics_import') + f'<input type="hidden" name="digest" value="{h(plan["digest"])}">'
            cards_html = ''
            for item in plan['items']:
                rate_label = (
                    f"{item['rate_per_1000']:.1f} saves per 1,000 views"
                    if item['rate_per_1000'] is not None
                    else '0 views (rate pending)'
                )
                extra_rates = []
                if item.get('shares_per_1000') is not None:
                    extra_rates.append(f"{item['shares_per_1000']:.1f} shares/1k")
                if item.get('follows_per_1000') is not None:
                    extra_rates.append(f"{item['follows_per_1000']:.1f} follows/1k")
                extra_rate_str = (' · ' + ' · '.join(extra_rates)) if extra_rates else ''
                extra_txt = json.dumps(item['extra'],ensure_ascii=False,sort_keys=True) if item['extra'] else 'none'
                obs_ist = study_timer.format_ist(item['observed_at'])
                if item['is_noop']:
                    change_line = (
                        f"<b>Already imported (Already recorded (no-op)):</b> {item['views']} views · {item['saves']} saves "
                        f"matches existing snapshot at {h(obs_ist)} (0 writes will occur). Current reel metrics stay "
                        f"<b>{h(item['current_views'])} views · {h(item['current_saves'])} saves</b>."
                    )
                elif item.get('is_conflict'):
                    conf = item['conflict']
                    idx = item['index']
                    change_line = (
                        f"<span class=\"tag warn\">Conflicting values at same instant</span>"
                        f"<table><tr><th>Field</th><th>Recorded</th><th>Incoming</th></tr>"
                        f"<tr><td>Views</td><td>{conf['existing_views']}</td><td><b>{item['views']}</b></td></tr>"
                        f"<tr><td>Saves</td><td>{conf['existing_saves']}</td><td><b>{item['saves']}</b></td></tr></table>"
                        f"<label class=\"choice\"><input type=\"radio\" name=\"conflict_decision_{idx}\" value=\"keep\" required>"
                        f"<span>Keep recorded values ({conf['existing_views']} views, {conf['existing_saves']} saves)</span></label>"
                        f"<label class=\"choice\"><input type=\"radio\" name=\"conflict_decision_{idx}\" value=\"replace\" required>"
                        f"<span>Replace with incoming values ({item['views']} views, {item['saves']} saves)</span></label>"
                    )
                elif not item['updates_reel']:
                    change_line = (
                        f"Historical snapshot to record: <b>{item['views']} views · {item['saves']} saves</b> ({h(rate_label)}{h(extra_rate_str)})<br>"
                        f"<b>Current reel metrics unchanged:</b> kept at latest observation "
                        f"(<b>{h(item['current_views'])} views · {h(item['current_saves'])} saves</b> from {h(item['newest_observed_at'])})."
                    )
                else:
                    change_line = (
                        f"Views: {h(item['old_views'])} → <b>{item['views']}</b> · "
                        f"Saves: {h(item['old_saves'])} → <b>{item['saves']}</b> · <b>{h(rate_label)}{h(extra_rate_str)}</b>"
                    )
                cards_html += (
                    f"<article><b>{h(item['title'])}</b> · <span class=\"tag\">{h(item['post_id'])}</span>"
                    f"<p><small>Observed: {h(obs_ist)}</small><br>"
                    f"{change_line}<br>"
                    f"<small>Preserved extra metrics: {h(extra_txt)}</small></p></article>"
                )
            btn_label = 'Acknowledge no-op' if (new_count == 0 and conf_count == 0) else 'Confirm and import'
            right += import_form + cards_html + f'<div class="row"><button>{btn_label}</button></form>'
            right += form('analytics_preview') + '<button name="cancel" value="1" class="alt">Cancel preview</button></form></div>'
        except ValueError as err:
            right += f'<div class="notice error" role="alert"><p>{h(err)}</p></div>'

    all_snaps = rows(db,'SELECT rm.*,w.title FROM reel_metrics rm JOIN work w ON w.id=rm.work_id ORDER BY rm.observed_at DESC,rm.id DESC')
    win_summary = analytics.summarize_windows(all_snaps)
    if win_summary['windows']:
        right += '<article><b>Observation window comparison</b><table><tr><th>Window</th><th>Sample (n)</th><th>Saves / 1k</th><th>Shares / 1k</th></tr>'
        for wr in win_summary['windows']:
            sv_r = f"{wr['saves_per_1000']:.1f}" if wr['saves_per_1000'] is not None else '0 views'
            sh_r = f"{wr['shares_per_1000']:.1f}" if wr['shares_per_1000'] is not None else '—'
            right += f"<tr><td>{h(wr['window'])}</td><td>n={wr['sample_size']}</td><td><b>{h(sv_r)}</b></td><td>{h(sh_r)}</td></tr>"
        right += f"</table><small><b>Next experiment:</b> {h(win_summary['next_experiment'])}</small></article>"

    recent = all_snaps[:10]
    if not recent and args.get('analytics_preview') != '1':
        right += '<p>Assign a Stable post ID to a reel above, then preview a local JSON or CSV export to inspect changes before importing.</p>'
    for snap in recent:
        rates = analytics.snapshot_rates(snap['views'],snap['saves'],snap.get('extra'))
        rate_str = f"{rates['saves_per_1000']:.1f} saves per 1,000 views" if rates['saves_per_1000'] is not None else '0 views (rate pending)'
        extra_bits = []
        if rates['shares_per_1000'] is not None: extra_bits.append(f"{rates['shares_per_1000']:.1f} shares/1k")
        if rates['follows_per_1000'] is not None: extra_bits.append(f"{rates['follows_per_1000']:.1f} follows/1k")
        rate_tail = (' · ' + ' · '.join(extra_bits)) if extra_bits else ''
        extra_str = json.dumps(snap['extra'],ensure_ascii=False,sort_keys=True) if snap['extra'] else ''
        quarantined = analytics.is_future_observation(snap['observed_at'])
        q_badge = ' <span class="tag warn">Quarantined · future timestamp</span>' if quarantined else ''
        right += f"<article><div class=\"split\"><b>{h(snap['title'])}</b><span><span class=\"tag\">{h(snap['post_id'])}</span>{q_badge}</span></div>"
        right += f"<small>Observed {h(study_timer.format_ist(snap['observed_at']))} · {snap['views']} views · {snap['saves']} saves · <b>{h(rate_str)}{h(rate_tail)}</b></small>"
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
    rec_meta = record.get('meta') if isinstance(record.get('meta'),dict) else {}
    left = f'<section><div class="split"><h2>{"Edit" if ident else "New"} {noun}</h2><a href="/{kind}?example=1">Try example</a></div>'
    left += form(kind,ident) + field('title','Title',record.get('title',''),needed=True)
    left += field('brief','User need and acceptance criteria' if build else 'Learning objective, audience and verified sources',record.get('brief',''),4,True)
    if not build:
        cur_dur = str(rec_meta.get('duration_sec') or record.get('duration_sec') or '30')
        cur_lang = str(rec_meta.get('language') or record.get('language') or 'Roman Hinglish')
        dur_opts = ''.join(f'<option value="{d}" {"selected" if cur_dur==str(d) else ""}>{d} seconds</option>' for d in (15,30,45,60))
        lang_opts = ''.join(f'<option value="{lg}" {"selected" if cur_lang==lg else ""}>{lg}</option>' for lg in ('Roman Hinglish','English'))
        left += f'<div class="row"><label>Duration<select name="duration_sec">{dur_opts}</select></label><label>Language<select name="language">{lang_opts}</select></label></div>'
    else:
        left += field('rollback_plan','Rollback plan (how to revert safely)',rec_meta.get('rollback_plan',record.get('rollback_plan','')),hint='Revert filter commit; stored attempts remain read-only')
    left += '<label>Stage<select name="stage">' + ''.join(f'<option {"selected" if s==record.get("stage") else ""}>{s}</option>' for s in STAGES[kind]) + '</select></label>'
    left += field('evidence','Observed code changes & verified test output' if build else 'Verified script, fact checks and publish timestamp',record.get('evidence',''),3)
    if not build:
        left += field('post_id','Stable post ID (optional, for JSON/CSV analytics import)',record.get('post_id',''),hint='reel-overfitting-01')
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
        w_meta = w.get('meta') if isinstance(w.get('meta'),dict) else {}
        if build and database.has_os_schema(db):
            if w_meta.get('self_test_prompt'):
                right += f'<details><summary>Learning mode · Test to write yourself</summary><p><small>{h(w_meta["self_test_prompt"])}</small></p></details>'
            if w_meta.get('rollback_plan'):
                right += f'<small><b>Rollback plan:</b> {h(w_meta["rollback_plan"])}</small><br>'
            last_tr = w_meta.get('last_test_run')
            if isinstance(last_tr,dict):
                tr_cls = 'tag' if last_tr.get('ok') else 'tag warn'
                tr_lbl = 'Tests passed' if last_tr.get('ok') else f"Tests failed (exit {last_tr.get('exit_code')})"
                right += f'<p><span class="{tr_cls}">{h(tr_lbl)}</span> <small>commit {h(last_tr.get("commit",""))} · {last_tr.get("duration_ms",0)} ms</small></p>'
                if not last_tr.get('ok'):
                    right += form('diagnose_test_failure',w['id']) + '<button class="alt">Prepare focused diagnostic draft</button></form>'
            if not _in_cloud() and engine.settings().get('repo') and engine.settings().get('trusted_test_cmd'):
                right += form('run_trusted_tests',w['id']) + '<button class="alt">Run fixed local tests</button></form>'
        if not build and w['stage'] in ('Script','Edited'):
            right += (
                '<details><summary>Local publishing checklist (manual control)</summary>'
                '<small>1. Verify every factual claim against source notes · 2. Check 30s audio/caption sync · '
                '3. Review muted on phone · 4. Publish manually, then mark Published to schedule 48h analytics reminder.</small></details>'
            )
        if linked_jid:
            links_row = f'<a class="btn alt" href="/jobs?open={linked_jid}#job-{linked_jid}">Open draft (#{linked_jid})</a>'
            if not build:
                links_row += f' <a class="btn alt" href="/media/job-{linked_jid}/subtitles.srt">SRT subtitles</a>'
                if not _in_cloud():
                    mp4_p = engine.BASE / 'outbox' / f'job-{linked_jid}' / 'storyboard.mp4'
                    if mp4_p.exists() and mp4_p.stat().st_size <= 2_000_000:
                        links_row += f' <a class="btn alt" href="/media/job-{linked_jid}/storyboard.mp4">Preview MP4</a>'
                    links_row += form('rerender_reel',linked_jid) + '<button class="alt">Re-render local MP4 (0 AI calls)</button></form>'
                else:
                    links_row += ' <small class="tag">MP4 preview is Mac-only</small>'
            right += f'<div class="row" style="margin:8px 0">{links_row}</div>'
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
    has_os = database.has_os_schema(db)
    today_str = study_timer.today_ist().isoformat()
    reports = rows(db,'SELECT * FROM reviews ORDER BY id DESC')
    old = next((r for r in reports if r['id']==ident),{})
    report = old.get('summary') or summary(db)
    if old:
        p_range = (
            f"{old['period_start']} to {old['period_end']}"
            if has_os and old.get('period_start') and old.get('period_end')
            else old['day']
        )
        origin_lbl = old.get('origin','manual') if has_os else 'snapshot'
        left = (
            f'<section class="tinted"><h2>Saved review · Historical snapshot ({h(p_range)})</h2>'
            f'<small>Recorded on {h(old["day"])} (origin: {h(origin_lbl)}) — immutable historical snapshot; counts reflect that period.</small>'
            f'<pre>{h(report)}</pre>'
            f'<p>{h(old["reflection"])}</p><a href="/review">Return to live summary</a>'
        )
    else:
        left = f'<section class="tinted"><h2>Last seven days (live · IST · factual local totals)</h2><pre>{h(report)}</pre>'
    left += prompt_box(coach_prompt(report,old.get('reflection',''))) + '</section>'

    # Local daily agenda (0 AI calls, prioritising IITM coursework & independent coding)
    due_cards = rows(db,'SELECT id,topic,question FROM cards WHERE due<=%s ORDER BY due,id LIMIT 5',(today_str,))
    unfinished_work = rows(db,"SELECT id,kind,title,stage,next_step FROM work WHERE stage NOT IN ('Shipped','Published') ORDER BY kind='build' DESC,updated DESC LIMIT 4")
    slots = rows(db,"SELECT * FROM schedule_slots WHERE status IN ('Planned','Started','Overdue') ORDER BY starts_at ASC LIMIT 5") if has_os else []
    agenda_box = '<section id="daily-agenda"><div class="split"><h2>Local daily agenda (IST)</h2>'
    if has_os:
        agenda_box += form('protect_focus') + '<button class="alt">Protect 45m focus block</button></form>'
    agenda_box += '</div><small>Built locally from due recall, IITM priorities, reserved slots and unfinished coding/content work (0 AI calls).</small>'
    if due_cards:
        agenda_box += f'<article><b>1. IITM / Spaced Recall ({len(due_cards)} due)</b><br><small>First up: {h(due_cards[0]["topic"])} — {h(due_cards[0]["question"][:90])}</small></article>'
    if slots:
        for sl in slots:
            agenda_box += f'<article><div class="split"><span><b>{h(sl["title"])}</b> ({sl["duration_minutes"]}m)</span><span class="tag">{h(sl["status"])}</span></div><small>{h(study_timer.format_ist(sl["starts_at"]))}</small></article>'
    if unfinished_work:
        for uw in unfinished_work[:2]:
            agenda_box += f'<article><small><b>{h(uw["kind"].title())} ({h(uw["stage"])}):</b> {h(uw["title"])} — Next: {h(uw["next_step"] or "define next test")}</small></article>'
    agenda_box += '</section>'
    left += agenda_box

    if not old:
        left += '<section><h2>Sunday check-in</h2>'+form('reflection')
        left += field('reflection','What slowed you down? How much time do you have next week?',lines=4,needed=True)
        left += '<button>Save review</button></form></section>'

    order_sql = 'SELECT * FROM goals ORDER BY done,priority DESC,agenda_order ASC,id ASC' if has_os else 'SELECT * FROM goals ORDER BY done,priority DESC,id ASC'
    all_goals = rows(db,order_sql)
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
    )
    if has_os:
        right += (
            '<div class="row">'
            + field('first_action','First action',hint='Open DBMS Week 3 join worksheet')
            + field('estimated_minutes','Estimate (min)',hint='45')
            + '</div>'
            + field('finish_condition','Measurable finish condition',hint='5 queries checked on sample tables with 0 hints')
        )
    right += '<button>Add commitment</button></form>'
    if open_count or slots:
        right += '<div class="row" style="margin-top:12px">'
        if not _in_cloud():
            right += form('export_ics') + '<button class="alt">Save outbox/goals.ics</button></form>'
        right += '<a class="btn alt" href="/goals.ics">Download goals.ics</a></div>'
        if args.get('ics') == '1':
            right += f'<p><small>Saved {open_count} open commitment(s) and active IST slots to outbox/goals.ics with stable UIDs (safe to re-import without duplicates).</small></p>'
    if not active_goals:
        right += '<p><small>No active priority selected yet. Add an outcome above or promote one from Backlog.</small></p>'
    for g in active_goals:
        others = [o for o in open_goals if o['id'] != g['id']]
        mk, matched = classify_goal_match(g['title'], others)
        overlap_tag = f' <span class="tag warn">Overlaps "{h(matched["title"])}"</span>' if mk in ('exact','overlap') and matched else ''
        g_st = g.get('goal_status','Planned') if has_os else 'Open'
        meta_bits = []
        if has_os and g.get('first_action'): meta_bits.append('First: ' + g['first_action'])
        if has_os and g.get('estimated_minutes') is not None: meta_bits.append(f"Est: {g['estimated_minutes']}m")
        if has_os and g.get('finish_condition'): meta_bits.append('Done when: ' + g['finish_condition'])
        meta_line = f'<br><small>{h(" · ".join(meta_bits))}</small>' if meta_bits else ''
        reorder_btns = (
            f'{form("goal_reorder",g["id"])}<input type="hidden" name="dir" value="up"><button class="alt" aria-label="Move up">↑</button></form>'
            f'{form("goal_reorder",g["id"])}<input type="hidden" name="dir" value="down"><button class="alt" aria-label="Move down">↓</button></form>'
            if has_os else ''
        )
        status_form = ''
        if has_os:
            st_opts = ''.join(f'<option value="{s}" {"selected" if s==g_st else ""}>{s}</option>' for s in GOAL_STATUSES)
            status_form = (
                f'<details><summary>Status ({h(g_st)}) &amp; finish criteria</summary>'
                f'{form("goal_meta",g["id"])}'
                f'<label>Status<select name="goal_status">{st_opts}</select></label>'
                f'{field("first_action","First action",g.get("first_action",""))}'
                f'{field("estimated_minutes","Estimated minutes",str(g["estimated_minutes"]) if g.get("estimated_minutes") is not None else "")}'
                f'{field("finish_condition","Finish condition",g.get("finish_condition",""))}'
                f'<button class="alt">Update status</button></form></details>'
            )
        right += (
            f'<article><div class="split"><span><b>{h(g["title"])}</b> <span class="tag">{h(g_st)}</span>{overlap_tag}{meta_line}</span>'
            f'<div class="row">{reorder_btns}'
            f'{form("goal_priority",g["id"])}<input type="hidden" name="mode" value="backlog"><button class="alt">Park in backlog</button></form>'
            f'{form("toggle",g["id"])}<button>Done</button></form>'
            f'</div></div>{status_form}</article>'
        )
    right += '</section>'

    right += f'<section><h2>Backlog ({len(backlog_goals)} parked)</h2>'
    if not backlog_goals:
        right += '<small>Commitments beyond your top 3 park here automatically so your weekly plan stays focused.</small>'
    for g in backlog_goals:
        others = [o for o in open_goals if o['id'] != g['id']]
        mk, matched = classify_goal_match(g['title'], others)
        overlap_tag = f' <span class="tag warn">Overlaps "{h(matched["title"])}"</span>' if mk in ('exact','overlap') and matched else ''
        g_st = g.get('goal_status','Deferred') if has_os else 'Backlog'
        promote_btn = (
            f'{form("goal_priority",g["id"])}<input type="hidden" name="mode" value="promote"><button class="alt">Promote to top 3</button></form>'
            if len(active_goals) < 3 else ''
        )
        right += (
            f'<article><div class="split"><span>{h(g["title"])} <span class="tag">{h(g_st)}</span>{overlap_tag}</span>'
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
        orig = f" · {r['origin']}" if has_os and r.get('origin') else ''
        rng = f"{r['period_start']}..{r['period_end']}" if has_os and r.get('period_start') else r['day']
        right += f"""<article><a href="/review?id={r['id']}">{h(rng)} (historical{h(orig)}) · {h(r['reflection'][:55])}</a></article>"""
    return grid(left,right+'</section>')

def page_for_action(action):
    if action in {'omnibox','omnibox_confirm','command_supply_notes','command_accept_alt','command_budget_choice','command_supply_budget','slot_status'}:
        return 'today'
    if action in {'toggle_rule','save_mode_controls'}:
        return 'rules'
    if action == 'check':
        return 'tasks'
    if action in {'card','study_intake','grade','quiz','quiz_attempt','timer_start','timer_pause','timer_resume','timer_stop','paper_start','paper_finish','paper_grade'}:
        return 'study'
    if action in {'build','select_repo','git_build','save_trusted_test_cmd','run_trusted_tests','diagnose_test_failure'}:
        return 'build'
    if action in {'create','analytics_preview','analytics_import','analytics_resolve_conflict','rerender_reel'}:
        return 'create'
    if action in {'goal','toggle','goal_priority','goal_meta','goal_reorder','protect_focus','reflection','export_ics'}:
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
        'today':('Your daily focus','One place for what to do next, finished drafts, and approvals.'),
        'rules':('Automation rules & modes','Control provider routing, daily caps, quiet hours and scheduled triggers.'),
        'jobs':('Automation queue','Review each draft before it enters your journal. Dismissed records stay in your private database.'),
        'tasks':('Your build checklist','Follow the setup steps, then verify each workflow. Select a task ID to mark it complete.'),
        'study':('What can you recall?', 'Turn one lecture into a question you can answer without notes.'),
        'build':('Build one small feature.', 'Define success, run your tests and keep the evidence.'),
        'create':('Make one idea clear.', 'Plan a short explainer and track how viewers respond.'),
        'review':('How did the week go?', 'Use your recent work to choose what to do next.')
    }[page]
    nav = (
        ''.join(f'<a class="{"on" if k==page else ""}" href="/{k}">{v}</a>' for k,v in PRIMARY_PAGES.items())
        + ''.join(f'<a class="sec {"on" if k==page else ""}" href="/{k}">{v}</a>' for k,v in SECONDARY_PAGES.items())
    )
    if page == 'today':
        body = today_view.render_today(db,form,field,h,args=args,form_data=form_data)
    elif page == 'rules':
        body = today_view.render_rules(db,form,field,h,args=args)
    elif page == 'jobs':
        body = ui.jobs(db,form,field,h,args=args,form_data=form_data)
    elif page == 'tasks':
        body = ui.checklist(db,form,h)
    elif page == 'study':
        body = study(db,ident,example,args,form_data=form_data)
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
    <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
    <title>{PAGES[page]} · Four Systems</title>{pwa.HEAD_TAGS}<style>{(BASE/'style.css').read_text()}</style>
    <main><header><strong>Four Systems</strong><div class="row"><small>{study_timer.today_ist():%a, %d %b %Y} · IST · Supabase Postgres</small><button type="button" id="pwa-install" class="alt" hidden>Install app</button>{auth_controls}</div></header>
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
    {pwa.CLIENT_SCRIPT.replace('{', '{{').replace('}', '}}')}</script></html>"""

def serve_private_media(db, raw_page):
    """Serve small authenticated Create preview assets (SRT/scenes/MP4 <=2 MB) without public exposure."""
    m = re.fullmatch(r'media/job-(\d+)/(subtitles\.srt|scenes\.txt|script\.txt|card-[0-4]\.png|storyboard\.mp4)', raw_page)
    if not m:
        return None
    jid = int(m.group(1))
    asset = m.group(2)
    jrow = db.execute("SELECT id,kind,result,demo FROM jobs WHERE id=%s AND result<>''", (jid,)).fetchone()
    if not jrow or jrow['kind'] != 'create':
        return None
    ctype_map = {
        '.srt': 'text/plain; charset=utf-8',
        '.txt': 'text/plain; charset=utf-8',
        '.png': 'image/png',
        '.mp4': 'video/mp4',
    }
    ext = Path(asset).suffix.lower()
    if not _in_cloud():
        folder = engine.BASE / 'outbox' / (('sample-' if jrow['demo'] else 'job-') + str(jid))
        fpath = folder / asset
        if fpath.is_file() and not fpath.is_symlink() and fpath.stat().st_size <= 2_000_000:
            return ctype_map[ext], fpath.read_bytes(), asset
    if asset in ('subtitles.srt', 'scenes.txt', 'script.txt'):
        import tempfile, movie
        with tempfile.TemporaryDirectory() as tmpd:
            tp = Path(tmpd)
            movie.outputs(tp, json.loads(jrow['result']), render=False)
            return ctype_map[ext], (tp / asset).read_bytes(), asset
    return None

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
        pwa_asset = pwa.serve_asset(raw_page)
        if pwa_asset:
            ctype, payload, extra_hdrs = pwa_asset
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            for hk, hv in extra_hdrs:
                self.send_header(hk, hv)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if raw_page.startswith('media/'):
            try:
                self.ensure_db()
                media = serve_private_media(self.server.db, raw_page)
            except psycopg.Error:
                return self.unavailable()
            if not media:
                return self.send_error(404)
            ctype, payload, fname = media
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Disposition', f'inline; filename="{fname}"')
            self.send_header('Cache-Control', 'private, no-store')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if raw_page == 'goals.ics':
            try:
                self.ensure_db()
                slots = rows(self.server.db,"SELECT * FROM schedule_slots WHERE status IN ('Planned','Started') ORDER BY id") if database.has_os_schema(self.server.db) else []
                ics = calendar_ics.build_goals_ics(rows(self.server.db,'SELECT * FROM goals WHERE done=0 ORDER BY id'),slots=slots).encode('utf-8')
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
        page = raw_page or 'today'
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
            if not 0 < length <= 6_000_000:
                return self.send_error(413)
            data = parse_post_body(self.headers.get('Content-Type',''), self.rfile.read(length))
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
