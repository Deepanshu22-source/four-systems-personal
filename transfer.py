"""Read an earlier journal or a JSON backup. Refuse merges and never change the input."""
import os, datetime, json, sys, sqlite3, contextlib
from pathlib import Path
from psycopg import sql
from psycopg.types.json import Jsonb
from database import TABLES,CONFIG,connect,exclusive,unlock,has_os_schema

CORE_TABLES=('cards','attempts','work','goals','reviews','jobs','calls','checks','ticks')
RESTORE_ORDER=(
    'sources','commands','jobs','cards','attempts','work','goals','reviews',
    'calls','validation_holds','checks','ticks','quizzes','quiz_attempts',
    'reel_metrics','study_sessions','practice_papers','schedule_slots','automation_rules',
)

def _json_safe(val):
    if isinstance(val,(datetime.datetime,datetime.date)):
        return val.isoformat()
    return val

def _active_tables(db):
    if has_os_schema(db):
        return TABLES
    return tuple(t for t in TABLES if t not in ('sources','commands','schedule_slots','automation_rules'))

def backup(db):
    folder=CONFIG.parent/'backups'
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    active=_active_tables(db)
    with db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        data={
            t:[{k:_json_safe(v) for k,v in dict(r).items()} for r in db.execute('SELECT * FROM four_systems.'+t).fetchall()]
            for t in active
        }
    dest=folder/('journal-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.json')
    with open(os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as out:
        json.dump(data,out,indent=2,ensure_ascii=False)
    return dest

def read(path):
    if path.suffix.lower()=='.json':
        data=json.loads(path.read_text())
        core=set(CORE_TABLES)
        if not isinstance(data,dict) or not (core<=set(data)<=set(TABLES)): raise ValueError('Invalid backup.')
        return {t:data.get(t,[]) for t in TABLES}
    with contextlib.closing(sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=ro',uri=True)) as old:
        old.row_factory=sqlite3.Row
        old.execute('PRAGMA trusted_schema=OFF')
        names={r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not set(CORE_TABLES[:5])<=names: raise ValueError('Not a Four Systems journal.')
        return {t:[dict(r) for r in old.execute('SELECT * FROM '+t)] if t in names else [] for t in TABLES}

def _apply_defaults(t, row, cols):
    if t=='work':
        row.setdefault('post_id','')
        row.setdefault('source_job',None)
        row.setdefault('command_id',None)
        row.setdefault('source_id',None)
        row.setdefault('published_at',None)
        row.setdefault('metrics_due_at',None)
        row.setdefault('meta',{})
    elif t=='jobs':
        row.setdefault('requested_provider',row.get('provider',''))
        row.setdefault('executed_provider',row.get('provider','') if row.get('state') in ('Draft','Accepted','Running','Sample') else '')
        row.setdefault('route_approved',0)
        row.setdefault('command_id',None)
        row.setdefault('source_id',None)
        row.setdefault('config_version','')
        row.setdefault('prompt_cache_key','')
        row.setdefault('lease_owner','')
        row.setdefault('lease_expires_at',None)
        row.setdefault('dispatch_uncertain',0)
    elif t=='goals':
        row.setdefault('priority',1)
        row.setdefault('goal_status','Completed' if row.get('done') else 'Planned')
        row.setdefault('first_action','')
        row.setdefault('estimated_minutes',None)
        row.setdefault('finish_condition','')
        row.setdefault('agenda_order',0)
    elif t=='cards':
        row.setdefault('course','')
        row.setdefault('week_label','')
        row.setdefault('lecture_title','')
        row.setdefault('source_id',None)
        row.setdefault('source_job',None)
        row.setdefault('hint','')
        row.setdefault('card_kind','recall')
        row.setdefault('miss_count',0)
        row.setdefault('last_misconception','')
    elif t=='quizzes':
        row.setdefault('course','')
        row.setdefault('source_id',None)
        row.setdefault('source_job',None)
    elif t=='attempts':
        row.setdefault('score_origin','self')
        row.setdefault('own_attempt','')
    elif t=='reviews':
        row.setdefault('period_start',None)
        row.setdefault('period_end',None)
        row.setdefault('origin','manual')
    elif t=='calls':
        row.setdefault('outcome','launched')
    return {c:row[c] for c in cols if c in row}

def restore(db,data):
    if not exclusive(db): raise ValueError('The worker is busy. Stop it before importing.')
    active=set(_active_tables(db))
    ordered=[t for t in RESTORE_ORDER if t in active]
    try:
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(471933205)")
            for t in ordered:
                if db.execute('SELECT 1 FROM '+t+' LIMIT 1').fetchone():
                    raise ValueError('Import needs an empty database. Nothing has been merged.')
            for t in ordered:
                if not data.get(t): continue
                cols=[f.name for f in db.execute('SELECT * FROM '+t+' LIMIT 0').description]
                if t=='calls' and 'id' not in data[t][0]: cols.remove('id')
                q=sql.SQL('INSERT INTO {} ({}) VALUES ({})').format(sql.Identifier(t),
                    sql.SQL(',').join(map(sql.Identifier,cols)),sql.SQL(',').join(sql.Placeholder() for _ in cols))
                values=[]
                for original in data[t]:
                    raw=dict(original)
                    row=_apply_defaults(t,raw,cols)
                    extra_keys=set(raw)-set(cols)
                    if set(row)!=set(cols) or extra_keys: raise ValueError('Unexpected fields in '+t)
                    if t=='jobs' and row['state'] in ('Running','Queued'):
                        row.update(state='Paused',detail='Imported job. Verify its source before retrying.',lease_owner='',lease_expires_at=None)
                    values.append(tuple(Jsonb(row[c]) if isinstance(row[c],(dict,list)) else row[c] for c in cols))
                with db.cursor() as cur: cur.executemany(q,values)
                if db.execute('SELECT count(*) AS n FROM '+t).fetchone()['n']!=len(values):
                    raise ValueError('Count mismatch for '+t)
                if 'id' in cols:
                    db.execute("SELECT setval(pg_get_serial_sequence(%s,'id'),(SELECT max(id) FROM "+t+"),true)",('four_systems.'+t,))
    finally: unlock(db)

if __name__=='__main__':
    if len(sys.argv)!=2: raise SystemExit('Usage: python3 transfer.py PATH_TO_BACKUP')
    import engine
    if engine.settings()['enable']: raise SystemExit('Run python3 manage.py off first.')
    data=read(Path(sys.argv[1]).expanduser())
    print('Rows to transfer:',{k:len(v) for k,v in data.items()})
    with connect() as db: restore(db,data)
    print('Import finished. Verify the journal and review all paused jobs.')
