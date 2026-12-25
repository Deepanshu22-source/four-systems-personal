"""H09/H10: Local JSON & CSV reel analytics parser, conflict comparison planner, and rate/window helpers."""
import csv
from datetime import datetime, timedelta, timezone
import hashlib, io, json, re
from pathlib import Path
import study_timer

POST_ID_RE = re.compile(r'^[A-Za-z0-9._:/-]{1,120}$')
KNOWN_FIELDS = {'post_id', 'observed_at', 'views', 'saves'}
FORBIDDEN_HOME_DIRS = ('.config', '.ssh', '.aws', '.gnupg', '.gemini')
MAX_CLOCK_SKEW = timedelta(minutes=10)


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


def rate_per_1000(views, numerator):
    """Generic per-1,000-views helper (returns None when views == 0 or numerator is None)."""
    if numerator is None or numerator == '':
        return None
    n = _parse_int(numerator, 'metric')
    if views < 0:
        raise ValueError('Views cannot be negative.')
    if views == 0:
        return None
    return round(1000.0 * n / views, 2)


def snapshot_rates(views, saves, extra=None):
    """Compute saves/1k, share rate/1k, and follow conversion/1k locally, separating 0 views vs unknown."""
    extra = extra or {}
    return dict(
        saves_per_1000=saves_per_1000(views, saves),
        shares_per_1000=rate_per_1000(views, extra.get('shares')) if 'shares' in extra else None,
        follows_per_1000=rate_per_1000(views, extra.get('follows')) if 'follows' in extra else None,
        has_shares=('shares' in extra),
        has_follows=('follows' in extra),
        window=str(extra.get('window') or extra.get('age_window') or 'unlabelled'),
    )


def summarize_windows(snapshots, now=None):
    """Compare non-quarantined observations by similar post-age window with explicit sample size and 1 next experiment."""
    valid = [s for s in (snapshots or ()) if not is_future_observation(s['observed_at'], now=now)]
    by_win = {}
    for s in valid:
        extra = s.get('extra') or {}
        win = str(extra.get('window') or extra.get('age_window') or 'general')
        b = by_win.setdefault(win, dict(window=win, sample_size=0, non_zero=0, total_views=0, total_saves=0, total_shares=0, has_shares=False))
        v = int(s['views'])
        sv = int(s['saves'])
        b['sample_size'] += 1
        b['total_views'] += v
        b['total_saves'] += sv
        if v > 0:
            b['non_zero'] += 1
        if 'shares' in extra and str(extra['shares']).strip().isdecimal():
            b['total_shares'] += int(extra['shares'])
            b['has_shares'] = True
    rows = []
    for win, b in sorted(by_win.items()):
        rows.append(dict(
            window=win,
            sample_size=b['sample_size'],
            saves_per_1000=saves_per_1000(b['total_views'], b['total_saves']),
            shares_per_1000=saves_per_1000(b['total_views'], b['total_shares']) if b['has_shares'] else None,
            total_views=b['total_views'],
            total_saves=b['total_saves'],
        ))
    experiment = (
        'Log at least two reels at a consistent 48h window before comparing hooks (avoid causal conclusions from n<3).'
        if sum(r['sample_size'] for r in rows) < 3
        else 'Test one variable next (opening 3-second hook question vs visual diagram first) while keeping 30s Roman Hinglish length constant.'
    )
    return dict(windows=rows, total_valid=len(valid), next_experiment=experiment)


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
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=study_timer.IST)
        utc_instant = dt.astimezone(timezone.utc).isoformat(timespec='microseconds')
        return dt, dt.astimezone(study_timer.IST).isoformat(timespec='seconds'), utc_instant
    if not isinstance(value, str) or ':' not in value or len(value.strip()) < 13:
        raise ValueError('observed_at must be an ISO-8601 date and time (e.g. 2026-12-24T18:00:00+05:30).')
    raw = value.strip()
    if raw.endswith(('Z', 'z')):
        raw = raw[:-1] + '+00:00'
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=study_timer.IST)
    utc_instant = dt.astimezone(timezone.utc).isoformat(timespec='microseconds')
    return dt, dt.isoformat(timespec='seconds'), utc_instant


def is_future_observation(observed_at, now=None):
    ref_now = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    dt, _, _ = parse_observed_at(observed_at)
    return dt > ref_now + MAX_CLOCK_SKEW


