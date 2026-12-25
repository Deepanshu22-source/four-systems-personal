"""A single local worker with renewable leases, 3 provider modes, and 0-cost local fallbacks."""
import datetime as dt, json, re, hashlib, fcntl, os, shutil, socket, subprocess
from pathlib import Path
from psycopg.types.json import Jsonb
from contracts import rules,validate,display,instruction,example,format_pdf_pages
import providers,database,study_timer,rules_engine

VERSION='2026.12.26'
PROMPT_VERSION='v2'
DEFAULT_POLL_SECONDS=900
LEASE_SECONDS=300
SECRET_RE=re.compile(r'(?i)(-----BEGIN [A-Z ]*PRIVATE KEY|sk-[a-z0-9_-]{22,}|(?:password|api_key|secret_access_key)\s*[:=]\s*\S+)')
BASE=Path(__file__).resolve().parent
ROUTE=dict(study='agy',build='codex',create='agy',review='codex')
DEFAULT=dict(
    mode='local_only',
    paused=False,
    enable=[],
    daily_limit=4,
    weekly=False,
    render=False,
    route=ROUTE,
    repo='',
    trusted_test_cmd='',
    poll_interval=DEFAULT_POLL_SECONDS,
    quiet_hours='23:00-06:30',
    daily_budget_minutes=90,
    overage_confirmed=False,
    codex_confirmed=False,
)

def config_fingerprint(cfg):
    core=dict(mode=cfg.get('mode'),enable=sorted(cfg.get('enable',[])),route=cfg.get('route',{}),paused=bool(cfg.get('paused')))
    return hashlib.sha256(json.dumps(core,sort_keys=True).encode()).hexdigest()[:12]

def _infer_mode(raw, merged):
    if 'mode' in raw:
        return raw['mode']
    if not merged['enable']:
        return 'local_only'
    if all(merged['route'].get(k)=='agy' for k in rules):
        return 'antigravity_only'
    return 'custom'

def settings():
    file=BASE/'settings.json'
    raw=json.loads(file.read_text()) if file.exists() else {}
    obj={**DEFAULT,**raw}
    obj['route']={**ROUTE,**(raw.get('route') or {})}
    obj['mode']=_infer_mode(raw,obj)
    if obj['mode']=='antigravity_only':
        obj['route']={k:'agy' for k in rules}
    if not (
        obj['mode'] in rules_engine.PROVIDER_MODES
        and isinstance(obj['paused'],bool)
        and isinstance(obj['enable'],list) and all(x in rules for x in obj['enable'])
        and isinstance(obj['daily_limit'],int) and 0<=obj['daily_limit']<=20
        and isinstance(obj['route'],dict) and all(obj['route'].get(k) in ('codex','agy') for k in rules)
        and all(type(obj[k])==bool for k in ['weekly','render','overage_confirmed','codex_confirmed'])
        and isinstance(obj['repo'],str)
        and isinstance(obj['trusted_test_cmd'],str)
        and isinstance(obj['poll_interval'],int) and 60<=obj['poll_interval']<=86400
        and isinstance(obj['quiet_hours'],str)
        and isinstance(obj['daily_budget_minutes'],int) and 10<=obj['daily_budget_minutes']<=720
    ):
        raise ValueError('Review settings.json')
    return obj

def save_settings(cfg):
    merged={**DEFAULT,**cfg}
    if merged['mode']=='local_only':
        merged['enable']=[]
    elif merged['mode']=='antigravity_only':
        merged['route']={k:'agy' for k in rules}
    temp=BASE/'settings.tmp'
    temp.write_text(json.dumps(merged,indent=2))
    temp.replace(BASE/'settings.json')
    return merged

def record_worker_heartbeat(db,cfg=None,now=None,succeeded=False):
    cfg=cfg or settings()
    ts=study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    if not db.execute("SELECT to_regclass('four_systems.web_state') AS r").fetchone()['r']:
        return
    prev_row=db.execute("SELECT payload FROM web_state WHERE key='worker_status'").fetchone()
    prev=prev_row['payload'] if prev_row and isinstance(prev_row['payload'],dict) else {}
    iso=ts.isoformat(timespec='seconds')
    last_success=iso if succeeded else str(prev.get('last_success_at') or '')
    pending=db.execute("SELECT count(*) AS n FROM jobs WHERE state='Queued' AND demo=0").fetchone()['n']
    payload=dict(
        version=VERSION,
        config_version=config_fingerprint(cfg),
        last_seen_at=iso,
        last_success_at=last_success,
        mode=cfg['mode'],
        paused=bool(cfg['paused']),
        poll_interval=int(cfg.get('poll_interval',DEFAULT_POLL_SECONDS)),
        quiet_hours=cfg.get('quiet_hours','23:00-06:30'),
        daily_budget_minutes=int(cfg.get('daily_budget_minutes',90)),
        enable=list(cfg['enable']),
        daily_limit=int(cfg['daily_limit']),
        weekly=bool(cfg['weekly']),
        render=bool(cfg['render']),
        route=dict(cfg['route']),
        pending_count=int(pending),
    )
    db.execute(
        "INSERT INTO web_state(key,payload,updated_at) VALUES('worker_status',%s,%s) "
        "ON CONFLICT (key) DO UPDATE SET payload=EXCLUDED.payload,updated_at=EXCLUDED.updated_at",
        (Jsonb(payload),iso),
    )

