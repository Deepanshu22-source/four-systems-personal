"""H05: Strictly read-only local Git change summary and selected excerpt builder."""
import fnmatch, os, re, subprocess
from pathlib import Path

EXCLUDED_DIRS = {
    '.git', '.venv', 'venv', 'node_modules', '__pycache__', '.next',
    'dist', 'build', 'coverage', '.pytest_cache', '.mypy_cache',
    '.config', 'inbox', 'outbox', '.ssh', '.aws', '.gemini',
}
EXCLUDED_PATTERNS = (
    '.env', '.env.*', '*.env', 'settings.json', 'settings.tmp',
    'postgres.json', '*.pending', 'backup*.json', '*.pem', '*.key',
    '*.crt', '*.cer', '*.p12', '*.pfx', '*secret*', '*credential*',
    '.npmrc', '.pypirc', '.netrc', '*.pyc', '*.pyo', '*.sqlite*',
    '*.db', '*.log', '*.lock', 'package-lock.json', 'pnpm-lock.yaml',
    'yarn.lock', 'poetry.lock', 'uv.lock', 'Cargo.lock',
    '*.mp4', '*.png', '*.jpg', '*.jpeg', '*.gif', '*.webp', '*.pdf',
    '*.zip', '*.tar*', '*.whl', '*.dylib', '*.so',
)
FORBIDDEN_HOME_DIRS = ('.config', '.ssh', '.aws', '.gnupg', '.gemini')
SECRET_RE = re.compile(
    r'(?i)(-----BEGIN [A-Z ]*PRIVATE KEY|sk-[a-z0-9_-]{22,}|(?:password|api_key|secret_access_key)\s*[:=]\s*\S+)'
)


def is_excluded_path(rel_path):
    if not isinstance(rel_path, str):
        return True
    clean = rel_path.strip().replace('\\', '/').lstrip('/')
    if not clean:
        return True
    parts = clean.split('/')
    if any(p in ('', '.', '..') or p.casefold() in EXCLUDED_DIRS for p in parts):
        return True
    name = parts[-1].casefold()
    return any(fnmatch.fnmatch(name, pat) for pat in EXCLUDED_PATTERNS)


def _git_read(cwd, args):
    env = {k: os.environ[k] for k in ('HOME', 'USER', 'LOGNAME', 'PATH', 'TMPDIR', 'LANG', 'LC_ALL') if k in os.environ}
    env['GIT_OPTIONAL_LOCKS'] = '0'
    env['GIT_TERMINAL_PROMPT'] = '0'
    cmd = ['git', '--no-optional-locks', '-C', str(cwd), '-c', 'core.fsmonitor=false', '-c', 'core.quotepath=false', *args]
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=15)


def validate_repo(raw_path):
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError('Choose a local Git repository folder.')
    candidate = Path(raw_path.strip()).expanduser().resolve(strict=True)
    if not candidate.is_dir():
        raise ValueError('Repository path must be an existing directory.')
    home = Path.home().resolve()
    for hidden in FORBIDDEN_HOME_DIRS:
        blocked = (home / hidden).resolve()
        if candidate == blocked or blocked in candidate.parents:
            raise ValueError('Private configuration directories cannot be selected.')
    res = _git_read(candidate, ['rev-parse', '--show-toplevel'])
    if res.returncode or not res.stdout.strip():
        raise ValueError('Selected folder is not a local Git repository.')
    root = Path(res.stdout.strip()).resolve(strict=True)
    for hidden in FORBIDDEN_HOME_DIRS:
        blocked = (home / hidden).resolve()
        if root == blocked or blocked in root.parents:
            raise ValueError('Private configuration directories cannot be selected.')
    return root


def _status_label(xy):
    if xy == '??':
        return 'Untracked'
    chars = set(xy.strip())
    if 'D' in chars:
        return 'Deleted'
    if 'R' in chars:
        return 'Renamed'
    if 'A' in chars:
        return 'Added'
    return 'Modified'


