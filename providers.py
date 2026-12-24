"""Only official installed CLI programs handle sign-in and inference."""
import json, os, re, shutil, subprocess, tempfile

def call(args, cwd, data=None, seconds=180):
    # Don't pass API keys, cloud project variables, or personal custom provider settings.
    env = {k:os.environ[k] for k in ('HOME','USER','LOGNAME','PATH','TMPDIR','LANG','LC_ALL','TERM','__CF_USER_TEXT_ENCODING') if k in os.environ}
    if not shutil.which(args[0]):
        raise ValueError(f'{args[0]} missing. Install the CLI and check PATH.')
    try:
        r = subprocess.run(args, input=data or '', capture_output=True, cwd=cwd,
                           env=env, text=True, timeout=seconds)
    except subprocess.TimeoutExpired:
        raise ValueError('Timed out. Check login and usage before retrying.')
    if r.returncode:
        raise ValueError(f'{args[0]} exited {r.returncode}. Check login, usage, network, and version. Retry manually.')
    return r

def status(name,folder):
    if name=='codex':
        result=call(['codex','login','status'],folder,seconds=20)
        s=(result.stdout+result.stderr).lower()
        if 'chatgpt' not in s or 'api key' in s or 'api_key' in s:
            raise ValueError('Codex ChatGPT sign-in not confirmed. Choose Sign in with ChatGPT.')
    elif name=='agy':
        call(['agy','login','--status'],folder,seconds=20)
    else:
        raise ValueError('Unknown provider')

def generate(name,prompt):
    with tempfile.TemporaryDirectory() as folder:
        status(name,folder)
        if name=='codex':
            args=['codex','exec','--ephemeral','--skip-git-repo-check','--ignore-user-config',
                  '--sandbox','read-only','-c','forced_login_method="chatgpt"',
                  '-c','web_search="disabled"','-']
            result=call(args,folder,prompt).stdout
        else:
            opts=json.dumps(dict(useG1Credits=False,toolPermission='strict'))
            args=['agy','--mode','plan','--sandbox','--settings',opts,'--disable-slash-commands',
                  '--output-format','json','-p',prompt]
            reply=json.loads(call(args,folder).stdout)
            if not isinstance(reply,dict) or reply.get('status')!='SUCCESS':
                raise ValueError('Antigravity did not succeed. Check personal login and limits.')
            result=reply.get('response')
    if not isinstance(result,str) or len(result)>50000:
        raise ValueError('Invalid response. Review before retry.')
    return json.loads(re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$','',result.strip()))
