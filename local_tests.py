"""Optional integration tests. Requires initdb and pg_ctl in PATH. Uses a new throwaway cluster."""
import secrets,os,tempfile,subprocess,socket,unittest
from pathlib import Path
import pg_checks,psycopg,setup_db,database,transfer

def run():
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        adminpw=secrets.token_urlsafe(32)
        pwfile=base/'pass'
        pwfile.write_text(adminpw+'\n')
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',0))
            port=probe.getsockname()[1]
        directory=str(base/'testdata')
        subprocess.run(['initdb','-U','postgres','-D',directory,'-A','scram-sha-256','--pwfile='+str(pwfile),'--no-locale','-E','UTF8'],check=True,stdout=subprocess.DEVNULL)
        pg=['pg_ctl','-D',directory]
        subprocess.run(pg+['-o',f"-c unix_socket_directories='' -h 127.0.0.1 -p {port}",'-l',str(base/'pg.log'),'start'],check=True)
        try:
            admin=dict(host='127.0.0.1',port=port,user='postgres',password=adminpw,dbname='postgres',sslmode='disable')
            with psycopg.connect(**admin) as owner:
                owner.execute('create role anon')
                owner.execute('create role authenticated')
            password=secrets.token_urlsafe(36)
            setup_db.provision(admin,password)
            pg_checks.PARAMS=dict(admin,user=database.ROLE,password=password)
            suite=unittest.defaultTestLoader.loadTestsFromModule(pg_checks)
            if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful(): raise SystemExit(1)
            with psycopg.connect(**admin) as owner:
                for role in ('anon','authenticated'):
                    if owner.execute("select has_schema_privilege(%s,'four_systems','usage')",(role,)).fetchone()[0]:
                        raise RuntimeError('Unexpected access')
            print('Private schema access checks passed.')
        finally:
            subprocess.run(pg+['-m','fast','stop'],check=True)

if __name__=='__main__': run()
