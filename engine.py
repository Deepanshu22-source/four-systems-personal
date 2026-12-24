"""A single local worker. No web scraping, stored passwords, or API clients."""
import datetime as dt, json, re, hashlib, fcntl, os, shutil, subprocess
from pathlib import Path
from contracts import rules,validate,display,instruction,example,format_pdf_pages
import providers,database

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

def init(db):
    for kind in rules: (BASE/'inbox'/kind).mkdir(exist_ok=True,parents=True)
    (BASE/'outbox').mkdir(exist_ok=True)

def put(db,kind,label,source,demo=False,key=None):
    if kind not in rules or not source.strip() or len(source)>24000:
        raise ValueError('Expected 1 to 24,000 characters')
    raw=('demo' if demo else 'live')+kind+(key or source.strip())
    fingerprint=hashlib.sha256(raw.encode()).hexdigest()
    result=''
    if demo: result=json.dumps(validate(kind,example(kind),source),ensure_ascii=False)
    db.execute('INSERT INTO jobs(kind,label,fingerprint,source,state,provider,result,created,demo) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (fingerprint) DO NOTHING',
           (kind,label,fingerprint,source,'Sample' if demo else 'Queued',
            'offline' if demo else settings()['route'][kind],result,dt.date.today().isoformat(),int(demo)))
    return db.execute('SELECT id FROM jobs WHERE fingerprint=%s',(fingerprint,)).fetchone()['id']

def queue(db,kind,text,label='Dashboard'):
    if kind=='review':
        from app import summary
        text=summary(db)+'\nAvailability and reflection\n'+text
    return put(db,kind,label,text)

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

def decide(db,i,action):
    from app import save
    row=db.execute('SELECT * FROM jobs WHERE id=%s FOR UPDATE',(i,)).fetchone()
    if not row: raise ValueError('Missing job')
    state=row['state']
    if action=='retry' and state=='Paused':
        db.execute("UPDATE jobs SET state='Queued',detail='' WHERE id=%s",(i,))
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
                       (dt.date.today().isoformat(),row['source'],display(obj)))
            for g in obj['goals']: save(db,dict(action='goal',title=g))
        else:
            save(db,dict(action=k,title=obj['title'],brief=row['source'],stage='Idea' if k=='build' else 'Script',
                 evidence='Draft in outbox/job-'+str(i)+'/draft.txt. No verified results yet.',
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
    now=dt.datetime.now()
    day=now.date().isoformat()
    with db.transaction():
        db.execute("UPDATE jobs SET state='Paused',detail='Interrupted worker. Check usage before retry.' WHERE state='Running'")
        scan(db)
        routine(db,now,cfg)
    count=db.execute('SELECT count(*) AS n FROM calls WHERE day=%s',(day,)).fetchone()['n']
    paused={r['provider'] for r in db.execute("SELECT provider FROM jobs WHERE state='Paused'")}
    for row in db.execute("SELECT * FROM jobs WHERE state='Queued' ORDER BY id").fetchall():
        cfg=settings()
        if count>=cfg['daily_limit']: break
        k=row['kind']
        name=cfg['route'][k]
        if k not in cfg['enable'] or name in paused: continue
        i=row['id']
        with db.transaction():
            if not db.execute("UPDATE jobs SET state='Running',provider=%s WHERE id=%s AND state='Queued'",(name,i)).rowcount: continue
            db.execute('INSERT INTO calls(job,day,provider) VALUES(%s,%s,%s)',(i,day,name))
        count+=1
        try:
            if re.search(r'(?i)(-----BEGIN [A-Z ]*PRIVATE KEY|sk-[a-z0-9_-]{22,}|(?:password|api_key|secret_access_key)\s*[:=]\s*\S+)',row['source']):
                raise ValueError('Possible secret. Dismiss and submit a sanitised copy.')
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