def worker_status(db,now=None):
    ref_now=study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    pending=0
    if db is not None:
        pending=db.execute("SELECT count(*) AS n FROM jobs WHERE state='Queued' AND demo=0").fetchone()['n']
    if db is None or not db.execute("SELECT to_regclass('four_systems.web_state') AS r").fetchone()['r']:
        return dict(state='never',health='never_connected',last_seen_at='',last_seen_ist='',last_success_ist='',version='',poll_interval=DEFAULT_POLL_SECONDS,pending_count=pending,payload={})
    row=db.execute("SELECT payload FROM web_state WHERE key='worker_status'").fetchone()
    if not row or not isinstance(row['payload'],dict) or not row['payload'].get('last_seen_at'):
        return dict(state='never',health='never_connected',last_seen_at='',last_seen_ist='',last_success_ist='',version='',poll_interval=DEFAULT_POLL_SECONDS,pending_count=pending,payload={})
    payload=row['payload']
    try:
        seen_dt=study_timer.parse_ts(payload['last_seen_at'])
    except Exception:
        return dict(state='unknown',health='unknown',last_seen_at='',last_seen_ist='',last_success_ist='',version='',poll_interval=DEFAULT_POLL_SECONDS,pending_count=pending,payload=payload)
    poll_int=int(payload.get('poll_interval') or DEFAULT_POLL_SECONDS)
    overdue_after=max(1500,int(poll_int*1.75))
    age_secs=max(0,int((ref_now-seen_dt).total_seconds()))
    is_paused=bool(payload.get('paused')) or payload.get('mode')=='local_only' or not payload.get('enable')
    if age_secs>overdue_after:
        health='overdue'
        legacy_state='stale'
    elif is_paused:
        health='paused'
        legacy_state='online'
    else:
        health='recent_contact'
        legacy_state='online'
    succ_ist=study_timer.format_ist(payload['last_success_at']) if payload.get('last_success_at') else ''
    return dict(
        state=legacy_state,
        health=health,
        age_seconds=age_secs,
        overdue_after=overdue_after,
        poll_interval=poll_int,
        pending_count=pending,
        last_seen_at=payload['last_seen_at'],
        last_seen_ist=study_timer.format_ist(seen_dt),
        last_success_ist=succ_ist,
        version=str(payload.get('version') or ''),
        config_version=str(payload.get('config_version') or ''),
        payload=payload,
    )

def effective_settings(db=None):
    if not database.is_cloud():
        return settings()
    ws=worker_status(db).get('payload') or {}
    merged={**DEFAULT}
    if ws.get('mode') in rules_engine.PROVIDER_MODES:
        merged['mode']=ws['mode']
    if isinstance(ws.get('paused'),bool):
        merged['paused']=ws['paused']
    if isinstance(ws.get('enable'),list) and all(x in rules for x in ws['enable']):
        merged['enable']=list(ws['enable'])
    if isinstance(ws.get('daily_limit'),int) and 0<=ws['daily_limit']<=20:
        merged['daily_limit']=ws['daily_limit']
    if isinstance(ws.get('route'),dict) and all(ws['route'].get(k) in ('codex','agy') for k in rules):
        merged['route']=dict(ws['route'])
    if isinstance(ws.get('poll_interval'),int) and 60<=ws['poll_interval']<=86400:
        merged['poll_interval']=ws['poll_interval']
    if isinstance(ws.get('quiet_hours'),str):
        merged['quiet_hours']=ws['quiet_hours']
    if isinstance(ws.get('daily_budget_minutes'),int):
        merged['daily_budget_minutes']=ws['daily_budget_minutes']
    for k in ('weekly','render'):
        if isinstance(ws.get(k),bool):
            merged[k]=ws[k]
    return merged

def init(db):
    for kind in rules: (BASE/'inbox'/kind).mkdir(exist_ok=True,parents=True)
    (BASE/'outbox').mkdir(exist_ok=True)
    if database.has_os_schema(db):
        rules_engine.ensure_rules(db)

def compute_prompt_cache_key(kind, provider, source):
    norm=' '.join(str(source or '').split())
    return hashlib.sha256(f'{PROMPT_VERSION}:{kind}:{provider}:{norm}'.encode()).hexdigest()

