"""Run in Terminal inside the project folder. See python3 manage.py --help."""
import argparse, json, os, sys, subprocess, plistlib, tempfile, shutil
from pathlib import Path
import app, database, engine, providers, study_timer

root=engine.BASE
label='local.foursystems.supabase'
plist=Path.home()/'Library'/'LaunchAgents'/(label+'.plist')

def schedule(action):
    if sys.platform!='darwin': raise SystemExit('The optional background worker is for macOS.')
    domain='gui/'+str(os.getuid())
    if action=='unschedule':
        subprocess.run(['launchctl','bootout',domain+'/'+label],check=False)
        if plist.exists(): plist.unlink()
        return
    if plist.exists(): raise SystemExit('Already configured. Unschedule first to change the path.')
    interval=int(engine.settings().get('poll_interval',900))
    value=dict(Label=label,ProgramArguments=[sys.executable,str(root/'manage.py'),'run'],
               RunAtLoad=True,StartInterval=interval,WorkingDirectory=str(root),
               EnvironmentVariables={'PATH':os.environ['PATH']},
               StandardErrorPath=str(root/'worker.log'))
    plist.parent.mkdir(parents=True,exist_ok=True)
    plist.write_bytes(plistlib.dumps(value))
    subprocess.run(['launchctl','bootstrap',domain,str(plist)],check=True)

