"""H09: Offline local JSON reel analytics parser, preview planner, and rate helper."""
from datetime import datetime, timezone
import hashlib, json, re
from pathlib import Path

POST_ID_RE = re.compile(r'^[A-Za-z0-9._:/-]{1,120}$')
KNOWN_FIELDS = {'post_id', 'observed_at', 'views', 'saves'}
FORBIDDEN_HOME_DIRS = ('.config', '.ssh', '.aws', '.gnupg', '.gemini')


def validate_post_id(raw, allow_empty=False):
    if not isinstance(raw, str):
        raise ValueError('Invalid post identifier.')
    val = raw.strip()
    if not val and allow_empty:
        return ''
    if not POST_ID_RE.fullmatch(val):
        raise ValueError('Post ID must be 1–120 characters using letters, digits, ., _, :, / or -.')
    return val


def saves_per_1000(views, saves):
    """Return saves per 1,000 views, or None when views is zero."""
    if views < 0 or saves < 0:
        raise ValueError('Metrics cannot be negative.')
    if views == 0:
        return None
    return round(1000.0 * saves / views, 2)


def _parse_int(value, name):
    if isinstance(value, bool):
        raise ValueError(f'Invalid integer for {name}.')
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and value.strip().isascii() and value.strip().isdecimal():
        n = int(value.strip())
    else:
        raise ValueError(f'Expected a non-negative integer for {name}.')
    if not 0 <= n <= 10**15:
        raise ValueError(f'{name} out of range.')
    return n


def parse_observed_at(value):
    if not isinstance(value, str) or ':' not in value or len(value.strip()) < 13:
        raise ValueError('observed_at must be an ISO-8601 date and time (e.g. 2026-12-26T18:00:00+05:30).')
    raw = value.strip()
    if raw.endswith(('Z', 'z')):
        raw = raw[:-1] + '+00:00'
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.astimezone()
    utc_instant = dt.astimezone(timezone.utc).isoformat(timespec='microseconds')
    return dt, dt.isoformat(timespec='seconds'), utc_instant


def load_export_text(json_text='', file_path=''):
    text = (json_text or '').strip()
    path_raw = (file_path or '').strip()
    if path_raw:
        if '://' in path_raw:
            raise ValueError('Remote URLs are not allowed. Supply a local JSON export file.')
        p = Path(path_raw).expanduser().resolve(strict=True)
        home = Path.home().resolve()
        for hidden in FORBIDDEN_HOME_DIRS:
            blocked = (home / hidden).resolve()
            if p == blocked or blocked in p.parents:
                raise ValueError('Private configuration folders cannot be read.')
        if p.is_symlink() or not p.is_file() or p.suffix.lower() != '.json' or p.stat().st_size > 2_000_000:
            raise ValueError('Expected a regular .json file up to 2 MB.')
        text = p.read_text(encoding='utf-8').strip()
    if not text:
        raise ValueError('Paste a JSON export or provide a local .json file path.')
    return text


def parse_export(raw_text):
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError('Invalid JSON format in analytics export.') from exc

    if isinstance(payload, dict):
        for key in ('posts', 'reels', 'items'):
            if key in payload and isinstance(payload[key], list):
                entries = payload[key]
                break
        else:
            entries = [payload] if 'post_id' in payload else None
    elif isinstance(payload, list):
        entries = payload
    else:
        entries = None

    if not entries or not 1 <= len(entries) <= 100:
        raise ValueError('Provide 1 to 100 reel analytics records.')

    parsed = []
    for rec in entries:
        if not isinstance(rec, dict):
            raise ValueError('Each analytics entry must be a JSON object.')
        for req in ('post_id', 'observed_at', 'views', 'saves'):
            if req not in rec:
                raise ValueError(f'Missing required field: {req}')
        post_id = validate_post_id(rec['post_id'])
        dt, iso_str, utc_key = parse_observed_at(rec['observed_at'])
        views = _parse_int(rec['views'], 'views')
        saves = _parse_int(rec['saves'], 'saves')
        extra = {k: v for k, v in rec.items() if k not in KNOWN_FIELDS}
        encoded_extra = json.dumps(extra, ensure_ascii=False, sort_keys=True)
        if len(encoded_extra) > 16000:
            raise ValueError('Extra metrics object is too large.')
        parsed.append(dict(
            post_id=post_id,
            dt=dt,
            observed_at=iso_str,
            utc_key=utc_key,
            views=views,
            saves=saves,
            rate_per_1000=saves_per_1000(views, saves),
            extra=extra,
        ))
    return parsed


def plan_import(raw_text, reels, existing_snapshots):
    records = parse_export(raw_text)
    by_post = {r['post_id']: r for r in reels if r.get('kind') == 'create' and r.get('post_id')}

    existing_keys = set()
    latest_existing = {}
    for snap in existing_snapshots:
        pid = snap['post_id']
        dt, _, ukey = parse_observed_at(str(snap['observed_at']))
        existing_keys.add((pid, ukey))
        if pid not in latest_existing or dt > latest_existing[pid]:
            latest_existing[pid] = dt

    batch_keys = set()
    items = []
    latest_in_batch = {}
    for rec in records:
        pid = rec['post_id']
        if pid not in by_post:
            raise ValueError(f'Unknown post_id "{pid}". Assign this Stable post ID to a reel in Create first.')
        key = (pid, rec['utc_key'])
        if key in batch_keys or key in existing_keys:
            raise ValueError(f'Duplicate observation rejected for {pid} at {rec["observed_at"]}.')
        batch_keys.add(key)
        if pid not in latest_in_batch or rec['dt'] >= latest_in_batch[pid]['dt']:
            latest_in_batch[pid] = rec

    for rec in records:
        pid = rec['post_id']
        reel = by_post[pid]
        prior_dt = latest_existing.get(pid)
        is_newest = (latest_in_batch[pid] is rec) and (prior_dt is None or rec['dt'] >= prior_dt)
        items.append(dict(
            work_id=reel['id'],
            title=reel['title'],
            post_id=pid,
            observed_at=rec['observed_at'],
            old_views=reel.get('views', '') or 'unlogged',
            old_saves=reel.get('saves', '') or 'unlogged',
            views=rec['views'],
            saves=rec['saves'],
            rate_per_1000=rec['rate_per_1000'],
            extra=rec['extra'],
            updates_reel=is_newest,
        ))

    canonical = json.dumps(
        [dict(post_id=i['post_id'], observed_at=i['observed_at'], views=i['views'], saves=i['saves'], extra=i['extra']) for i in items],
        sort_keys=True,
        ensure_ascii=False,
    )
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    return dict(items=items, digest=digest)