def store_source(db, content, lecture_title='Study notes', course='', week_label='', source_kind='notes', origin_label='Dashboard'):
    """Store deduplicated source material once and return source_id (or None before migration 008)."""
    if not database.has_os_schema(db):
        return None
    clean=str(content or '').strip()
    if not clean:
        return None
    fp=hashlib.sha256(f'{source_kind}:{clean}'.encode()).hexdigest()
    sections=split_source_sections(clean)
    now_iso=study_timer.now_ist().isoformat(timespec='seconds')
    db.execute(
        """INSERT INTO sources(fingerprint,course,week_label,lecture_title,source_kind,origin_label,content,sections,version,created_at)
           VALUES(%s,%s,%s,%s,%s,%s,%s,%s,1,%s)
           ON CONFLICT (fingerprint) DO NOTHING""",
        (fp,course.strip(),week_label.strip(),lecture_title.strip() or 'Untitled source',source_kind,origin_label,clean,Jsonb(sections),now_iso),
    )
    row=db.execute('SELECT id FROM sources WHERE fingerprint=%s',(fp,)).fetchone()
    return row['id'] if row else None

def split_source_sections(text, chunk_limit=18000):
    """Split long notes or PDFs by [Page N] or Markdown headings without losing any text."""
    raw=str(text or '').strip()
    if not raw:
        return []
    blocks=re.split(r'(?m)(?=^\[Page \d+\]|^#{1,3}\s+\S)',raw)
    sections=[]
    buf=''
    title='Section 1'
    idx=1
    for blk in blocks:
        blk=blk.strip()
        if not blk:
            continue
        first_line=blk.splitlines()[0].strip()[:80]
        heading=first_line if (first_line.startswith('[Page ') or first_line.startswith('#')) else f'Part {idx}'
        if buf and len(buf)+len(blk)+2>chunk_limit:
            sections.append(dict(index=idx,title=title,chars=len(buf),excerpt=buf[:240]))
            idx+=1
            buf=blk
            title=heading
        else:
            if not buf:
                title=heading
            buf=(buf+'\n\n'+blk).strip() if buf else blk
    if buf:
        sections.append(dict(index=idx,title=title,chars=len(buf),excerpt=buf[:240]))
    return sections

def put(db,kind,label,source,demo=False,key=None,requested_provider=None,command_id=None,source_id=None):
    if kind not in rules or not source.strip() or len(source)>24000:
        raise ValueError('Expected 1 to 24,000 characters')
    raw=('demo' if demo else 'live')+kind+(key or source.strip())
    fingerprint=hashlib.sha256(raw.encode()).hexdigest()
    result=''
    if demo: result=json.dumps(validate(kind,example(kind),source),ensure_ascii=False)
    eff=effective_settings(db)
    req_prov='offline' if demo else (requested_provider if requested_provider in ('agy','codex') else eff['route'][kind])
    exec_prov='offline' if demo else ''
    cfg_ver=config_fingerprint(eff)
    cache_key='' if demo else compute_prompt_cache_key(kind,req_prov,source)
    if database.has_os_schema(db):
        db.execute(
            'INSERT INTO jobs(kind,label,fingerprint,source,state,provider,requested_provider,executed_provider,route_approved,'
            'command_id,source_id,config_version,prompt_cache_key,result,created,demo) '
            'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (fingerprint) DO NOTHING',
            (kind,label,fingerprint,source,'Sample' if demo else 'Queued',
             req_prov,req_prov,exec_prov,command_id,source_id,cfg_ver,cache_key,
             result,study_timer.today_ist().isoformat(),int(demo)),
        )
    else:
        db.execute(
            'INSERT INTO jobs(kind,label,fingerprint,source,state,provider,requested_provider,executed_provider,route_approved,result,created,demo) '
            'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s,%s) ON CONFLICT (fingerprint) DO NOTHING',
            (kind,label,fingerprint,source,'Sample' if demo else 'Queued',
             req_prov,req_prov,exec_prov,result,study_timer.today_ist().isoformat(),int(demo)),
        )
    row=db.execute('SELECT id,command_id FROM jobs WHERE fingerprint=%s',(fingerprint,)).fetchone()
    if database.has_os_schema(db) and command_id and row and not row.get('command_id'):
        db.execute('UPDATE jobs SET command_id=%s,source_id=COALESCE(source_id,%s) WHERE id=%s',(command_id,source_id,row['id']))
    return row['id']

def queue(db,kind,text,label='Dashboard',requested_provider=None,command_id=None,source_id=None):
    if kind=='review':
        from app import summary
        text=summary(db)+'\nAvailability and reflection\n'+text
    return put(db,kind,label,text,requested_provider=requested_provider,command_id=command_id,source_id=source_id)

