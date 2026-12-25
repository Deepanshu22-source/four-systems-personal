"""Run interactively from a private terminal. Never share the admin password in chat."""
import getpass, os, secrets, json, sys
from pathlib import Path
import psycopg
from psycopg import sql
from database import CONFIG, ROLE,remote,session

MIGRATIONS=Path(__file__).parent/'supabase/migrations'

def migration_files():
    return sorted(MIGRATIONS.glob('[0-9][0-9][0-9]_*.sql'))

def provision(admin,password):
    # Store a SCRAM verifier on the server. The program never writes the admin login.
    with psycopg.connect(**admin) as db:
        if db.execute("SELECT 1 FROM pg_roles WHERE rolname=%s",(ROLE,)).fetchone() or db.execute(
            "SELECT 1 FROM pg_namespace WHERE nspname='four_systems'").fetchone():
            raise ValueError('Existing installation. Stopped without changing its role or schema.')
        verifier=db.pgconn.encrypt_password(password.encode(),ROLE.encode(),b'scram-sha-256').decode()
        db.execute(sql.SQL("CREATE ROLE four_systems_app LOGIN PASSWORD {}").format(sql.Literal(verifier)))
        for path in migration_files():
            db.execute(path.read_text(),prepare=False)

def migrate(admin):
    """Apply new numbered migrations on an already initialised project."""
    checks={
        '001_personal.sql':'four_systems.cards',
        '002_mcq_quizzes.sql':'four_systems.quizzes',
        '003_reel_analytics.sql':'four_systems.reel_metrics',
        '004_study_timer.sql':'four_systems.study_sessions',
        '005_practice_papers.sql':'four_systems.practice_papers',
        '006_web_auth.sql':'four_systems.web_sessions',
        '007_audit_hardening.sql':'four_systems.validation_holds',
        '008_personal_os.sql':'four_systems.sources',
    }
    applied=[]
    with psycopg.connect(**admin) as db:
        with db.transaction():
            if not db.execute("SELECT 1 FROM pg_namespace WHERE nspname='four_systems'").fetchone():
                raise ValueError('Project is not initialised yet. Run python3 setup_db.py without --migrate.')
            for path in migration_files():
                marker=checks.get(path.name)
                if marker and db.execute('SELECT to_regclass(%s)',(marker,)).fetchone()[0]:
                    continue
                db.execute(path.read_text(),prepare=False)
                applied.append(path.name)
    return applied

def main():
    if not sys.stdin.isatty(): raise SystemExit('Use a private interactive terminal.')
    if '--migrate' in sys.argv[1:]:
        if not CONFIG.exists(): raise SystemExit('No configuration found. Run python3 setup_db.py first.')
        cfg=json.loads(CONFIG.read_text())
        params=remote(cfg['host'],cfg['ref'],cfg['certificate'])
        applied=migrate(dict(params,user='postgres.'+cfg['ref'],password=getpass.getpass('Database admin password (hidden): ')))
        print('Applied migrations:', ', '.join(applied) if applied else 'None needed (already up to date).')
        return
    if CONFIG.exists(): raise SystemExit('Configuration exists. Use python3 manage.py dbcheck or python3 setup_db.py --migrate.')
    ref=input('Project reference (part after postgres. in the pooler username): ').strip()
    host=input('Session pooler host only, without port: ').strip()
    cert=input('Path to the downloaded Supabase root certificate: ').strip().strip("'").strip('"')
    params=remote(host,ref,cert)
    config=dict(ref=ref,host=host,certificate=params['sslrootcert'],password=secrets.token_urlsafe(36))
    print('This will create one login and the private four_systems schema in',ref)
    if input('Type the same project reference to continue: ').strip()!=ref: raise SystemExit('Cancelled.')
    CONFIG.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    os.chmod(CONFIG.parent,0o700)
    # Preserve the new app credential if the server commits but network confirmation fails.
    pending=CONFIG.with_suffix('.pending')
    with open(os.open(pending,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as f:
        json.dump(config,f)
    try:
        provision(dict(params,user='postgres.'+ref,password=getpass.getpass('Database admin password (hidden): ')),config['password'])
    except (psycopg.Error,ValueError) as err:
        raise SystemExit('Setup stopped ('+type(err).__name__+'). Check the recovery section in README.md. No automatic retry.')
    pending.rename(CONFIG)
    try:
        session(dict(params,password=config['password'])).close()
    except psycopg.Error:
        raise SystemExit('Schema created. Wait for the new pooler login, then run python3 manage.py dbcheck.')
    print('Connected with the restricted login. You can now run the demo or import your previous journal.')

if __name__=='__main__': main()