def effective_work_items(work_rows, snapshots, now=None):
    """Tie each reel's displayed/weekly metrics to its newest verified non-future snapshot."""
    ref_now = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    cutoff = ref_now + MAX_CLOCK_SKEW
    by_work = {}
    by_post = {}
    for snap in snapshots or ():
        dt, _, _ = parse_observed_at(snap['observed_at'])
        entry = (dt, snap)
        if snap.get('work_id') is not None:
            by_work.setdefault(snap['work_id'], []).append(entry)
        if snap.get('post_id'):
            by_post.setdefault(snap['post_id'], []).append(entry)

    resolved = []
    for w in work_rows or ():
        item = dict(w)
        if item.get('kind') != 'create':
            resolved.append(item)
            continue
        snaps = by_work.get(item.get('id')) or by_post.get(item.get('post_id') or '') or []
        if not snaps:
            item['quarantined_metrics'] = False
            resolved.append(item)
            continue
        valid = [(dt, s) for dt, s in snaps if dt <= cutoff]
        quarantined = [(dt, s) for dt, s in snaps if dt > cutoff]
        if valid:
            _, newest = max(valid, key=lambda pair: (pair[0], int(pair[1].get('id') or 0)))
            item['views'] = str(newest['views'])
            item['saves'] = str(newest['saves'])
            item['quarantined_metrics'] = bool(quarantined)
        else:
            item['views'] = ''
            item['saves'] = ''
            item['quarantined_metrics'] = True
        resolved.append(item)
    return resolved


def load_export_text(json_text='', file_path=''):
    text = (json_text or '').strip()
    path_raw = (file_path or '').strip()
    if path_raw:
        if '://' in path_raw:
            raise ValueError('Remote URLs are not allowed. Supply a local JSON or CSV export file.')
        p = Path(path_raw).expanduser().resolve(strict=True)
        home = Path.home().resolve()
        for hidden in FORBIDDEN_HOME_DIRS:
            blocked = (home / hidden).resolve()
            if p == blocked or blocked in p.parents:
                raise ValueError('Private configuration folders cannot be read.')
        if p.is_symlink() or not p.is_file() or p.suffix.lower() not in ('.json', '.csv') or p.stat().st_size > 2_000_000:
            raise ValueError('Expected a regular .json or .csv file up to 2 MB.')
        text = p.read_text(encoding='utf-8').strip()
    if not text:
        raise ValueError('Paste a JSON/CSV export or provide a local .json/.csv file path.')
    return text


def _parse_csv_entries(raw_text):
    reader = csv.DictReader(io.StringIO(raw_text))
    if not reader.fieldnames or not {'post_id', 'observed_at', 'views', 'saves'} <= set(f.strip() for f in reader.fieldnames if f):
        raise ValueError('Invalid JSON or CSV format in analytics export (CSV requires post_id, observed_at, views, saves columns).')
    entries = []
    for row in reader:
        cleaned = {}
        for k, v in row.items():
            if not k:
                continue
            ck = k.strip()
            cv = (v or '').strip()
            if cv == '':
                continue
            if ck not in ('post_id', 'observed_at', 'window', 'age_window') and cv.isascii() and cv.isdecimal():
                cleaned[ck] = int(cv)
            else:
                cleaned[ck] = cv
        if cleaned:
            entries.append(cleaned)
    return entries


def parse_export(raw_text):
    stripped = (raw_text or '').strip()
    if not stripped:
        raise ValueError('Paste a JSON or CSV export.')
    if stripped[0] in ('{', '['):
        try:
            payload = json.loads(stripped)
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
    else:
        entries = _parse_csv_entries(stripped)

    if not entries or not 1 <= len(entries) <= 100:
        raise ValueError('Provide 1 to 100 reel analytics records.')

    parsed = []
    for rec in entries:
        if not isinstance(rec, dict):
            raise ValueError('Each analytics entry must be an object or CSV row.')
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
        rates = snapshot_rates(views, saves, extra)
        parsed.append(dict(
            post_id=post_id,
            dt=dt,
            observed_at=iso_str,
            utc_key=utc_key,
            views=views,
            saves=saves,
            rate_per_1000=rates['saves_per_1000'],
            shares_per_1000=rates['shares_per_1000'],
            follows_per_1000=rates['follows_per_1000'],
            extra=extra,
        ))
    return parsed