def extract_uploaded_bytes(filename, raw_bytes):
    """Extract clean UTF-8 text from an authenticated file upload (.txt, .md, .diff, .patch, .pdf)."""
    if not raw_bytes or len(raw_bytes)>5_000_000:
        raise ValueError('Upload a non-empty file up to 5 MB.')
    suffix=Path(filename or 'notes.txt').suffix.lower()
    if suffix not in {'.txt','.md','.pdf','.diff','.patch'}:
        raise ValueError('Supported upload formats: .txt, .md, .pdf, .diff, .patch')
    if suffix=='.pdf':
        if not shutil.which('pdftotext'):
            raise ValueError('Poppler pdftotext is not available on this host. Paste lecture text or drop the PDF into inbox/study on your Mac.')
        import tempfile
        with tempfile.NamedTemporaryFile(suffix='.pdf',delete=True) as tmp:
            tmp.write(raw_bytes)
            tmp.flush()
            r=subprocess.run(['pdftotext','-enc','UTF-8',tmp.name,'-'],text=True,capture_output=True,timeout=30)
            if r.returncode or not r.stdout.strip():
                ocr_hint=' Local tesseract OCR is installed — run OCR first.' if shutil.which('tesseract') else ' Empty/scanned PDF detected (no text layer; install optional free tesseract OCR or paste a corrected excerpt).'
                raise ValueError('Unreadable or scanned PDF.'+ocr_hint)
            return format_pdf_pages(r.stdout), 'pdf'
    try:
        decoded=raw_bytes.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError('Expected UTF-8 encoded text.') from exc
    if not decoded.strip():
        raise ValueError('Uploaded file contains no text.')
    kind_map={'.md':'markdown','.diff':'diff','.patch':'diff'}
    return decoded, kind_map.get(suffix,'notes')

def read_source(f):
    if f.is_symlink() or not f.is_file() or f.stat().st_size>10000000:
        raise ValueError('Only regular files up to 10 MB are supported')
    if f.suffix.lower()=='.pdf':
        if not shutil.which('pdftotext'): raise ValueError('Install Poppler for text PDFs')
        r=subprocess.run(['pdftotext','-enc','UTF-8',str(f),'-'],text=True,capture_output=True,timeout=30)
        if r.returncode or not r.stdout.strip():
            ocr_note=' Run local tesseract OCR first.' if shutil.which('tesseract') else ' Paste text or install optional free tesseract OCR.'
            raise ValueError('Unreadable PDF.'+ocr_note)
        return format_pdf_pages(r.stdout)
    return f.read_text(encoding='utf-8')

def scan(db):
    import time
    problems=[]
    has_os=database.has_os_schema(db)
    for k in rules:
        for f in sorted((BASE/'inbox'/k).iterdir()):
            if f.name.startswith('.') or f.suffix.lower() not in {'.txt','.md','.pdf','.diff','.patch'}: continue
            try:
                if time.time()-f.stat().st_mtime<3: continue
                text=read_source(f)
                sig=hashlib.sha256(text.strip().encode()).hexdigest()
                if not db.execute('SELECT 1 FROM jobs WHERE kind=%s AND label=%s AND demo=0',(k,'Inbox '+sig)).fetchone():
                    sid=store_source(db,text[:24000],lecture_title=f.stem,source_kind='pdf' if f.suffix.lower()=='.pdf' else 'notes',origin_label='Inbox '+f.name) if has_os else None
                    # Split oversized inbox lectures cleanly instead of dropping sections
                    if len(text)>24000 and k=='study':
                        chunks=_split_into_bounded_chunks(text,22000)
                        for idx,ch in enumerate(chunks,1):
                            part_sig=hashlib.sha256((sig+f':part{idx}').encode()).hexdigest()
                            queue(db,k,ch,f'Inbox {sig}' if idx==1 else f'Inbox {part_sig}',source_id=sid)
                    else:
                        queue(db,k,text,'Inbox '+sig,source_id=sid)
                    if has_os and k=='study':
                        rules_engine.record_rule_outcome(db,'inbox_lecture',f'Queued {f.name}')
            except (ValueError,OSError,subprocess.TimeoutExpired) as e:
                problems.append(f'{f.name} — {e}')
    (BASE/'outbox'/'inbox-errors.txt').write_text('\n'.join(problems))

def _split_into_bounded_chunks(text, limit=22000):
    paras=text.split('\n\n')
    chunks=[]
    cur=''
    for p in paras:
        p=p.strip()
        if not p:
            continue
        while len(p)>limit:
            if cur:
                chunks.append(cur)
                cur=''
            chunks.append(p[:limit])
            p=p[limit:]
        if cur and len(cur)+len(p)+2>limit:
            chunks.append(cur)
            cur=p
        else:
            cur=(cur+'\n\n'+p) if cur else p
    if cur:
        chunks.append(cur)
    return chunks

