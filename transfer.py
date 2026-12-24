"""Read an earlier journal or a JSON backup. Refuse merges and never change the input."""
import os, datetime, json, sys, sqlite3, contextlib
from pathlib import Path
from psycopg import sql
from psycopg.types.json import Jsonb
from database import TABLES,CONFIG,connect,exclusive,unlock

def backup(db):
    folder=CONFIG.parent/'backups'
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    with db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        data={t:db.execute('SELECT * FROM four_systems.'+t).fetchall() for t in TABLES}
    dest=folder/('journal-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.json')
    with open(os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as out:
        json.dump(data,out,indent=2,ensure_ascii=False)
    return dest

def read(path):
    if path.suffix.lower()=='.json':
        data=json.loads(path.read_text())
        core=set(TABLES[:9])
        if not isinstance(data,dict) or not (core<=set(data)<=set(TABLES)): raise ValueError('Invalid backup.')
        return {t:data.get(t,[]) for t in TABLES}
    with contextlib.closing(sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=ro',uri=True)) as old:
        old.row_factory=sqlite3.Row
        old.execute('PRAGMA trusted_schema=OFF')
        names={r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not set(TABLES[:5])<=names: raise ValueError('Not a Four Systems journal.')
        return {t:[dict(r) for r in old.execute('SELECT * FROM '+t)] if t in names else [] for t in TABLES}

def restore(db,data):
    if not exclusive(db): raise ValueError('The worker is busy. Stop it before importing.')
    try:
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(471933205)")
            for t in TABLES:
                if db.execute('SELECT 1 FROM '+t+' LIMIT 1').fetchone():
                    raise ValueError('Import needs an empty database. Nothing has been merged.')
            for t in TABLES:
                if not data[t]: continue
                cols=[f.name for f in db.execute('SELECT * FROM '+t+' LIMIT 0').description]
                if t=='calls' and 'id' not in data[t][0]: cols.remove('id')
                q=sql.SQL('INSERT INTO {} ({}) VALUES ({})').format(sql.Identifier(t),
                    sql.SQL(',').join(map(sql.Identifier,cols)),sql.SQL(',').join(sql.Placeholder() for _ in cols))
                values=[]
                for original in data[t]:
                    row=dict(original)
                    if t=='work':
                        row.setdefault('post_id','')
                        row.setdefault('source_job',None)
                    if t=='jobs':
                        row.setdefault('requested_provider',row.get('provider',''))
                        row.setdefault('executed_provider',row.get('provider','') if row.get('state') in ('Draft','Accepted','Running','Sample') else '')
                        row.setdefault('route_approved',0)
                    if t=='goals':
                        row.setdefault('priority',1)
                    if set(row)!=set(cols): raise ValueError('Unexpected fields in '+t)
                    if t=='jobs' and row['state'] in ('Running','Queued'):
                        row.update(state='Paused',detail='Imported job. Verify its source before retrying.')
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
