"""A single local worker. No web scraping, stored passwords, or API clients."""
import datetime as dt, json, re, hashlib, fcntl, os, shutil, subprocess
from pathlib import Path
from psycopg.types.json import Jsonb
from contracts import rules,validate,display,instruction,example,format_pdf_pages
import providers,database,study_timer

VERSION='2026.12.25'
WORKER_STALE_SECONDS=25*60
SECRET_RE=re.compile(r'(?i)(-----BEGIN [A-Z ]*PRIVATE KEY|sk-[a-z0-9_-]{22,}|(?:password|api_key|secret_access_key)\s*[:=]\s*\S+)')
BASE=Path(__file__).resolve().parent
ROUTE=dict(study='agy',build='codex',create='agy',review='codex')
DEFAULT=dict(enable=[],daily_limit=4,weekly=False,render=False,route=ROUTE,repo='')
def settings():
    file=BASE/'settings.json'
    obj={**DEFAULT,**(json.loads(file.read_text()) if file.exists() else {})}
    if not (isinstance(obj['enable'],list) and all(x in rules for x in obj['enable'])
            and isinstance(obj['daily_limit'],int) and 0<=obj['daily_limit']<=20
            and isinstance(obj['route'],dict) and all(obj['route'].get(k) in ('codex','agy') for k in rules)
            and all(type(obj[k])==bool for k in ['weekly','render'])
            and isinstance(obj['repo'],str)):
        raise ValueError('Review settings.json')
    return obj

def save_settings(cfg):
    temp=BASE/'settings.tmp'
    temp.write_text(json.dumps(cfg,indent=2))
    temp.replace(BASE/'settings.json')
    return cfg

def record_worker_heartbeat(db,cfg=None,now=None):
    cfg=cfg or settings()
    ts=study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    if not db.execute("SELECT to_regclass('four_systems.web_state') AS r").fetchone()['r']:
        return
    payload=dict(
        version=VERSION,
        last_seen_at=ts.isoformat(timespec='seconds'),
        enable=list(cfg['enable']),
        daily_limit=int(cfg['daily_limit']),
        weekly=bool(cfg['weekly']),
        render=bool(cfg['render']),
        route=dict(cfg['route']),
    )
    db.execute(
        "INSERT INTO web_state(key,payload,updated_at) VALUES('worker_status',%s,%s) "
        "ON CONFLICT (key) DO UPDATE SET payload=EXCLUDED.payload,updated_at=EXCLUDED.updated_at",
        (Jsonb(payload),ts.isoformat(timespec='seconds')),
    )

def worker_status(db,now=None):
    ref_now=study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    if db is None or not db.execute("SELECT to_regclass('four_systems.web_state') AS r").fetchone()['r']:
        return dict(state='never',last_seen_at='',last_seen_ist='',version='',payload={})
    row=db.execute("SELECT payload FROM web_state WHERE key='worker_status'").fetchone()
    if not row or not isinstance(row['payload'],dict) or not row['payload'].get('last_seen_at'):
        return dict(state='never',last_seen_at='',last_seen_ist='',version='',payload={})
    payload=row['payload']
    seen_dt=study_timer.parse_ts(payload['last_seen_at'])
    age_secs=max(0,int((ref_now-seen_dt).total_seconds()))
    state='online' if age_secs<=WORKER_STALE_SECONDS else 'stale'
    return dict(
        state=state,
        age_seconds=age_secs,
        last_seen_at=payload['last_seen_at'],
        last_seen_ist=study_timer.format_ist(seen_dt),
        version=str(payload.get('version') or ''),
        payload=payload,
    )

def effective_settings(db=None):
    if not database.is_cloud():
        return settings()
    ws=worker_status(db).get('payload') or {}
    merged={**DEFAULT}
    if isinstance(ws.get('enable'),list) and all(x in rules for x in ws['enable']):
        merged['enable']=list(ws['enable'])
    if isinstance(ws.get('daily_limit'),int) and 0<=ws['daily_limit']<=20:
        merged['daily_limit']=ws['daily_limit']
    if isinstance(ws.get('route'),dict) and all(ws['route'].get(k) in ('codex','agy') for k in rules):
        merged['route']=dict(ws['route'])
    for k in ('weekly','render'):
        if isinstance(ws.get(k),bool):
            merged[k]=ws[k]
    return merged

def init(db):
    for kind in rules: (BASE/'inbox'/kind).mkdir(exist_ok=True,parents=True)
    (BASE/'outbox').mkdir(exist_ok=True)