def export(job,render=False):
    from movie import outputs
    data=json.loads(job['result'])
    d=BASE/'outbox'/('sample-' if job['demo'] else 'job-')
    folder=d.with_name(d.name+str(job['id']))
    folder.mkdir(exist_ok=True)
    (folder/'draft.txt').write_text(display(data))
    (folder/'result.json').write_text(json.dumps(data,ensure_ascii=False,indent=2))
    if job['kind']=='create':
        outputs(folder,data,render)

def _sync_command_state(db, command_id):
    if not command_id or not database.has_os_schema(db):
        return
    jobs_rows=db.execute('SELECT state FROM jobs WHERE command_id=%s',(command_id,)).fetchall()
    if not jobs_rows:
        return
    states={r['state'] for r in jobs_rows}
    if states & {'Paused','Failed','UnknownOutcome'}:
        new_state='PartialFailure'
    elif states <= {'Accepted','Dismissed','Cancelled'}:
        new_state='Completed'
    else:
        new_state='Active'
    db.execute(
        'UPDATE commands SET state=%s,updated_at=%s WHERE id=%s AND state<>%s',
        (new_state,study_timer.now_ist().isoformat(timespec='seconds'),command_id,'NeedsInput'),
    )

def decide(db,i,action,selected_indices=None,selected_cards=None,selected_mcqs=None,goal_actions=None):
    from app import save
    row=db.execute('SELECT * FROM jobs WHERE id=%s FOR UPDATE',(i,)).fetchone()
    if not row: raise ValueError('Missing job')
    state=row['state']
    has_os=database.has_os_schema(db)
    if action=='retry' and state in ('Paused','Failed','UnknownOutcome'):
        if has_os:
            db.execute("UPDATE jobs SET state='Queued',detail='',dispatch_uncertain=0,lease_owner='',lease_expires_at=NULL WHERE id=%s",(i,))
        else:
            db.execute("UPDATE jobs SET state='Queued',detail='' WHERE id=%s",(i,))
    elif action=='approve_route' and state=='Paused' and not row['demo']:
        db.execute("UPDATE jobs SET state='Queued',route_approved=1,detail='' WHERE id=%s",(i,))
    elif action=='cancel' and state in ('Queued','Paused','NeedsInput','UnknownOutcome'):
        db.execute("UPDATE jobs SET state='Cancelled' WHERE id=%s",(i,))
    elif action=='dismiss' and state in ['Draft','Queued','Paused','Failed','UnknownOutcome','NeedsInput','Sample']:
        db.execute("UPDATE jobs SET state='Dismissed' WHERE id=%s",(i,))
    elif action=='accept' and state=='Draft' and not row['demo']:
        k=row['kind']
        obj=validate(k,json.loads(row['result']),row['source'])
        src_meta={}
        if has_os and row.get('source_id'):
            srow=db.execute('SELECT course,week_label,lecture_title FROM sources WHERE id=%s',(row['source_id'],)).fetchone()
            if srow: src_meta=dict(srow)
        if k=='study':
            cards_list=obj['cards']
            for idx,c in enumerate(cards_list):
                if selected_cards is not None and idx not in selected_cards:
                    continue
                cite=f" ({c['page']})" if c.get('page') else ''
                extra_notes=[]
                if obj.get('worked_example'):
                    extra_notes.append('Worked example: '+obj['worked_example'])
                if obj.get('misconceptions'):
                    extra_notes.append('Watch misconception: '+'; '.join(obj['misconceptions'][:2]))
                note_body='\n'.join([obj['summary'], *extra_notes, f'Evidence{cite}: '+c['quote']])
                save(db,dict(
                    action='card',
                    topic=obj['title'],
                    notes=note_body,
                    question=c['question'],
                    answer=c['answer'],
                    course=src_meta.get('course',''),
                    week_label=src_meta.get('week_label',''),
                    lecture_title=src_meta.get('lecture_title',''),
                    hint=c.get('hint',''),
                    card_kind=c.get('kind','recall'),
                    source_id=str(row.get('source_id') or ''),
                    source_job=str(i),
                ))
            for qidx,mcq in enumerate(obj.get('mcqs') or ()):
                if selected_mcqs is not None and qidx not in selected_mcqs:
                    continue
                save(db,dict(
                    action='quiz',
                    topic=obj['title'],
                    question=mcq['question'],
                    choice_a=mcq['choice_a'],
                    choice_b=mcq['choice_b'],
                    choice_c=mcq['choice_c'],
                    choice_d=mcq['choice_d'],
                    correct_option=mcq['correct_option'],
                    explanation=mcq.get('explanation',''),
                    course=src_meta.get('course',''),
                    source_id=str(row.get('source_id') or ''),
                    source_job=str(i),
                ))
            if obj.get('application_question'):
                app_q=obj['application_question']
                if isinstance(app_q,dict) and app_q.get('question') and app_q.get('answer'):
                    save(db,dict(
                        action='card',
                        topic=obj['title']+' · Application',
                        notes=obj['summary'],
                        question=app_q['question'],
                        answer=app_q['answer'],
                        course=src_meta.get('course',''),
                        week_label=src_meta.get('week_label',''),
                        lecture_title=src_meta.get('lecture_title',''),
                        hint=app_q.get('hint',''),
                        card_kind='application',
                        source_id=str(row.get('source_id') or ''),
                        source_job=str(i),
                    ))
        elif k=='review':
            today_d=study_timer.today_ist()
            start_d=(today_d-dt.timedelta(days=6)).isoformat()
            end_d=today_d.isoformat()
            if has_os:
                db.execute(
                    'INSERT INTO reviews(day,period_start,period_end,origin,summary,reflection) VALUES(%s,%s,%s,%s,%s,%s)',
                    (end_d,start_d,end_d,'accepted_ai',row['source'],display(obj)),
                )
            else:
                db.execute(
                    'INSERT INTO reviews(day,summary,reflection) VALUES(%s,%s,%s)',
                    (end_d,row['source'],display(obj)),
                )
            for idx,g in enumerate(obj['goals']):
                decision=(goal_actions or {}).get(idx)
                if decision=='skip':
                    continue
                if decision=='defer':
                    save(db,dict(action='goal',title=g,force_backlog='1',goal_status='Deferred'))
                    continue
                if selected_indices is not None and idx not in selected_indices and decision is None:
                    continue
                save(db,dict(action='goal',title=g))
        else:
            # Never mark an accepted AI proposal Tested or Shipped automatically.
            meta_obj={}
            if k=='build':
                meta_obj={
                    'ai_proposal':True,
                    'edge_cases':obj.get('edge_cases',[]),
                    'rollback_plan':obj.get('rollback_plan',''),
                    'self_test_prompt':obj.get('self_test',''),
                }
            elif k=='create':
                meta_obj={
                    'ai_proposal':True,
                    'keywords':obj.get('keywords',[]),
                    'alt_text':obj.get('alt_text',''),
                }
            save(db,dict(
                action=k,
                title=obj['title'],
                brief=row['source'],
                stage='Idea' if k=='build' else 'Script',
                evidence=f'Accepted from Job #{i} draft. No verified results yet.',
                source_job=str(i),
                command_id=str(row.get('command_id') or ''),
                source_id=str(row.get('source_id') or ''),
                meta_json=json.dumps(meta_obj),
                next_step=obj['tasks'][0] if k=='build' else obj['checks'][0],
            ))
        db.execute("UPDATE jobs SET state='Accepted' WHERE id=%s",(i,))
    else:
        raise ValueError('Job status has changed')
    if has_os and row.get('command_id'):
        _sync_command_state(db,row['command_id'])