def plan_import(raw_text, reels, existing_snapshots, now=None, allow_conflicts=False):
    ref_now = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    cutoff = ref_now + MAX_CLOCK_SKEW
    records = parse_export(raw_text)
    by_post = {r['post_id']: r for r in reels if r.get('kind') == 'create' and r.get('post_id')}

    existing_by_key = {}
    latest_existing = {}
    for snap in existing_snapshots or ():
        pid = snap['post_id']
        dt, _, ukey = parse_observed_at(snap['observed_at'])
        existing_by_key[(pid, ukey)] = snap
        if dt <= cutoff:
            if pid not in latest_existing or dt > latest_existing[pid]['dt']:
                latest_existing[pid] = dict(
                    dt=dt,
                    observed_at=snap['observed_at'],
                    views=snap.get('views'),
                    saves=snap.get('saves'),
                )

    batch_keys = set()
    latest_new_in_batch = {}
    for rec in records:
        pid = rec['post_id']
        if pid not in by_post:
            raise ValueError(
                f'Unknown post_id "{pid}" (observed at {rec["observed_at"]}). Assign this Stable post ID to a reel in Create first.'
            )
        if rec['dt'] > cutoff:
            raise ValueError(
                f'Future observation rejected for {pid} at {rec["observed_at"]} '
                f'(exceeds 10-minute clock tolerance past {study_timer.format_ist(ref_now)}).'
            )
        key = (pid, rec['utc_key'])
        if key in batch_keys:
            raise ValueError(f'Duplicate observation in submitted export for {pid} at {rec["observed_at"]}.')
        batch_keys.add(key)

        prev = existing_by_key.get(key)
        if prev is not None:
            same_metrics = (
                'views' in prev and 'saves' in prev
                and int(prev['views']) == rec['views']
                and int(prev['saves']) == rec['saves']
                and (prev.get('extra') or {}) == rec['extra']
            )
            if same_metrics:
                rec['_is_noop'] = True
                rec['_conflict'] = None
            elif allow_conflicts and 'views' in prev and 'saves' in prev:
                rec['_is_noop'] = False
                rec['_conflict'] = dict(
                    existing_id=prev.get('id'),
                    existing_observed_at=str(prev['observed_at']),
                    existing_views=int(prev['views']),
                    existing_saves=int(prev['saves']),
                    existing_extra=prev.get('extra') or {},
                )
            else:
                raise ValueError(
                    f'Conflicting observation rejected for {pid} at {rec["observed_at"]} '
                    f'(timestamp {study_timer.format_ist(prev["observed_at"])} already exists with different metrics).'
                )
        else:
            rec['_is_noop'] = False
            rec['_conflict'] = None
            if pid not in latest_new_in_batch or rec['dt'] >= latest_new_in_batch[pid]['dt']:
                latest_new_in_batch[pid] = rec

    items = []
    has_conflicts = False
    for idx, rec in enumerate(records):
        pid = rec['post_id']
        reel = by_post[pid]
        prior = latest_existing.get(pid)
        if prior and prior['views'] is not None and prior['saves'] is not None:
            base_views, base_saves = str(prior['views']), str(prior['saves'])
        else:
            base_views = reel.get('views', '') or 'unlogged'
            base_saves = reel.get('saves', '') or 'unlogged'

        is_noop = rec['_is_noop']
        conflict_info = rec['_conflict']
        if conflict_info:
            has_conflicts = True
        new_winner = latest_new_in_batch.get(pid)
        is_newest = (not is_noop) and (conflict_info is None) and (new_winner is rec) and (prior is None or rec['dt'] > prior['dt'])

        if new_winner is not None and (prior is None or new_winner['dt'] > prior['dt']):
            proj_views, proj_saves = str(new_winner['views']), str(new_winner['saves'])
            newest_ts = new_winner['observed_at']
        elif prior is not None and prior['views'] is not None:
            proj_views, proj_saves = str(prior['views']), str(prior['saves'])
            newest_ts = prior['observed_at']
        else:
            proj_views, proj_saves = base_views, base_saves
            newest_ts = rec['observed_at']

        items.append(dict(
            index=idx,
            work_id=reel['id'],
            title=reel['title'],
            post_id=pid,
            observed_at=rec['observed_at'],
            utc_key=rec['utc_key'],
            old_views=base_views,
            old_saves=base_saves,
            current_views=proj_views,
            current_saves=proj_saves,
            newest_observed_at=study_timer.format_ist(newest_ts),
            views=rec['views'],
            saves=rec['saves'],
            rate_per_1000=rec['rate_per_1000'],
            shares_per_1000=rec['shares_per_1000'],
            follows_per_1000=rec['follows_per_1000'],
            extra=rec['extra'],
            is_noop=is_noop,
            is_conflict=bool(conflict_info),
            conflict=conflict_info,
            updates_reel=is_newest,
        ))

    canonical = json.dumps(
        [
            dict(
                post_id=i['post_id'],
                observed_at=i['observed_at'],
                views=i['views'],
                saves=i['saves'],
                extra=i['extra'],
                is_noop=i['is_noop'],
                is_conflict=i['is_conflict'],
            )
            for i in items
        ],
        sort_keys=True,
        ensure_ascii=False,
    )
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    return dict(items=items, digest=digest, has_conflicts=has_conflicts)
