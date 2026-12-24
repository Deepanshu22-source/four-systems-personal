"""Run in a private Terminal to push encrypted secrets to Vercel without exposing passwords in chat."""
import getpass, json, secrets, shutil, subprocess, sys
from pathlib import Path
from database import CONFIG
import web_auth

ROOT = Path(__file__).resolve().parent


def run_vercel(args, check=True):
    return subprocess.run(['npx', '--yes', 'vercel', *args], cwd=str(ROOT), text=True, check=check)


def push_secret(key, value):
    res = subprocess.run(
        [
            'npx', '--yes', 'vercel', 'env', 'add', key,
            '--environment', 'production', '--type', 'secret', '--force', '--yes',
        ],
        cwd=str(ROOT),
        input=value,
        text=True,
        capture_output=True,
    )
    if res.returncode != 0:
        raise SystemExit(f'Failed to store {key}: {res.stderr.strip() or res.stdout.strip()}')
    print(f'  ✓ Stored encrypted production secret: {key}')


def main():
    if not sys.stdin.isatty():
        raise SystemExit('Run setup_vercel_env.py in a private interactive Terminal.')
    if not shutil.which('npx'):
        raise SystemExit('Node.js (npx) is required on PATH.')
    if not CONFIG.exists():
        raise SystemExit('No ~/.config/four-systems/postgres.json found. Run setup_db.py first.')
    if CONFIG.stat().st_mode & 0o077:
        raise SystemExit('Restrict postgres.json permissions with chmod 600 first.')

    cfg = json.loads(CONFIG.read_text(encoding='utf-8'))
    cert_pem = Path(cfg['certificate']).expanduser().resolve(strict=True).read_text(encoding='utf-8').strip()

    print('1. Checking Vercel CLI login...')
    who = subprocess.run(['npx', '--yes', 'vercel', 'whoami'], cwd=str(ROOT), capture_output=True, text=True)
    if who.returncode != 0:
        print('Signing in to Vercel (choose your personal account deepanshu22025@gmail.com)...')
        run_vercel(['login'], check=True)

    print('\n2. Choose the passphrase you will use to sign in on your phone & browser:')
    p1 = getpass.getpass('Owner web passphrase (10+ characters, hidden): ')
    p2 = getpass.getpass('Confirm owner web passphrase (hidden): ')
    if p1 != p2:
        raise SystemExit('Passphrases did not match. Cancelled.')
    auth_hash = web_auth.hash_password(p1)
    csrf_secret = secrets.token_urlsafe(36)

    print('\n3. Uploading encrypted secrets to Vercel (four-systems-personal)...')
    push_secret('FOUR_SYSTEMS_AUTH_HASH', auth_hash)
    push_secret('FOUR_SYSTEMS_CSRF_SECRET', csrf_secret)
    push_secret('FOUR_SYSTEMS_PG_HOST', cfg['host'])
    push_secret('FOUR_SYSTEMS_PG_REF', cfg['ref'])
    push_secret('FOUR_SYSTEMS_PG_PASSWORD', cfg['password'])
    push_secret('FOUR_SYSTEMS_PG_CA_CERT', cert_pem)

    print('\n4. Deploying authenticated Production build to Vercel...')
    run_vercel(['deploy', '--prod', '--yes'], check=True)
    print('\nDone! Open your Production URL printed above on your phone or laptop and sign in with your passphrase.')


if __name__ == '__main__':
    main()