def routine(db,now,cfg):
    from app import summary
    day=now.date().isoformat()
    today=BASE/'outbox'/'today.txt'
    due=db.execute('SELECT topic,question FROM cards WHERE due<=%s ORDER BY due,id',(day,)).fetchall()
    goals=db.execute('SELECT title FROM goals WHERE done=0').fetchall()
    todo=db.execute("SELECT title,next_step FROM work WHERE stage NOT IN ('Shipped','Published')").fetchall()
    today.write_text('\n'.join([day, 'Recall due'] + [r['topic']+' / '+r['question'] for r in due]+['Open goals']+
             [r['title'] for r in goals]+['Next actions']+[r['title']+' / '+r['next_step'] for r in todo]))
    if database.has_os_schema(db):
        rules_engine.evaluate_periodic_rules(db,cfg,now=now,dry_run=False)
    if now.weekday() in (6,0):
        week=(now.date()-dt.timedelta(days=1 if now.weekday()==0 else 0)).isoformat()
        start=(now.date()-dt.timedelta(days=6)).isoformat()
        cards=db.execute("""SELECT c.topic,c.question,c.answer,
                    sum(CASE WHEN a.correct=0 AND a.day>=%s THEN 1 ELSE 0 END) AS errors
                    FROM cards c LEFT JOIN attempts a ON a.card=c.id
                    GROUP BY c.id ORDER BY errors DESC,c.due,c.id LIMIT 10""",(start,)).fetchall()
        if cards:
            paper=BASE/'outbox'/('practice-'+week)
            paper.mkdir(exist_ok=True)
            for field,title in (('question','questions'),('answer','answers')):
                content=[f"{i}. {r['topic']} — {r[field]}" for i,r in enumerate(cards,1)]
                (paper/(title+'.txt')).write_text('\n\n'.join(content))
    if cfg['weekly'] and not cfg.get('paused') and cfg.get('mode')!='local_only' and 'review' in cfg['enable']:
        if (now.weekday()==6 and now.hour>=18) or now.weekday()==0:
            sunday=now.date()-dt.timedelta(days=1 if now.weekday()==0 else 0)
            stamp=sunday.isoformat()
            if db.execute('INSERT INTO ticks(day) VALUES(%s) ON CONFLICT (day) DO NOTHING',(stamp,)).rowcount:
                put(db,'review','Weekly '+stamp,summary(db)[:23000]+'\nUse recorded evidence only. Ask for missing time budget.',key='weekly-'+stamp)
                if database.has_os_schema(db):
                    rules_engine.record_rule_outcome(db,'sunday_6pm_review',f'Queued weekly review {stamp}',now=now)

