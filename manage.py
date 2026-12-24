"""Run in Terminal inside the project folder. See python3 manage.py --help."""
import argparse, json, os, sys, subprocess, plistlib, tempfile, shutil
from pathlib import Path
import app,engine,providers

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
    value=dict(Label=label,ProgramArguments=[sys.executable,str(root/'manage.py'),'run'],
               RunAtLoad=True,StartInterval=900,WorkingDirectory=str(root),
               EnvironmentVariables={'PATH':os.environ['PATH']},
               StandardErrorPath=str(root/'worker.log'))
    plist.parent.mkdir(parents=True,exist_ok=True)
    plist.write_bytes(plistlib.dumps(value))
    subprocess.run(['launchctl','bootstrap',domain,str(plist)],check=True)

def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('action',choices=['dbcheck','doctor','demo','enable','off','run','export','schedule','unschedule','backup','list','hash-password'])
    cli.add_argument('values',nargs='*')
    cli.add_argument('--limit',type=int,default=4)
    cli.add_argument('--antigravity-only',action='store_true',help='Route all jobs to the official agy CLI.')
    cli.add_argument('--weekly',action='store_true')
    cli.add_argument('--video',action='store_true')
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
        for tool in ['codex','agy','pdftotext','ffmpeg']:
            print(tool,shutil.which(tool) or 'missing')
        with tempfile.TemporaryDirectory() as folder:
            for provider in ['codex','agy']:
                try:
                    providers.status(provider,folder)
                    print(provider,'signed in. Check account and overage settings manually.')
                except Exception as e: print(provider,e)
        print('Settings',engine.settings())
        return
    if name in ('enable','off'):
        cur=engine.settings()
        cfg=cur if name=='enable' else {**engine.DEFAULT,'repo':cur['repo']}
        if name=='enable':
            if not args.confirmed or not args.values or any(x not in engine.rules for x in args.values) or not 0<=args.limit<=20:
                raise SystemExit('Read START_HERE.md. Specify modules, --limit 0 to 20, and --confirmed.')
            if args.antigravity_only: cfg['route']={k:'agy' for k in engine.rules}
            cfg.update(enable=args.values,daily_limit=args.limit,weekly=args.weekly,render=args.video)
        engine.save_settings(cfg)
        try:
            with app.connect() as db:
                with db.transaction():
                    engine.record_worker_heartbeat(db,cfg)
        except (Exception,SystemExit):
            pass
        print(cfg)
        return
    db=app.connect()
    if name=='run':
        print('Attempts today (or another worker is active):',engine.tick(db))
    if name=='list':
        for row in db.execute('SELECT id,kind,state,provider,detail FROM jobs'): print(*row.values())
    if name=='backup':
        from transfer import backup
        print(backup(db))
    if name=='dbcheck':
        from database import TABLES
        for t in TABLES:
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