def put(db,kind,label,source,demo=False,key=None,requested_provider=None):
    if kind not in rules or not source.strip() or len(source)>24000:
        raise ValueError('Expected 1 to 24,000 characters')
    raw=('demo' if demo else 'live')+kind+(key or source.strip())
    fingerprint=hashlib.sha256(raw.encode()).hexdigest()
    result=''
    if demo: result=json.dumps(validate(kind,example(kind),source),ensure_ascii=False)
    eff=effective_settings(db)
    req_prov='offline' if demo else (requested_provider if requested_provider in ('agy','codex') else eff['route'][kind])
    exec_prov='offline' if demo else ''
    db.execute(
        'INSERT INTO jobs(kind,label,fingerprint,source,state,provider,requested_provider,executed_provider,route_approved,result,created,demo) '
        'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s,%s) ON CONFLICT (fingerprint) DO NOTHING',
        (kind,label,fingerprint,source,'Sample' if demo else 'Queued',
         req_prov,req_prov,exec_prov,result,study_timer.today_ist().isoformat(),int(demo)),
    )
    return db.execute('SELECT id FROM jobs WHERE fingerprint=%s',(fingerprint,)).fetchone()['id']

def queue(db,kind,text,label='Dashboard',requested_provider=None):
    if kind=='review':
        from app import summary
        text=summary(db)+'\nAvailability and reflection\n'+text
    return put(db,kind,label,text,requested_provider=requested_provider)

def read_source(f):
    if f.is_symlink() or not f.is_file() or f.stat().st_size>10000000:
        raise ValueError('Only regular files up to 10 MB are supported')
    if f.suffix.lower()=='.pdf':
        if not shutil.which('pdftotext'): raise ValueError('Install Poppler for text PDFs')
        r=subprocess.run(['pdftotext','-enc','UTF-8',str(f),'-'],text=True,capture_output=True,timeout=30)
        if r.returncode or not r.stdout.strip(): raise ValueError('Unreadable PDF. Paste text or OCR it first')
        return format_pdf_pages(r.stdout)
    return f.read_text(encoding='utf-8')

def scan(db):
    import time
    problems=[]
    for k in rules:
        for f in sorted((BASE/'inbox'/k).iterdir()):
            if f.name.startswith('.') or f.suffix.lower() not in {'.txt','.md','.pdf','.diff','.patch'}: continue
            try:
                if time.time()-f.stat().st_mtime<3: continue
                text=read_source(f)
                # Archive by content. Leave input files untouched.
                sig=hashlib.sha256(text.strip().encode()).hexdigest()
                if not db.execute('SELECT 1 FROM jobs WHERE kind=%s AND label=%s AND demo=0',(k,'Inbox '+sig)).fetchone():
                    queue(db,k,text,'Inbox '+sig)
            except (ValueError,OSError,subprocess.TimeoutExpired) as e:
                problems.append(f'{f.name} — {e}')
    (BASE/'outbox'/'inbox-errors.txt').write_text('\n'.join(problems))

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

def decide(db,i,action,selected_indices=None):
    from app import save
    row=db.execute('SELECT * FROM jobs WHERE id=%s FOR UPDATE',(i,)).fetchone()
    if not row: raise ValueError('Missing job')
    state=row['state']
    if action=='retry' and state=='Paused':
        db.execute("UPDATE jobs SET state='Queued',detail='' WHERE id=%s",(i,))
    elif action=='approve_route' and state=='Paused' and not row['demo']:
        db.execute("UPDATE jobs SET state='Queued',route_approved=1,detail='' WHERE id=%s",(i,))
    elif action=='dismiss' and state in ['Draft','Queued','Paused','Sample']:
        db.execute("UPDATE jobs SET state='Dismissed' WHERE id=%s",(i,))
    elif action=='accept' and state=='Draft' and not row['demo']:
        k=row['kind']
        obj=validate(k,json.loads(row['result']),row['source'])
        if k=='study':
            for c in obj['cards']:
                cite=f" ({c['page']})" if c.get('page') else ''
                save(db,dict(action='card',topic=obj['title'],notes=obj['summary']+f'\nEvidence{cite}: '+c['quote'],question=c['question'],answer=c['answer']))
        elif k=='review':
            db.execute('INSERT INTO reviews(day,summary,reflection) VALUES(%s,%s,%s)',
                       (study_timer.today_ist().isoformat(),row['source'],display(obj)))
            goals_to_apply=[
                g for idx,g in enumerate(obj['goals'])
                if selected_indices is None or idx in selected_indices
            ]
            for g in goals_to_apply:
                save(db,dict(action='goal',title=g))
        else:
            save(db,dict(action=k,title=obj['title'],brief=row['source'],stage='Idea' if k=='build' else 'Script',
                 evidence=f'Accepted from Job #{i} draft. No verified results yet.',
                 source_job=str(i),
                 next_step=obj['tasks'][0] if k=='build' else obj['checks'][0]))
        db.execute("UPDATE jobs SET state='Accepted' WHERE id=%s",(i,))
    else: raise ValueError('Job status has changed')