def recover_expired_leases(db, now):
    """Recover only crashed/expired Running claims; flag post-dispatch crashes as UnknownOutcome."""
    has_os=database.has_os_schema(db)
    if not has_os:
        db.execute("UPDATE jobs SET state='Paused',detail='Interrupted worker. Check usage before retry.' WHERE state='Running'")
        return
    iso=now.isoformat(timespec='seconds')
    expired=db.execute(
        "SELECT id,dispatch_uncertain FROM jobs WHERE state='Running' AND (lease_expires_at IS NULL OR lease_expires_at<=%s) FOR UPDATE SKIP LOCKED",
        (iso,),
    ).fetchall()
    for r in expired:
        if r.get('dispatch_uncertain'):
            db.execute(
                "UPDATE jobs SET state='UnknownOutcome',lease_owner='',lease_expires_at=NULL,"
                "detail='Worker lease expired after provider dispatch started — model may have run. Check provider history before retrying.' "
                "WHERE id=%s",
                (r['id'],),
            )
        else:
            db.execute(
                "UPDATE jobs SET state='Paused',lease_owner='',lease_expires_at=NULL,"
                "detail='Worker interrupted before dispatch. Safe to retry.' WHERE id=%s",
                (r['id'],),
            )

def renew_lease(db, job_id, worker_id, now=None):
    if not database.has_os_schema(db):
        return True
    ts=study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    exp=(ts+dt.timedelta(seconds=LEASE_SECONDS)).isoformat(timespec='seconds')
    return bool(db.execute(
        "UPDATE jobs SET lease_expires_at=%s WHERE id=%s AND state='Running' AND lease_owner=%s",
        (exp,job_id,worker_id),
    ).rowcount)

