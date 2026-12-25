"""H12: Idempotent RFC 5545 (.ics) calendar export for approved weekly goals and IST study slots."""
from datetime import date, timedelta
import study_timer


def escape_ics(text):
    clean = str(text or '').replace('\r\n', '\n').replace('\r', '\n')
    return (
        clean.replace('\\', '\\\\')
        .replace(';', '\\;')
        .replace(',', '\\,')
        .replace('\n', '\\n')
    )


def unescape_ics(text):
    out = []
    i = 0
    while i < len(text):
        if text[i] == '\\' and i + 1 < len(text):
            nxt = text[i + 1]
            out.append('\n' if nxt in ('n', 'N') else nxt)
            i += 2
        else:
            out.append(text[i])
            i += 1
    return ''.join(out)


def fold_ics_line(line):
    """Fold a content line at <= 75 UTF-8 octets without splitting multi-byte chars."""
    if len(line.encode('utf-8')) <= 75:
        return line
    chunks = []
    cur = []
    cur_bytes = 0
    limit = 75
    for ch in line:
        ch_len = len(ch.encode('utf-8'))
        if cur and cur_bytes + ch_len > limit:
            chunks.append(''.join(cur))
            cur = [' ', ch]
            cur_bytes = 1 + ch_len
            limit = 74
        else:
            cur.append(ch)
            cur_bytes += ch_len
    if cur:
        chunks.append(''.join(cur))
    return '\r\n'.join(chunks)


def goal_uid(goal):
    gid = int(goal['id'])
    if gid <= 0:
        raise ValueError('Goal must have a positive database ID.')
    return f'foursystems-goal-{gid}@foursystems.local'


def slot_uid(slot):
    sid = int(slot['id'])
    if sid <= 0:
        raise ValueError('Slot must have a positive database ID.')
    return f'foursystems-slot-{sid}@foursystems.local'


def build_goals_ics(goals, slots=()):
    """Render open goals and active IST schedule slots as an RFC 5545 VCALENDAR with deterministic UIDs."""
    open_goals = sorted((g for g in goals if not int(g.get('done', 0))), key=lambda g: int(g['id']))
    active_slots = sorted(
        (s for s in (slots or ()) if s.get('status') in ('Planned', 'Started')),
        key=lambda s: int(s['id']),
    )
    lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//Four Systems//Personal Chief of Staff//EN',
        'CALSCALE:GREGORIAN',
        'METHOD:PUBLISH',
        'X-WR-CALNAME:Four Systems Commitments',
        'X-WR-TIMEZONE:Asia/Kolkata',
        'BEGIN:VTIMEZONE',
        'TZID:Asia/Kolkata',
        'BEGIN:STANDARD',
        'DTSTART:19700101T000000',
        'TZOFFSETFROM:+0530',
        'TZOFFSETTO:+0530',
        'TZNAME:IST',
        'END:STANDARD',
        'END:VTIMEZONE',
    ]
    for g in open_goals:
        title = str(g.get('title', '')).strip()
        if not title:
            continue
        day = date.fromisoformat(str(g['updated'])[:10])
        dtstart = day.strftime('%Y%m%d')
        dtend = (day + timedelta(days=1)).strftime('%Y%m%d')
        short = title.split(' — ', 1)[0][:90].strip()
        lines.extend([
            'BEGIN:VEVENT',
            f'UID:{goal_uid(g)}',
            f'DTSTAMP:{dtstart}T000000Z',
            'SEQUENCE:0',
            f'DTSTART;VALUE=DATE:{dtstart}',
            f'DTEND;VALUE=DATE:{dtend}',
            'STATUS:CONFIRMED',
            f'SUMMARY:{escape_ics(short)}',
            f'DESCRIPTION:{escape_ics(title)}',
            'END:VEVENT',
        ])
    for s in active_slots:
        title = str(s.get('title', '')).strip()
        if not title:
            continue
        st_ist = study_timer.parse_ts(s['starts_at'])
        en_ist = st_ist + timedelta(minutes=int(s.get('duration_minutes') or 30))
        lines.extend([
            'BEGIN:VEVENT',
            f'UID:{slot_uid(s)}',
            f'DTSTAMP:{st_ist.strftime("%Y%m%dT%H%M%S")}Z',
            'SEQUENCE:0',
            f'DTSTART;TZID=Asia/Kolkata:{st_ist.strftime("%Y%m%dT%H%M%S")}',
            f'DTEND;TZID=Asia/Kolkata:{en_ist.strftime("%Y%m%dT%H%M%S")}',
            'STATUS:CONFIRMED',
            f'SUMMARY:{escape_ics(title[:90])}',
            f'DESCRIPTION:{escape_ics(s.get("notes") or title)}',
            'END:VEVENT',
        ])
    lines.append('END:VCALENDAR')
    return '\r\n'.join(fold_ics_line(l) for l in lines) + '\r\n'


def write_goals_ics(goals, dest_path, slots=()):
    ics_text = build_goals_ics(goals, slots=slots)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(ics_text.encode('utf-8'))
    count = sum(1 for g in goals if not int(g.get('done', 0)) and str(g.get('title', '')).strip())
    return count


def parse_ics_events(ics_text):
    """Unfold and parse RFC 5545 VEVENT blocks into dictionaries."""
    unfolded = ics_text.replace('\r\n ', '').replace('\r\n\t', '').replace('\n ', '').replace('\n\t', '')
    events = []
    current = None
    for raw in unfolded.splitlines():
        line = raw.strip('\r')
        if line == 'BEGIN:VEVENT':
            current = {}
        elif line == 'END:VEVENT' and current is not None:
            if 'UID' not in current:
                raise ValueError('VEVENT missing required UID.')
            events.append(current)
            current = None
        elif current is not None and ':' in line:
            prop, val = line.split(':', 1)
            key = prop.split(';', 1)[0].upper()
            current[key] = unescape_ics(val)
    return events


def import_ics_into_calendar(calendar_by_uid, ics_text):
    """Simulate standard RFC 5545 calendar import deduplicating by UID and SEQUENCE."""
    for ev in parse_ics_events(ics_text):
        uid = ev['UID']
        seq = int(ev.get('SEQUENCE', '0'))
        if uid not in calendar_by_uid or seq >= int(calendar_by_uid[uid].get('SEQUENCE', '0')):
            calendar_by_uid[uid] = ev
    return calendar_by_uid
