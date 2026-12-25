"""Single-user server connection. Credentials stay outside the source folder."""
import datetime, json, os, re
from pathlib import Path
import psycopg
from psycopg.rows import dict_row

CONFIG=Path.home()/'.config'/'four-systems'/'postgres.json'
TABLES=(
    'cards','attempts','work','goals','reviews','jobs','calls','checks','ticks',
    'validation_holds','quizzes','quiz_attempts','reel_metrics','study_sessions','practice_papers',
    'sources','commands','schedule_slots','automation_rules',
)
AUTH_TABLES=('web_sessions','login_attempts','web_state')
ROLE='four_systems_app'
REQUIRED_OS_COLUMNS={
    'sources':('id','fingerprint','course','week_label','lecture_title','source_kind','content','sections','version','created_at'),
    'commands':('id','idempotency_key','raw_input','parsed_plan','source_id','active_topic','state','summary','created_at','updated_at'),
    'schedule_slots':('id','command_id','work_id','source_id','slot_kind','title','starts_at','duration_minutes','status','created_at'),
    'automation_rules':('rule_key','title','trigger_desc','conditions','action_desc','destination','enabled','last_run_at','last_outcome'),
    'jobs':('command_id','source_id','config_version','prompt_cache_key','lease_owner','lease_expires_at','dispatch_uncertain','requested_provider','executed_provider','route_approved'),
    'calls':('outcome',),
    'cards':('course','week_label','lecture_title','source_id','source_job','hint','card_kind','miss_count','last_misconception'),
    'quizzes':('course','source_id','source_job'),
    'attempts':('score_origin','own_attempt'),
    'work':('post_id','source_job','command_id','source_id','published_at','metrics_due_at','meta'),
    'goals':('priority','goal_status','first_action','estimated_minutes','finish_condition','agenda_order'),
    'reviews':('period_start','period_end','origin'),
    'web_state':('key','payload','updated_at'),
}

def audit_schema(db):
    """Explicitly verify that all required Personal AI OS tables and columns exist."""
    present_tables=[]
    missing_tables=[]
    for t in TABLES+AUTH_TABLES:
        row=db.execute('SELECT to_regclass(%s) AS r',(f'four_systems.{t}',)).fetchone()
        if row and row['r']:
            present_tables.append(t)
        else:
            missing_tables.append(t)
    col_rows=db.execute(
        "SELECT table_name,column_name FROM information_schema.columns WHERE table_schema='four_systems'"
    ).fetchall()
    have_cols={(r['table_name'],r['column_name']) for r in col_rows}
    missing_columns=[]
    for t,cols in REQUIRED_OS_COLUMNS.items():
        for c in cols:
            if (t,c) not in have_cols:
                missing_columns.append(f'{t}.{c}')
    return dict(
        ready=(not missing_tables and not missing_columns),
        present_tables=present_tables,
        missing_tables=missing_tables,
        missing_columns=missing_columns,
    )

def is_cloud():
    return bool(os.environ.get('VERCEL') or os.environ.get('FOUR_SYSTEMS_CLOUD'))

def has_os_schema(db):
    if db is None:
        return False
    row=db.execute("SELECT to_regclass('four_systems.sources') AS r").fetchone()
    return bool(row and row['r'])

def assert_disposable_test_params(params):
    """Hard safety guard: automated tests must never connect to Supabase or production hosts."""
    if not isinstance(params,dict):
        raise RuntimeError('Test fixture requires explicit loopback connection parameters.')
    host=str(params.get('host') or '').strip().lower()
    if host!='127.0.0.1' or 'supabase' in host or 'pooler' in host:
        raise RuntimeError(f'Refusing to run automated tests against non-loopback host: {host!r}')
    env_host=os.environ.get('FOUR_SYSTEMS_PG_HOST','').strip().lower()
    if env_host and ('supabase' in env_host or 'pooler' in env_host or env_host!='127.0.0.1'):
        raise RuntimeError('Refusing to run automated tests while FOUR_SYSTEMS_PG_HOST points to a remote database.')

def iso_row(cursor):
    make=dict_row(cursor)
    def convert(values):
        return {k:v.isoformat() if isinstance(v,datetime.date) else v for k,v in make(values).items()}
    return convert

def remote(host,ref,certificate):
    if not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)*\.pooler\.supabase\.com',host):
        raise ValueError('Enter only the Session pooler hostname ending in .pooler.supabase.com')
    if not re.fullmatch('[a-z0-9]{10,40}',ref): raise ValueError('Check the project reference.')
    cert=Path(certificate).expanduser().resolve(strict=True)
    return dict(host=host,port=5432,dbname='postgres',sslmode='verify-full',
                sslrootcert=str(cert),connect_timeout=12,user=ROLE+'.'+ref)

def _cloud_ca_path():
    pem=os.environ.get('FOUR_SYSTEMS_PG_CA_CERT','').strip()
    if not pem:
        raise SystemExit('Missing FOUR_SYSTEMS_PG_CA_CERT environment variable.')
    normalized=pem.replace('\\n','\n')
    dest=Path(os.environ.get('TMPDIR','/tmp'))/'four-systems-supabase-ca.crt'
    if not dest.exists() or dest.read_text(encoding='utf-8')!=normalized:
        fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,'w',encoding='utf-8') as out:
            out.write(normalized)
    return dest

def connect():
    env_host=os.environ.get('FOUR_SYSTEMS_PG_HOST','').strip()
    if is_cloud() or env_host:
        ref=os.environ.get('FOUR_SYSTEMS_PG_REF','').strip()
        pw=os.environ.get('FOUR_SYSTEMS_PG_PASSWORD','').strip()
        if not (env_host and ref and pw):
            raise SystemExit('Missing FOUR_SYSTEMS_PG_HOST, FOUR_SYSTEMS_PG_REF or FOUR_SYSTEMS_PG_PASSWORD.')
        cert_file=os.environ.get('FOUR_SYSTEMS_PG_CERT_PATH','').strip() or str(_cloud_ca_path())
        return session(dict(**remote(env_host,ref,cert_file),password=pw))
    if not CONFIG.exists():
        raise SystemExit('No Supabase configuration. Run python3 setup_db.py first. See README.md.')
    if CONFIG.stat().st_mode & 0o077: raise SystemExit('Restrict postgres.json to the owner with chmod 600.')
    cfg=json.loads(CONFIG.read_text())
    return session(dict(**remote(cfg['host'],cfg['ref'],cfg['certificate']),password=cfg['password']))

def session(params):
    db=psycopg.connect(**params,autocommit=True,row_factory=iso_row,prepare_threshold=None)
    try:
        db.execute('SET search_path TO four_systems, pg_catalog')
        db.execute("SET statement_timeout TO '30s'")
        row=db.execute("SELECT current_user AS name, to_regclass('four_systems.cards') AS existing").fetchone()
        if row['name']!=ROLE or not row['existing']:
            raise RuntimeError('Expected the restricted app login and an initialised project.')
        return db
    except Exception:
        db.close()
        raise

def exclusive(db):
    return db.execute("SELECT pg_try_advisory_lock(471933204) AS acquired").fetchone()['acquired']

def unlock(db):
    db.execute("SELECT pg_advisory_unlock(471933204)")