def summarize_repo(raw_path):
    root = validate_repo(raw_path)
    br = _git_read(root, ['symbolic-ref', '--short', 'HEAD'])
    branch = br.stdout.strip() if br.returncode == 0 and br.stdout.strip() else 'HEAD (detached)'
    has_head = _git_read(root, ['rev-parse', '--verify', 'HEAD']).returncode == 0

    porcelain = _git_read(root, ['status', '--porcelain=v1', '-uall', '-z'])
    if porcelain.returncode:
        raise ValueError('Unable to read Git status.')
    tokens = porcelain.stdout.split('\0')
    statuses = {}
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if len(entry) < 4:
            continue
        xy, path = entry[:2], entry[3:]
        if 'R' in xy or 'C' in xy:
            idx += 1  # Skip original path token in -z mode.
        statuses[path] = _status_label(xy)

    counts = {}
    binaries = set()
    diff_cmds = [['diff', '--numstat', 'HEAD']] if has_head else [['diff', '--numstat'], ['diff', '--cached', '--numstat']]
    for dcmd in diff_cmds:
        numstat = _git_read(root, dcmd)
        if numstat.returncode:
            continue
        for line in numstat.stdout.splitlines():
            parts = line.split('\t', 2)
            if len(parts) != 3:
                continue
            add_s, del_s, path = parts
            if add_s == '-' or del_s == '-':
                binaries.add(path)
                continue
            prev_a, prev_d = counts.get(path, (0, 0))
            counts[path] = (prev_a + int(add_s), prev_d + int(del_s))

    files = []
    excluded = []
    for path in sorted(statuses):
        if is_excluded_path(path) or path in binaries:
            excluded.append(path)
            continue
        status = statuses[path]
        if status == 'Untracked':
            target = (root / path).resolve()
            if root not in target.parents or target.is_symlink() or not target.is_file() or target.stat().st_size > 200000:
                excluded.append(path)
                continue
            raw = target.read_bytes()
            if b'\x00' in raw:
                excluded.append(path)
                continue
            try:
                text = raw.decode('utf-8')
            except UnicodeDecodeError:
                excluded.append(path)
                continue
            added, deleted = len(text.splitlines()), 0
        else:
            added, deleted = counts.get(path, (0, 0))
        files.append(dict(path=path, status=status, added=added, deleted=deleted))

    return dict(root=str(root), name=root.name, branch=branch, has_head=has_head, files=files, excluded=excluded)


def extract_excerpts(raw_path, selected_paths, max_chars=18000):
    if isinstance(selected_paths, str):
        selected_paths = [selected_paths]
    chosen = []
    for p in selected_paths or ():
        if isinstance(p, str) and p.strip() and p.strip() not in chosen:
            chosen.append(p.strip())
    if not chosen:
        raise ValueError('Select at least one file excerpt before previewing or queueing.')

    summary = summarize_repo(raw_path)
    root = Path(summary['root'])
    allowed = {f['path']: f for f in summary['files']}
    blocks = []
    for path in chosen:
        if is_excluded_path(path) or path not in allowed:
            raise ValueError(f'File cannot be included: {path}')
        meta = allowed[path]
        if meta['status'] == 'Untracked':
            lines = (root / path).read_text(encoding='utf-8').splitlines()
            body = '\n'.join(['--- /dev/null', f'+++ b/{path}', f'@@ -0,0 +1,{len(lines)} @@'] + ['+' + l for l in lines])
        elif summary['has_head']:
            body = _git_read(root, ['diff', '--unified=3', 'HEAD', '--', path]).stdout.strip()
        else:
            unstaged = _git_read(root, ['diff', '--unified=3', '--', path]).stdout.strip()
            staged = _git_read(root, ['diff', '--cached', '--unified=3', '--', path]).stdout.strip()
            body = '\n'.join(x for x in (staged, unstaged) if x)
        if len(body) > 6000:
            body = body[:6000] + '\n... [excerpt truncated at 6,000 characters]'
        if SECRET_RE.search(body):
            raise ValueError(f'Possible secret in {path}. Sanitise before queueing.')
        blocks.append(f'### {path} ({meta["status"]}: +{meta["added"]} / -{meta["deleted"]})\n{body}')

    combined = '\n\n'.join(blocks)
    if len(combined) > max_chars:
        raise ValueError('Selected excerpts exceed size limit. Select fewer files.')
    return dict(summary=summary, selected=[allowed[p] for p in chosen], excerpts=combined)