def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('action',choices=['dbcheck','doctor','demo','enable','off','pause','resume','run','export','schedule','unschedule','backup','list','hash-password','smoke-test'])
    cli.add_argument('values',nargs='*')
    cli.add_argument('--limit',type=int,default=4)
    cli.add_argument('--mode',choices=['local_only','antigravity_only','custom'],default='')
    cli.add_argument('--antigravity-only',action='store_true',help='Route all jobs to the official agy CLI.')
    cli.add_argument('--confirm-codex',action='store_true',help='Confirm personal ChatGPT sign-in and credit balance policy for Codex.')
    cli.add_argument('--weekly',action='store_true')
    cli.add_argument('--video',action='store_true')
    cli.add_argument('--execute',action='store_true',help='Execute smoke-test (otherwise dry-run only).')
    cli.add_argument('--confirmed',action='store_true',help='I verified personal logins, disabled overage and reviewed queued sources.')
    args=cli.parse_args()
    name=args.action
    if name=='hash-password':
        import getpass, web_auth
        if not sys.stdin.isatty(): raise SystemExit('Run hash-password in a private interactive terminal.')
        p1=getpass.getpass('Choose owner web passphrase (10+ characters, hidden): ')
        p2=getpass.getpass('Confirm passphrase (hidden): ')
        if p1!=p2: raise SystemExit('Passphrases did not match.')
        print('FOUR_SYSTEMS_AUTH_HASH='+web_auth.hash_password(p1))
        return
    if name in ['schedule','unschedule']: return schedule(name)
    if name=='doctor':
        for tool in ['codex','agy','pdftotext','ffmpeg','tesseract','manim']:
            print(tool,shutil.which(tool) or 'missing (optional)' if tool in ('codex','tesseract','manim') else (shutil.which(tool) or 'missing'))
        with tempfile.TemporaryDirectory() as folder:
            for provider in ['codex','agy']:
                try:
                    providers.status(provider,folder)
                    print(provider,'signed in. Check account and overage=Never settings manually.')
                except Exception as e: print(provider,e)
        print('Settings',engine.settings())
        return
    if name in ('enable','off','pause','resume'):
        cur=engine.settings()
        if name=='off':
            cfg={**engine.DEFAULT,'repo':cur['repo'],'trusted_test_cmd':cur.get('trusted_test_cmd','')}
        elif name in ('pause','resume'):
            cfg={**cur,'paused':(name=='pause')}
        else:
            if not args.confirmed or not args.values or any(x not in engine.rules for x in args.values) or not 0<=args.limit<=20:
                raise SystemExit('Read START_HERE.md. Specify modules, --limit 0 to 20, and --confirmed.')
            chosen_mode=args.mode or ('antigravity_only' if args.antigravity_only else 'custom')
            cfg={**cur}
            cfg['mode']=chosen_mode
            cfg['paused']=False
            cfg['overage_confirmed']=True
            if chosen_mode=='antigravity_only' or args.antigravity_only:
                cfg['route']={k:'agy' for k in engine.rules}
            elif any(cfg['route'].get(m)=='codex' for m in args.values):
                if not args.confirm_codex:
                    raise SystemExit('Pass --confirm-codex after verifying ChatGPT Plus login and credit reload=Off, or pass --antigravity-only.')
                cfg['codex_confirmed']=True
            cfg.update(enable=args.values,daily_limit=args.limit,weekly=args.weekly,render=args.video)
        saved=engine.save_settings(cfg)
        try:
            with app.connect() as db:
                with db.transaction():
                    engine.record_worker_heartbeat(db,saved)
        except (Exception,SystemExit):
            pass
        print(saved)
        return
    import psycopg
    try:
        db=app.connect()
    except psycopg.OperationalError:
        if name=='run':
            print(f"[{study_timer.format_ist(study_timer.now_ist())}] Network offline on wake — queued work preserved for next poll.")
            return
        raise
    if name=='smoke-test':
        cfg=engine.settings()
        sample=(root/'examples'/'study.txt').read_text().strip()
        today=study_timer.today_ist()
        used=db.execute('SELECT count(*) AS n FROM calls WHERE day=%s',(today,)).fetchone()['n']
        dest_prov=cfg['route']['study']
        print('=== Owner Single-Job Smoke Test ===')
        print(f"Mode: {cfg['mode']} | Paused: {cfg['paused']} | Provider destination: {dest_prov}")
        print(f"Launches today (IST {today}): {used} / {cfg['daily_limit']} | Payload size: {len(sample)} chars (examples/study.txt)")
        if not args.execute:
            print('Dry-run only (0 jobs queued, 0 model launches). Re-run with --execute --confirmed to dispatch 1 harmless study job.')
        else:
            if not args.confirmed:
                raise SystemExit('Pass --execute --confirmed after checking agy usage and overage=Never.')
            with db.transaction():
                jid=engine.queue(db,'study',sample,label='Owner smoke-test')
            print(f'Queued Job #{jid}. Running 1 worker step...')
            print('Launches today after step:',engine.tick(db))
        db.close()
        return
    if name=='run':
        print('Attempts today (or another worker is active):',engine.tick(db))
    if name=='list':
        for row in db.execute('SELECT id,kind,state,requested_provider,executed_provider,detail FROM jobs ORDER BY id DESC'): print(*row.values())
    if name=='backup':
        from transfer import backup
        print(backup(db))
    if name=='dbcheck':
        from transfer import _active_tables
        for t in _active_tables(db):
            print(t,db.execute('SELECT count(*) AS n FROM four_systems.'+t).fetchone()['n'])
        print('Restricted login verified. Database ready.')
    if name=='demo':
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock_shared(471933205)")
            for k in engine.rules:
                i=engine.put(db,k,'Example without live AI',(root/'examples'/(k+'.txt')).read_text(),True)
                engine.export(db.execute('SELECT * FROM jobs WHERE id=%s',(i,)).fetchone(),args.video)
        print('Sample results are in outbox and the Jobs tab.')
    if name=='export':
        row=db.execute('SELECT * FROM jobs WHERE id=%s AND result!=""',(int(args.values[0]),)).fetchone()
        if not row: raise SystemExit('No draft with this ID.')
        engine.export(row,args.video)
        with db.transaction(): db.execute("UPDATE jobs SET detail='' WHERE id=%s",(row['id'],))
    db.close()
if __name__=='__main__': main()
