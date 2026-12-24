"""H11: Study timer with start, pause, resume, stop and Asia/Kolkata day splitting."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from psycopg.types.json import Jsonb

IST = ZoneInfo('Asia/Kolkata')


def now_ist():
    return datetime.now(IST)


def today_ist():
    return now_ist().date()


def format_ist(value):
    if value is None or str(value).strip() == '':
        return ''
    return parse_ts(value).strftime('%Y-%m-%d %H:%M:%S IST')


def parse_ts(value):
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if raw.endswith(('Z', 'z')):
            raw = raw[:-1] + '+00:00'
        dt = datetime.fromisoformat(raw)
    else:
        raise ValueError('Invalid timestamp.')
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def parse_estimate(raw):
    if raw is None or str(raw).strip() == '':
        return None
    s = str(raw).strip()
    if not s.isascii() or not s.isdecimal():
        raise ValueError('Estimated minutes must be a whole number.')
    val = int(s)
    if not 0 <= val <= 1440:
        raise ValueError('Estimated minutes must be between 0 and 1440.')
    return val


def minutes_label(seconds):
    seconds = max(0, int(seconds))
    if seconds == 0:
        return '0 min'
    if seconds < 60:
        return f'<1 min ({seconds}s)'
    if seconds % 60 == 0:
        return f'{seconds // 60} min'
    return f'{seconds / 60:.1f} min'


def start_session(db, topic, estimated_raw='', now=None):
    clean_topic = str(topic or '').strip()
    if not clean_topic or len(clean_topic) > 200:
        raise ValueError('Enter a study topic (1 to 200 characters).')
    estimate = parse_estimate(estimated_raw)
    if db.execute("SELECT 1 FROM study_sessions WHERE state IN ('Running','Paused')").fetchone():
        raise ValueError('Stop the active study timer before starting a new topic.')
    ts = parse_ts(now) if now is not None else now_ist()
    iso = ts.isoformat(timespec='seconds')
    row = db.execute(
        'INSERT INTO study_sessions(topic,state,started_at,segment_started_at,active_seconds,estimated_minutes,segments) '
        'VALUES(%s,%s,%s,%s,0,%s,%s) RETURNING id',
        (clean_topic, 'Running', iso, iso, estimate, Jsonb([])),
    ).fetchone()
    return row['id']


def pause_session(db, session_id, now=None):
    row = db.execute('SELECT * FROM study_sessions WHERE id=%s FOR UPDATE', (session_id,)).fetchone()
    if not row or row['state'] != 'Running':
        raise ValueError('Timer is not currently running.')
    ts = parse_ts(now) if now is not None else now_ist()
    seg_start = parse_ts(row['segment_started_at'])
    if ts < seg_start:
        raise ValueError('Pause timestamp cannot precede segment start.')
    delta = int((ts - seg_start).total_seconds())
    segments = list(row['segments'] or [])
    if delta > 0:
        segments.append({'start': seg_start.isoformat(timespec='seconds'), 'end': ts.isoformat(timespec='seconds')})
    db.execute(
        "UPDATE study_sessions SET state='Paused',segment_started_at=NULL,active_seconds=%s,segments=%s WHERE id=%s",
        (row['active_seconds'] + delta, Jsonb(segments), session_id),
    )


def resume_session(db, session_id, now=None):
    row = db.execute('SELECT * FROM study_sessions WHERE id=%s FOR UPDATE', (session_id,)).fetchone()
    if not row or row['state'] != 'Paused':
        raise ValueError('Timer is not currently paused.')
    ts = parse_ts(now) if now is not None else now_ist()
    segments = list(row['segments'] or [])
    if segments and ts < parse_ts(segments[-1]['end']):
        raise ValueError('Resume timestamp cannot precede last pause.')
    db.execute(
        "UPDATE study_sessions SET state='Running',segment_started_at=%s WHERE id=%s",
        (ts.isoformat(timespec='seconds'), session_id),
    )


def stop_session(db, session_id, now=None):
    row = db.execute('SELECT * FROM study_sessions WHERE id=%s FOR UPDATE', (session_id,)).fetchone()
    if not row or row['state'] not in ('Running', 'Paused'):
        raise ValueError('Timer is already stopped.')
    ts = parse_ts(now) if now is not None else now_ist()
    total = row['active_seconds']
    segments = list(row['segments'] or [])
    if row['state'] == 'Running':
        seg_start = parse_ts(row['segment_started_at'])
        if ts < seg_start:
            raise ValueError('Stop timestamp cannot precede segment start.')
        delta = int((ts - seg_start).total_seconds())
        total += delta
        if delta > 0:
            segments.append({'start': seg_start.isoformat(timespec='seconds'), 'end': ts.isoformat(timespec='seconds')})
    elif segments and ts < parse_ts(segments[-1]['end']):
        raise ValueError('Stop timestamp cannot precede last pause.')
    db.execute(
        "UPDATE study_sessions SET state='Completed',segment_started_at=NULL,ended_at=%s,active_seconds=%s,segments=%s WHERE id=%s",
        (ts.isoformat(timespec='seconds'), total, Jsonb(segments), session_id),
    )
    return total


def split_segments_by_day(segments, tz=IST):
    """Split active segments across local midnight boundaries (default Asia/Kolkata)."""
    by_day = {}
    for seg in segments or ():
        cur = parse_ts(seg['start']).astimezone(tz)
        end = parse_ts(seg['end']).astimezone(tz)
        while cur < end:
            next_midnight = datetime.combine(cur.date() + timedelta(days=1), time(0, 0), tzinfo=tz)
            stop = min(end, next_midnight)
            secs = int((stop - cur).total_seconds())
            if secs > 0:
                key = cur.date().isoformat()
                by_day[key] = by_day.get(key, 0) + secs
            cur = stop
    return by_day


def summarize_window(today, sessions, tz=IST):
    """Aggregate completed observed active time vs separate planned estimates over 7 local days."""
    start_day = (today - timedelta(days=6)).isoformat()
    end_day = today.isoformat()
    win_start = datetime.combine(today - timedelta(days=6), time(0, 0), tzinfo=tz)
    win_end = datetime.combine(today + timedelta(days=1), time(0, 0), tzinfo=tz)

    observed_seconds = 0
    by_topic = {}
    by_day = {}
    completed_in_window = 0
    estimated_minutes = 0
    estimated_count = 0

    for s in sessions or ():
        if s.get('state') != 'Completed':
            continue
        segs = s.get('segments') or []
        session_window_secs = 0
        if segs:
            for seg in segs:
                lo = max(parse_ts(seg['start']).astimezone(tz), win_start)
                hi = min(parse_ts(seg['end']).astimezone(tz), win_end)
                if hi > lo:
                    secs = int((hi - lo).total_seconds())
                    session_window_secs += secs
            for day_key, d_secs in split_segments_by_day(segs, tz=tz).items():
                if start_day <= day_key <= end_day:
                    by_day[day_key] = by_day.get(day_key, 0) + d_secs
        elif s.get('ended_at'):
            ended_day = parse_ts(s['ended_at']).astimezone(tz).date().isoformat()
            if start_day <= ended_day <= end_day:
                session_window_secs = int(s.get('active_seconds') or 0)
                if session_window_secs:
                    by_day[ended_day] = by_day.get(ended_day, 0) + session_window_secs

        ended_local = parse_ts(s['ended_at']).astimezone(tz).date().isoformat() if s.get('ended_at') else ''
        in_window = session_window_secs > 0 or (start_day <= ended_local <= end_day)
        if in_window:
            completed_in_window += 1
            observed_seconds += session_window_secs
            if session_window_secs > 0:
                topic = s['topic']
                by_topic[topic] = by_topic.get(topic, 0) + session_window_secs
            if s.get('estimated_minutes') is not None and start_day <= ended_local <= end_day:
                estimated_minutes += int(s['estimated_minutes'])
                estimated_count += 1

    return dict(
        observed_seconds=observed_seconds,
        observed_minutes=round(observed_seconds / 60.0, 1),
        observed_label=minutes_label(observed_seconds),
        completed_sessions=completed_in_window,
        by_topic=by_topic,
        by_day=by_day,
        estimated_minutes=estimated_minutes,
        estimated_sessions=estimated_count,
    )