def build_git_job_source(brief, raw_path, selected_paths):
    clean_brief = (brief or '').strip()
    if not clean_brief:
        raise ValueError('Describe the feature goal or review focus before queueing.')
    bundle = extract_excerpts(raw_path, selected_paths)
    info = bundle['summary']
    header = [
        f"Repository: {info['name']} (branch: {info['branch']})",
        'Selected changed files:',
        *[f"- {f['path']} ({f['status']}: +{f['added']} / -{f['deleted']})" for f in bundle['selected']],
        '',
        'Feature brief / review request:',
        clean_brief,
        '',
        'Selected read-only Git excerpts:',
        bundle['excerpts'],
    ]
    source = '\n'.join(header)
    if len(source) > 24000:
        raise ValueError('Combined brief and excerpts exceed 24,000 characters. Select fewer excerpts.')
    return source


ALLOWED_TEST_RUNNERS = ('pytest', 'python', 'python3', 'unittest', 'npm', 'pnpm', 'cargo', 'go')
FORBIDDEN_SHELL_CHARS = set(';|&$`><\n\r')
REDACT_OUT_RE = re.compile(r'(?i)(password|secret|token|api_key)\s*[:=]\s*\S+')


def validate_fixed_test_command(cmd_str):
    """Validate an owner-configured fixed test command (shell=False, no shell operators, allowlisted runner)."""
    import shlex
    raw = str(cmd_str or '').strip()
    if not raw:
        raise ValueError('Trusted local test command is disabled. Configure a fixed command first.')
    if any(ch in FORBIDDEN_SHELL_CHARS for ch in raw):
        raise ValueError('Shell operators (;, |, &, $, `, >, <) are not permitted in the fixed test command.')
    argv = shlex.split(raw)
    if not argv:
        raise ValueError('Empty test command.')
    exe_name = Path(argv[0]).name.lower()
    if not (exe_name in ALLOWED_TEST_RUNNERS or exe_name.startswith('python3.') or exe_name == 'pytest'):
        raise ValueError(f'Test runner "{exe_name}" is not in the safe local runner allowlist ({", ".join(ALLOWED_TEST_RUNNERS)}).')
    if any(flag in argv for flag in ('-c', '--command', 'eval', 'exec')):
        raise ValueError('Inline code execution flags (-c / eval) are not allowed in fixed test commands.')
    return argv


def run_fixed_repo_tests(repo_path, cmd_str, timeout_sec=60):
    """Execute the owner-configured fixed test command (never model-derived) in a scrubbed environment."""
    import time
    root = validate_repo(repo_path)
    argv = validate_fixed_test_command(cmd_str)
    head_proc = _git_read(root, ['rev-parse', '--short', 'HEAD'])
    commit_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else 'uncommitted'
    clean_env = {
        k: os.environ[k]
        for k in ('HOME', 'USER', 'LOGNAME', 'PATH', 'TMPDIR', 'LANG', 'LC_ALL')
        if k in os.environ
    }
    clean_env['PYTHONDONTWRITEBYTECODE'] = '1'
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(root),
            env=clean_env,
            text=True,
            capture_output=True,
            timeout=timeout_sec,
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        combined = ((proc.stdout or '') + '\n' + (proc.stderr or '')).strip()
        sanitised = REDACT_OUT_RE.sub(r'\1=[REDACTED]', combined)[-1800:]
        return dict(
            ok=(proc.returncode == 0),
            exit_code=proc.returncode,
            commit=commit_sha,
            duration_ms=elapsed_ms,
            command=' '.join(argv),
            summary=sanitised or ('Tests passed with no output.' if proc.returncode == 0 else 'Test command exited with no output.'),
        )
    except subprocess.TimeoutExpired:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return dict(
            ok=False,
            exit_code=124,
            commit=commit_sha,
            duration_ms=elapsed_ms,
            command=' '.join(argv),
            summary=f'Timed out after {timeout_sec}s.',
        )