def step(db,gen=None,worker_id=None,now=None):
    gen=gen or providers.generate
    cfg=settings()
    ts=study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    day=ts.date().isoformat()
    wid=worker_id or f"{socket.gethostname()}:{os.getpid()}"
    has_os=database.has_os_schema(db)

    with db.transaction():
        recover_expired_leases(db,ts)
        scan(db)
        routine(db,ts,cfg)
        record_worker_heartbeat(db,cfg,ts)

    count=db.execute('SELECT count(*) AS n FROM calls WHERE day=%s',(day,)).fetchone()['n']
    if cfg.get('paused') or cfg.get('mode')=='local_only':
        return count

    paused={
        r['executed_provider'] for r in db.execute(
            "SELECT executed_provider FROM jobs WHERE state IN ('Paused','UnknownOutcome') AND executed_provider IN ('agy','codex')"
        )
    }

    queued_ids=[r['id'] for r in db.execute("SELECT id FROM jobs WHERE state='Queued' ORDER BY id").fetchall()]
    any_succeeded=False
    for i in queued_ids:
        cfg=settings()
        if cfg.get('paused') or cfg.get('mode')=='local_only':
            break
        # Claim atomically under transaction lock so two concurrent workers never double-launch a job or exceed daily_limit.
        call_id=None
        cached_raw=None
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(471933206)")
            count=db.execute('SELECT count(*) AS n FROM calls WHERE day=%s',(day,)).fetchone()['n']
            if count>=cfg['daily_limit']:
                break
            row=db.execute("SELECT * FROM jobs WHERE id=%s AND state='Queued' FOR UPDATE SKIP LOCKED",(i,)).fetchone()
            if not row:
                continue
            k=row['kind']
            name=cfg['route'][k]
            if k not in cfg['enable'] or name in paused:
                continue
            if name=='codex' and cfg.get('mode')=='custom' and not cfg.get('codex_confirmed') and gen is providers.generate:
                db.execute(
                    "UPDATE jobs SET state='Paused',detail='Codex requires explicit --confirm-codex opt-in to protect ChatGPT balances.' WHERE id=%s",
                    (i,),
                )
                continue
            req_prov=row.get('requested_provider') or row['provider']
            if req_prov!=name and not row.get('route_approved'):
                conflict_msg=(
                    f'Route conflict: queued for {req_prov}, but Mac worker is configured for {name}. '
                    f'Approve provider switch or change worker route.'
                )
                db.execute("UPDATE jobs SET state='Paused',detail=%s WHERE id=%s AND state='Queued'",(conflict_msg,i))
                _sync_command_state(db,row.get('command_id'))
                continue
            if SECRET_RE.search(row['source']):
                hold_msg='Possible secret. Dismiss and submit a sanitised copy.'
                if db.execute("UPDATE jobs SET state='Paused',detail=%s WHERE id=%s AND state='Queued'",(hold_msg,i)).rowcount:
                    db.execute('INSERT INTO validation_holds(job,day,reason) VALUES(%s,%s,%s)',(i,day,hold_msg))
                _sync_command_state(db,row.get('command_id'))
                continue

            # Check verified local prompt/source-version cache before reserving a model launch!
            cache_key=compute_prompt_cache_key(k,name,row['source'])
            if has_os and cache_key:
                hit=db.execute(
                    "SELECT result FROM jobs WHERE prompt_cache_key=%s AND state IN ('Draft','Accepted') AND result<>'' AND id<>%s ORDER BY id DESC LIMIT 1",
                    (cache_key,i),
                ).fetchone()
                if hit:
                    try:
                        validate(k,json.loads(hit['result']),row['source'])
                        cached_raw=hit['result']
                        db.execute(
                            "UPDATE jobs SET result=%s,state='Draft',provider=%s,executed_provider=%s,prompt_cache_key=%s,"
                            "detail='Reused verified cache for identical source & route (0 launches spent).' WHERE id=%s",
                            (cached_raw,name,name,cache_key,i),
                        )
                    except Exception:
                        cached_raw=None
            if cached_raw is not None:
                _sync_command_state(db,row.get('command_id'))
            else:
                lease_exp=(ts+dt.timedelta(seconds=LEASE_SECONDS)).isoformat(timespec='seconds')
                if has_os:
                    db.execute(
                        "UPDATE jobs SET state='Running',provider=%s,executed_provider=%s,lease_owner=%s,lease_expires_at=%s,"
                        "dispatch_uncertain=1,prompt_cache_key=%s,config_version=%s WHERE id=%s AND state='Queued'",
                        (name,name,wid,lease_exp,cache_key,config_fingerprint(cfg),i),
                    )
                    call_id=db.execute(
                        "INSERT INTO calls(job,day,provider,outcome) VALUES(%s,%s,%s,'launched') RETURNING id",
                        (i,day,name),
                    ).fetchone()['id']
                else:
                    db.execute(
                        "UPDATE jobs SET state='Running',provider=%s,executed_provider=%s WHERE id=%s AND state='Queued'",
                        (name,name,i),
                    )
                    db.execute('INSERT INTO calls(job,day,provider) VALUES(%s,%s,%s)',(i,day,name))
                count+=1

        if cached_raw is not None:
            try: export(dict(row,result=cached_raw),cfg['render'])
            except Exception: pass
            any_succeeded=True
            continue

        try:
            obj=validate(k,gen(name,instruction(k,row['source'])),row['source'])
            raw=json.dumps(obj,ensure_ascii=False)
        except Exception as e:
            msg=str(e)[:190] if type(e)==ValueError else 'Invalid result or CLI error. Check installation, login and limits.'
            with db.transaction():
                if has_os:
                    db.execute(
                        "UPDATE jobs SET state='Paused',detail=%s,dispatch_uncertain=0,lease_owner='',lease_expires_at=NULL WHERE id=%s",
                        (msg,i),
                    )
                    if call_id:
                        db.execute("UPDATE calls SET outcome='failed' WHERE id=%s",(call_id,))
                    _sync_command_state(db,row.get('command_id'))
                else:
                    db.execute("UPDATE jobs SET state='Paused',detail=%s WHERE id=%s",(msg,i))
            paused.add(name)
            continue

        with db.transaction():
            if has_os:
                db.execute(
                    "UPDATE jobs SET result=%s,state='Draft',dispatch_uncertain=0,lease_owner='',lease_expires_at=NULL WHERE id=%s",
                    (raw,i),
                )
                if call_id:
                    db.execute("UPDATE calls SET outcome='succeeded' WHERE id=%s",(call_id,))
                _sync_command_state(db,row.get('command_id'))
            else:
                db.execute("UPDATE jobs SET result=%s,state='Draft' WHERE id=%s",(raw,i))
        any_succeeded=True
        try: export(dict(row,result=raw),cfg['render'])
        except Exception:
            with db.transaction(): db.execute("UPDATE jobs SET detail='Export or render failed. Draft saved. Run export again locally.' WHERE id=%s",(i,))

    with db.transaction():
        record_worker_heartbeat(db,settings(),study_timer.now_ist(),succeeded=any_succeeded)
    return db.execute('SELECT count(*) AS n FROM calls WHERE day=%s',(day,)).fetchone()['n']

def tick(db):
    with open(BASE/'worker.lock','a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return
        if not database.exclusive(db): return
        try: return step(db)
        finally: database.unlock(db)