def routine(db,now,cfg):
    from app import summary
    day=now.date().isoformat()
    today=BASE/'outbox'/'today.txt'
    due=db.execute('SELECT topic,question FROM cards WHERE due<=%s ORDER BY due,id',(day,)).fetchall()
    goals=db.execute('SELECT title FROM goals WHERE done=0').fetchall()
    todo=db.execute("SELECT title,next_step FROM work WHERE stage NOT IN ('Shipped','Published')").fetchall()
    today.write_text('\n'.join([day, 'Recall due'] + [r['topic']+' / '+r['question'] for r in due]+['Open goals']+
             [r['title'] for r in goals]+['Next actions']+[r['title']+' / '+r['next_step'] for r in todo]))
    # Rebuild the practice set from real recall history without a model call.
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
    if cfg['weekly'] and 'review' in cfg['enable']:
        # Run on Sunday after 18:00, or catch up on Monday.
        if (now.weekday()==6 and now.hour>=18) or now.weekday()==0:
            sunday=now.date()-dt.timedelta(days=1 if now.weekday()==0 else 0)
            stamp=sunday.isoformat()
            if db.execute('INSERT INTO ticks(day) VALUES(%s) ON CONFLICT (day) DO NOTHING',(stamp,)).rowcount:
                put(db,'review','Weekly '+stamp,summary(db)[:23000]+'\nUse recorded evidence only. Ask for missing time budget.',key='weekly-'+stamp)

def step(db,gen=None):
    gen=gen or providers.generate
    cfg=settings()
    now=study_timer.now_ist()
    day=now.date().isoformat()
    with db.transaction():
        db.execute("UPDATE jobs SET state='Paused',detail='Interrupted worker. Check usage before retry.' WHERE state='Running'")
        scan(db)
        routine(db,now,cfg)
        record_worker_heartbeat(db,cfg,now)
    count=db.execute('SELECT count(*) AS n FROM calls WHERE day=%s',(day,)).fetchone()['n']
    # Only pause a CLI provider when an actual provider invocation failed (executed_provider = provider).
    paused={
        r['executed_provider'] for r in db.execute(
            "SELECT executed_provider FROM jobs WHERE state='Paused' AND executed_provider IN ('agy','codex')"
        )
    }
    for row in db.execute("SELECT * FROM jobs WHERE state='Queued' ORDER BY id").fetchall():
        cfg=settings()
        if count>=cfg['daily_limit']: break
        k=row['kind']
        name=cfg['route'][k]
        if k not in cfg['enable'] or name in paused: continue
        i=row['id']
        req_prov=row.get('requested_provider') or row['provider']
        if req_prov!=name and not row.get('route_approved'):
            conflict_msg=(
                f'Route conflict: queued for {req_prov}, but Mac worker is configured for {name}. '
                f'Approve provider switch or change worker route.'
            )
            with db.transaction():
                db.execute("UPDATE jobs SET state='Paused',detail=%s WHERE id=%s AND state='Queued'",(conflict_msg,i))
            continue
        if SECRET_RE.search(row['source']):
            hold_msg='Possible secret. Dismiss and submit a sanitised copy.'
            with db.transaction():
                if db.execute("UPDATE jobs SET state='Paused',detail=%s WHERE id=%s AND state='Queued'",(hold_msg,i)).rowcount:
                    db.execute('INSERT INTO validation_holds(job,day,reason) VALUES(%s,%s,%s)',(i,day,hold_msg))
            continue
        with db.transaction():
            if not db.execute(
                "UPDATE jobs SET state='Running',provider=%s,executed_provider=%s WHERE id=%s AND state='Queued'",
                (name,name,i),
            ).rowcount:
                continue
            db.execute('INSERT INTO calls(job,day,provider) VALUES(%s,%s,%s)',(i,day,name))
        count+=1
        try:
            obj=validate(k,gen(name,instruction(k,row['source'])),row['source'])
            raw=json.dumps(obj,ensure_ascii=False)
        except Exception as e:
            msg=str(e)[:190] if type(e)==ValueError else 'Invalid result or CLI error. Check installation, login and limits.'
            with db.transaction(): db.execute("UPDATE jobs SET state='Paused',detail=%s WHERE id=%s",(msg,i))
            paused.add(name)
            continue
        with db.transaction():
            db.execute("UPDATE jobs SET result=%s,state='Draft' WHERE id=%s",(raw,i))
        try: export(dict(row,result=raw),cfg['render'])
        except Exception:
            with db.transaction(): db.execute("UPDATE jobs SET detail='Export or render failed. Draft saved. Run export again locally.' WHERE id=%s",(i,))
    return count

def tick(db):
    with open(BASE/'worker.lock','a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return
        if not database.exclusive(db): return
        try: return step(db)
        finally: database.unlock(db)
