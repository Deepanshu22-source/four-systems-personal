"""Deterministic English + Hinglish command parser, slot conflict resolver, and linked command executor."""
from datetime import datetime, time, timedelta
import hashlib, json, re
from psycopg.types.json import Jsonb
import database, engine, rules_engine, study_timer

KNOWN_COURSES = ('DBMS', 'PDSA', 'BDM', 'MAD', 'MLF', 'MLT', 'MLP', 'TDS', 'STATS', 'MATH', 'PYTHON', 'JAVA')
PREVIEW_DRAFT_PREFIX = 'command_preview_draft:'
PREVIEW_TTL_HOURS = 24
WEEKDAYS = {
    'monday': 0, 'mon': 0, 'somwar': 0,
    'tuesday': 1, 'tue': 1, 'tues': 1, 'mangalwar': 1,
    'wednesday': 2, 'wed': 2, 'budhwar': 2,
    'thursday': 3, 'thu': 3, 'thurs': 3, 'guruwar': 3,
    'friday': 4, 'fri': 4, 'shukrawar': 4,
    'saturday': 5, 'sat': 5, 'shaniwar': 5,
    'sunday': 6, 'sun': 6, 'ravivar': 6,
}


def split_command_and_inline_notes(raw_text):
    """Separate natural-language command instructions from inline pasted lecture notes."""
    raw = str(raw_text or '').strip()
    if not raw:
        return '', ''
    # Explicit marker like "Here are my notes:\n..." or "\nNotes:\n..."
    marker = re.search(r'(?is)\b(?:here are my notes|lecture notes|notes)\s*[:\-]\s*(.+)$', raw)
    if marker and len(marker.group(1).strip()) >= 20:
        cmd_part = raw[:marker.start()].strip() or raw.splitlines()[0].strip()
        return cmd_part, marker.group(1).strip()
    # Multi-paragraph input where paragraph 1 is the command and paragraph 2+ are notes
    if '\n\n' in raw:
        first, rest = raw.split('\n\n', 1)
        if len(rest.strip()) >= 30:
            return first.strip(), rest.strip()
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    if len(lines) >= 3 and len('\n'.join(lines[1:])) >= 40:
        return lines[0].strip(), '\n'.join(lines[1:]).strip()
    return raw, ''


def _extract_course_and_week(cmd):
    course = ''
    for c in KNOWN_COURSES:
        if re.search(rf'(?i)\b{re.escape(c)}\b', cmd):
            course = c
            break
    if not course:
        m_c = re.search(r'(?i)\bcourse\s*[:=]\s*([A-Za-z0-9_-]{2,20})', cmd)
        if m_c:
            course = m_c.group(1).upper()
    week = ''
    m_w = re.search(r'(?i)\bweek\s*(\d{1,2})\b', cmd)
    if m_w:
        week = f"Week {int(m_w.group(1))}"
    return course, week


def _extract_topic(cmd, course, week, last_topic=''):
    # e.g. "I finished DBMS Week 3 on SQL joins."
    patterns = (
        r'(?i)\b(?:week\s*\d+|lecture\s*\d*|finished\s+[A-Za-z0-9 ]+?)\s+(?:on|about)\s+([^.;,\n]+)',
        r'(?i)\blearned\s+about\s+([^.;,\n]+)',
        r'(?i)\btopic\s*[:=\-]\s*([^.;,\n]+)',
        r'(?i)\bstudy\s+([^.;,\n]+?)(?:\s+tomorrow|\s+kal|\s+today|\s+at\s+\d|$)',
    )
    for pat in patterns:
        m = re.search(pat, cmd)
        if m:
            candidate = m.group(1).strip(' .,-')
            candidate = re.sub(r'(?i)\s+(?:here are|and draft|and schedule).*$', '', candidate).strip()
            if candidate and candidate.lower() not in ('this', 'it', 'ispe', 'that'):
                return candidate[:120]
    if re.search(r'(?i)\b(this|it|ispe|isi par|same topic)\b', cmd) and last_topic:
        return last_topic
    prefix = ' '.join(x for x in (course, week) if x)
    return prefix or last_topic or 'Study session'


def _parse_time_budget(cmd):
    """Parse available study time (recognizing 'only', 'just', combined hours+minutes, keeping reel duration separate, and flagging unclear wording)."""
    raw = str(cmd or '')
    # Strip reel/video durations (e.g. '30-second Hinglish reel', '1-minute reel') and clock times ('at 7 pm', '7:30 pm', 'shaam 7 baje')
    scrubbed = re.sub(
        r'(?i)\b\d{1,3}\s*[- ]?\s*(?:seconds?|secs?|sec)\b(?:\s+(?:roman\s+)?(?:hinglish\s+|english\s+)?(?:reel|short|video|storyboard|explainer))?',
        ' ',
        raw,
    )
    scrubbed = re.sub(
        r'(?i)\b\d{1,2}\s*[- ]?\s*(?:minutes?|mins?|min)\s+(?:roman\s+)?(?:hinglish\s+|english\s+)?(?:reel|short|video|storyboard|explainer)\b',
        ' ',
        scrubbed,
    )
    scrubbed = re.sub(r'(?i)\b(?:at\s+)?\d{1,2}(?::\d{2})?\s*(?:am|pm|baje)\b', ' ', scrubbed)
    scrubbed = re.sub(r'(?i)\bat\s+(?:[01]?\d|2[0-3]):[0-5]\d\b', ' ', scrubbed)

    # 1. Ambiguous range or 'or' between two durations ('15 or 30 minutes', '15-20 minutes', '20 to 30 mins')
    if re.search(
        r'(?i)(?:\bi\s+(?:only\s+|just\s+)?have\b|\bbudget\b|\b(?:only|just|maybe|around|about)\b)\s*'
        r'(?:only\s+|just\s+|maybe\s+|around\s+|about\s+)?\d{1,3}\s*(?:minutes?|mins?|min|hours?|hrs?|hr)?\s*'
        r'(?:or|to|-|–)\s*\d{1,3}\s*(?:minutes?|mins?|min|hours?|hrs?|hr)\b',
        scrubbed,
    ):
        return None, True, 'Time budget range is ambiguous — specify one exact duration in minutes (e.g. 15 minutes or 45 minutes) before booking slots.'

    ctx = r'(?:\bi\s+(?:only\s+|just\s+)?have\b|\bbudget\b(?:\s*(?:is|:))?|\b(?:only|just|sirf|bas)\b)'
    mod = r'(?:\s+(?:only|just|at\s+most|up\s+to|max|maximum|sirf|bas))?'

    found_totals = []
    remaining = scrubbed

    # 2. Verbal phrases ('an hour and a half', 'an hour and 30 minutes', 'half an hour', 'an hour')
    for pat, compute in (
        (rf'(?i)(?:{ctx}{mod})\s*(?:an|one)\s+hour\s+and\s+a\s+half\b', lambda _: 90),
        (rf'(?i)(?:{ctx}{mod})\s*(?:an|one)\s+hour(?:\s+and)?\s+(\d{{1,3}})\s*(?:minutes?|mins?|min)\b', lambda m: 60 + int(m.group(1))),
        (rf'(?i)(?:{ctx}{mod})\s*half\s+(?:an\s+)?hour\b', lambda _: 30),
        (rf'(?i)(?:{ctx}{mod})\s*(?:an|one)\s+hour\b', lambda _: 60),
    ):
        m_v = re.search(pat, remaining)
        if m_v:
            found_totals.append(compute(m_v))
            remaining = remaining[:m_v.start()] + ' ' + remaining[m_v.end():]
            break

    # 3. Combined hours + optional minutes ('I have 1 hour 30 minutes', 'I have only 1 hr and 15 mins', 'only 1.5 hours')
    hm_patterns = (
        rf'(?i)(?:{ctx}{mod})\s*(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|hr|h)\b(?:\s*(?:and|,|\+)?\s*(\d{{1,3}})\s*(?:minutes?|mins?|min|m)\b)?',
        r'(?i)\b(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|hr)\b(?:\s*(?:and|,|\+)?\s*(\d{1,3})\s*(?:minutes?|mins?|min)\b)?\s+(?:available|free|total|max|only)\b',
    )
    for pat in hm_patterns:
        for m_hm in list(re.finditer(pat, remaining)):
            hrs = float(m_hm.group(1))
            extra_m = int(m_hm.group(2) or 0)
            found_totals.append(int(round(hrs * 60)) + extra_m)
        remaining = re.sub(pat, ' ', remaining)

    # 4. Minutes-only ('I have 15 minutes', 'I have only 15 minutes', 'I only have 20 mins', 'only 15 minutes', '15 minutes available')
    min_patterns = (
        rf'(?i)(?:{ctx}{mod})\s*(\d{{1,3}})\s*(?:minutes?|mins?|min|m)\b',
        r'(?i)\b(\d{1,3})\s*(?:minutes?|mins?|min)\s+(?:only|available|free|budget|left|total|max)\b',
    )
    for pat in min_patterns:
        for m_mn in list(re.finditer(pat, remaining)):
            found_totals.append(int(m_mn.group(1)))
        remaining = re.sub(pat, ' ', remaining)

    distinct_totals = sorted(set(found_totals))
    if len(distinct_totals) > 1:
        return None, True, 'Multiple conflicting time budgets were stated — confirm one exact budget in minutes before booking slots.'
    if len(distinct_totals) == 1:
        val = distinct_totals[0]
        if val < 5 or val > 480:
            return None, True, f'Stated time budget ({val} minutes) is outside the 5–480 minute scheduling range — confirm your available minutes before booking.'
        return val, False, ''

    # 5. Vague / non-numeric time-limit wording ('I have only a little time', 'short on time', 'not much time', 'a few minutes')
    if re.search(
        r"(?i)(?:\bi\s+(?:only\s+|just\s+|don'?t\s+|do\s+not\s+|barely\s+|hardly\s+)?have\s+"
        r"(?:only\s+|just\s+)?(?:much|a\s+little|little|limited|some|a\s+bit(?:\s+of)?|a\s+few|few|a\s+couple(?:\s+of)?|couple(?:\s+of)?|short|not\s+much|very\s+little)\s+"
        r"(?:time|minutes?|mins?|hours?)\b"
        r"|\b(?:short\s+on\s+time|limited\s+time|not\s+much\s+time|very\s+little\s+time|tight\s+schedule|kam\s+time|a\s+few\s+minutes|couple\s+of\s+minutes)\b"
        r"|\bbudget\s+is\s+(?:tight|small|low|limited|unclear|short)\b)",
        scrubbed,
    ):
        return None, True, 'Your available study time wording is unclear — confirm your exact time budget in minutes (e.g. 15 or 45) before booking slots.'

    return None, False, ''


def _extract_budget_minutes(cmd):
    mins, _, _ = _parse_time_budget(cmd)
    return mins


def _assert_slots_fit_budget(slots, budget_minutes):
    if budget_minutes is not None:
        total = sum(int(s['duration_minutes']) for s in (slots or ()))
        if total > int(budget_minutes):
            raise ValueError(f'Planned {total} minutes exceeds available {budget_minutes} minutes.')


def _resolve_datetime_ist(cmd, ref_now):
    """Resolve English & Hinglish relative dates/times ('today/aaj', 'tomorrow/kal', 'Sunday', '7 pm / shaam 7 baje') in IST."""
    low = cmd.lower()
    base_date = None
    explicit_day = False

    if re.search(r'\b(day after tomorrow|parson)\b', low):
        base_date = ref_now.date() + timedelta(days=2)
        explicit_day = True
    elif re.search(r'\b(tomorrow|kal)\b', low):
        base_date = ref_now.date() + timedelta(days=1)
        explicit_day = True
    elif re.search(r'\b(today|aaj|tonight)\b', low):
        base_date = ref_now.date()
        explicit_day = True
    else:
        for wname, widx in WEEKDAYS.items():
            if re.search(rf'\b{wname}\b', low):
                days_ahead = (widx - ref_now.weekday()) % 7
                if days_ahead == 0 and ref_now.hour >= 18:
                    days_ahead = 7
                base_date = ref_now.date() + timedelta(days=days_ahead)
                explicit_day = True
                break

    # Explicit YYYY-MM-DD
    m_iso = re.search(r'\b(20\d{2}-\d{2}-\d{2})\b', low)
    if m_iso:
        try:
            base_date = datetime.fromisoformat(m_iso.group(1)).date()
            explicit_day = True
        except ValueError:
            pass

    hour, minute = None, 0
    # Match "at 7 pm", "7:30 pm", "7pm", "shaam 7 baje", "subah 8 baje", "19:00"
    m_ampm = re.search(r'\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b', low)
    m_baje = re.search(r'\b(?:(subah|dopahar|shaam|raat)\s+)?(\d{1,2})(?::(\d{2}))?\s*baje\b', low)
    m_24h = re.search(r'\bat\s+([01]?\d|2[0-3]):([0-5]\d)\b', low)
    if m_ampm:
        h_val = int(m_ampm.group(1))
        minute = int(m_ampm.group(2) or 0)
        mer = m_ampm.group(3)
        if mer == 'pm' and h_val < 12:
            h_val += 12
        elif mer == 'am' and h_val == 12:
            h_val = 0
        hour = h_val
    elif m_baje:
        period = (m_baje.group(1) or '').strip()
        h_val = int(m_baje.group(2))
        minute = int(m_baje.group(3) or 0)
        if period in ('shaam', 'raat', 'dopahar') and h_val < 12:
            h_val += 12
        elif not period and h_val <= 8:
            h_val += 12
        hour = h_val % 24
    elif m_24h:
        hour = int(m_24h.group(1))
        minute = int(m_24h.group(2))

    has_schedule_word = bool(re.search(r'\b(schedule|practice|slot|remind|plan|kal|tomorrow)\b', low))
    if not explicit_day and hour is None:
        return None, True
    if base_date is None:
        base_date = ref_now.date()
        if hour is not None and datetime.combine(base_date, time(hour, minute), tzinfo=study_timer.IST) <= ref_now:
            base_date = base_date + timedelta(days=1)
    ambiguous_time = False
    if hour is None:
        if not has_schedule_word:
            return None, False
        hour = 19
        minute = 0
        ambiguous_time = True
    scheduled_dt = datetime.combine(base_date, time(hour, minute), tzinfo=study_timer.IST)
    return scheduled_dt, ambiguous_time


def find_slot_conflict(starts_at, duration_minutes, existing_slots):
    """Check [starts_at, ends_at) against active Planned/Started slots without moving existing rows."""
    req_start = study_timer.parse_ts(starts_at)
    req_end = req_start + timedelta(minutes=duration_minutes)
    active = []
    for s in existing_slots or ():
        if s.get('status') not in ('Planned', 'Started'):
            continue
        s_start = study_timer.parse_ts(s['starts_at'])
        s_end = s_start + timedelta(minutes=int(s['duration_minutes']))
        active.append((s_start, s_end, s))
    active.sort(key=lambda x: x[0])

    conflict = None
    for s_start, s_end, row in active:
        if req_start < s_end and req_end > s_start:
            conflict = row
            break
    if not conflict:
        return None, None

    # Propose nearest conflict-free slot on the same day (first right after the conflict, then earlier)
    c_end = study_timer.parse_ts(conflict['starts_at']) + timedelta(minutes=int(conflict['duration_minutes']))
    candidates = [
        c_end + timedelta(minutes=15),
        c_end,
        req_start - timedelta(minutes=duration_minutes + 15),
        req_start + timedelta(hours=1),
    ]
    for cand in candidates:
        cand_end = cand + timedelta(minutes=duration_minutes)
        if not any(cand < e and cand_end > st for st, e, _ in active):
            return conflict, cand
    return conflict, c_end + timedelta(minutes=15)


def parse_command(raw_text, supplied_notes='', now=None, last_context=None, existing_slots=(), override_budget_minutes=None):
    """Deterministically interpret a natural-language command into typed allowlisted operations."""
    ref_now = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    last_context = last_context or {}
    cmd_text, inline_notes = split_command_and_inline_notes(raw_text)
    notes = (supplied_notes or '').strip() or inline_notes
    low = cmd_text.lower()

    explicit_course, week = _extract_course_and_week(cmd_text)
    course = explicit_course
    if not course and re.search(r'\b(this|it|ispe|same)\b', low):
        course = last_context.get('course', '')
        week = week or last_context.get('week_label', '')
    topic = _extract_topic(cmd_text, course, week, last_topic=last_context.get('active_topic', ''))

    wants_create = bool(re.search(r'\b(reel|short|storyboard|hinglish|explainer|video script|make this a reel)\b', low))
    # Build ONLY triggers on explicit software engineering requests — never on SQL/study/reel commands!
    wants_build = bool(re.search(
        r'\b(implement feature|build feature|fix bug|code review|review my code|pull request|unit test failure|sanitised diff|git diff)\b',
        low,
    ))
    wants_review = bool(re.search(r'\b(weekly review|plan my week|sunday review|chief of staff)\b', low))
    mentions_notes = bool(re.search(r'\b(here are my notes|record the lecture|lecture|revision questions|flashcards|quiz|prepare revision)\b', low))
    wants_study = bool(
        mentions_notes
        or explicit_course
        or re.search(r'\b(study|recall|practice questions|revision|quiz me)\b', low)
        or (notes and not wants_build and not wants_review)
    )
    # Pure follow-up "make this a ... reel too" should not re-create a Study job unless asked
    if wants_create and re.search(r'\bmake (?:this|it)\b.*\breel\b', low) and not mentions_notes:
        wants_study = False

    reel_focus = topic
    dur_sec = 30
    m_dur = re.search(r'\b(\d{2})[- ]second\b', low)
    if m_dur:
        dur_sec = max(15, min(90, int(m_dur.group(1))))
    lang = 'Roman Hinglish' if ('hinglish' in low or not re.search(r'\bin english only\b', low)) else 'English'
    if wants_create:
        m_reel = re.search(r'(?i)\breel\s+(?:on|about)\s+([^.;\n]+)', cmd_text)
        if m_reel:
            reel_focus = re.sub(r'(?i)\s+i\s+have\s+\d+.*$', '', m_reel.group(1)).strip()

    scheduled_dt, time_was_defaulted = _resolve_datetime_ist(cmd_text, ref_now)
    if override_budget_minutes is not None:
        budget_minutes, budget_unclear, budget_prompt = int(override_budget_minutes), False, ''
    else:
        budget_minutes, budget_unclear, budget_prompt = _parse_time_budget(cmd_text)

    # Allocate time cleanly without ever silently overbooking:
    # - Unclear budget wording holds slot booking and asks the owner before booking!
    # - >= 25 min combined budget fits both minimums (15m Study + 10m Reel; 45m keeps exact 30m + 15m split).
    # - < 25 min combined budget books a single slot <= budget_minutes, visibly defers the other task, and offers a choice.
    min_study_mins = 15
    min_reel_mins = 10
    min_combined_mins = min_study_mins + min_reel_mins
    planned_slots = []
    deferred_tasks = []
    budget_choice_available = False
    if scheduled_dt is not None and not budget_unclear:
        if wants_study and wants_create:
            total_b = budget_minutes or 45
            label_prefix = ' '.join(x for x in (course, week) if x)
            s_title = f"{label_prefix + ' · ' if label_prefix else ''}{topic} practice".strip()
            r_title = f"Review {dur_sec}s Hinglish reel · {reel_focus[:60]}"
            if total_b < min_combined_mins:
                budget_choice_available = True
                planned_slots.append(dict(
                    slot_kind='study',
                    title=s_title,
                    starts_at=scheduled_dt.isoformat(timespec='seconds'),
                    starts_ist=study_timer.format_ist(scheduled_dt),
                    duration_minutes=total_b,
                ))
                deferred_tasks.append(
                    f"Deferred {min_reel_mins}m Hinglish reel review on {reel_focus[:60]} "
                    f"({total_b}m budget cannot fit both {min_study_mins}m practice and {min_reel_mins}m reel review)."
                )
            else:
                if total_b == 45:
                    study_mins = 30
                elif total_b % 5 == 0:
                    study_mins = max(min_study_mins, min(total_b - min_reel_mins, int(round((total_b * 2 / 3) / 5.0) * 5)))
                else:
                    study_mins = max(min_study_mins, min(total_b - min_reel_mins, int(round(total_b * 2 / 3))))
                reel_mins = total_b - study_mins
                planned_slots.append(dict(
                    slot_kind='study',
                    title=s_title,
                    starts_at=scheduled_dt.isoformat(timespec='seconds'),
                    starts_ist=study_timer.format_ist(scheduled_dt),
                    duration_minutes=study_mins,
                ))
                reel_start = scheduled_dt + timedelta(minutes=study_mins)
                planned_slots.append(dict(
                    slot_kind='create',
                    title=r_title,
                    starts_at=reel_start.isoformat(timespec='seconds'),
                    starts_ist=study_timer.format_ist(reel_start),
                    duration_minutes=reel_mins,
                ))
        else:
            mins = budget_minutes or 30
            kind = 'create' if (wants_create and not wants_study) else ('build' if wants_build else 'study')
            planned_slots.append(dict(
                slot_kind=kind,
                title=f"{course + ' · ' if course else ''}{topic} ({kind})",
                starts_at=scheduled_dt.isoformat(timespec='seconds'),
                starts_ist=study_timer.format_ist(scheduled_dt),
                duration_minutes=mins,
            ))

    _assert_slots_fit_budget(planned_slots, budget_minutes)
    total_slot_mins = sum(s['duration_minutes'] for s in planned_slots)
    conflict_row, alt_dt = (None, None)
    if planned_slots:
        conflict_row, alt_dt = find_slot_conflict(planned_slots[0]['starts_at'], total_slot_mins, existing_slots)

    reusable_source_id = last_context.get('source_id') if (not notes and re.search(r'\b(this|it|ispe|same)\b', low)) else None
    missing_notes = bool((wants_study or mentions_notes) and not notes and not reusable_source_id)

    operations = []
    if budget_unclear:
        operations.append('Ask for exact available time budget in minutes before booking schedule slots')
    if notes or reusable_source_id:
        operations.append('Remember lecture/source once in private library')
    elif missing_notes:
        operations.append('Ask once for missing lecture notes before queueing Study/Reel generation')
    for sl in planned_slots:
        operations.append(f"Schedule {sl['duration_minutes']} min: {sl['title']} at {sl['starts_ist']}")
    if wants_study:
        operations.append(f"Prepare verified Study recap, recall cards & quiz for {course + ' ' if course else ''}{topic}")
    if wants_create:
        operations.append(f"Draft {dur_sec}s {lang} reel storyboard & subtitles on: {reel_focus}")
    if wants_build:
        operations.append(f"Queue Build implementation plan & test checklist for: {topic}")
    if wants_review:
        operations.append('Prepare 7-day Chief-of-Staff weekly review draft')

    optional_exam_suggestion = ''
    if wants_study and not wants_build:
        optional_exam_suggestion = (
            f"Optional exam-app suggestion (not queued): add a missed-question drill on "
            f"{course + ' · ' if course else ''}{topic}."
        )

    estimated_launches = (1 if wants_study else 0) + (1 if wants_create else 0) + (1 if wants_build else 0) + (1 if wants_review else 0)

    return dict(
        command_text=cmd_text,
        notes=notes,
        reusable_source_id=reusable_source_id,
        course=course,
        week_label=week,
        topic=topic,
        wants_study=wants_study,
        wants_create=wants_create,
        wants_build=wants_build,
        wants_review=wants_review,
        reel_focus=reel_focus,
        duration_sec=dur_sec,
        language=lang,
        budget_minutes=budget_minutes,
        budget_unclear=budget_unclear,
        budget_prompt=budget_prompt,
        requested_start_at=scheduled_dt.isoformat(timespec='seconds') if scheduled_dt is not None else '',
        planned_slots=planned_slots,
        deferred_tasks=deferred_tasks,
        budget_choice_available=budget_choice_available,
        selected_budget_focus='study' if budget_choice_available else '',
        time_was_defaulted=time_was_defaulted,
        conflict=dict(
            id=conflict_row['id'],
            title=conflict_row['title'],
            starts_ist=study_timer.format_ist(conflict_row['starts_at']),
            duration_minutes=conflict_row['duration_minutes'],
            suggested_starts_at=alt_dt.isoformat(timespec='seconds') if alt_dt else '',
            suggested_starts_ist=study_timer.format_ist(alt_dt) if alt_dt else '',
        ) if conflict_row else None,
        missing_notes=missing_notes,
        operations=operations,
        optional_exam_suggestion=optional_exam_suggestion,
        estimated_launches=estimated_launches,
    )


def latest_command_context(db):
    if not database.has_os_schema(db):
        return {}
    row = db.execute(
        'SELECT c.id,c.active_topic,c.source_id,s.course,s.week_label,s.content '
        'FROM commands c LEFT JOIN sources s ON s.id=c.source_id '
        "WHERE c.active_topic<>'' AND c.state NOT IN ('Preview','Cancelled') ORDER BY c.id DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else {}


def cleanup_expired_previews(db, now=None, max_age_hours=PREVIEW_TTL_HOURS):
    """Safely expire abandoned Preview commands and purge their temporary private draft notes from web_state."""
    if not database.has_os_schema(db):
        return 0
    ref_now = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    now_iso = ref_now.isoformat(timespec='seconds')
    cutoff_iso = (ref_now - timedelta(hours=max_age_hours)).isoformat(timespec='seconds')
    expired = db.execute(
        "SELECT id FROM commands WHERE state='Preview' AND updated_at<%s FOR UPDATE SKIP LOCKED",
        (cutoff_iso,),
    ).fetchall()
    has_ws = engine._has_web_state(db)
    for r in expired:
        cid = r['id']
        db.execute(
            "UPDATE commands SET state='Cancelled',summary='Preview expired after 24 hours without confirmation.',updated_at=%s WHERE id=%s",
            (now_iso, cid),
        )
        if has_ws:
            db.execute('DELETE FROM web_state WHERE key=%s', (f'{PREVIEW_DRAFT_PREFIX}{cid}',))
    if has_ws:
        db.execute('DELETE FROM web_state WHERE key LIKE %s AND updated_at<%s', (f'{PREVIEW_DRAFT_PREFIX}%', cutoff_iso))
    return len(expired)


def compute_idempotency_key(raw_command, notes_text, day_iso):
    norm_cmd = ' '.join(str(raw_command or '').split()).casefold()
    norm_notes = hashlib.sha256(' '.join(str(notes_text or '').split()).encode()).hexdigest()
    return hashlib.sha256(f'{day_iso}:{norm_cmd}:{norm_notes}'.encode()).hexdigest()


def submit_command(
    db,
    raw_command,
    supplied_notes='',
    source_kind='notes',
    origin_label='Today command',
    preview_only=False,
    use_suggested_slot=False,
    explicit_key='',
    now=None,
):
    """Create or reuse an idempotent command, reserve conflict-free slots immediately, and queue linked jobs."""
    if not database.has_os_schema(db):
        raise ValueError('Migration 008 is required for the Today omnibox command timeline.')
    clean_raw = str(raw_command or '').strip()
    if not clean_raw and not str(supplied_notes or '').strip():
        raise ValueError('Enter a command or lecture notes.')
    ref_now = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    now_iso = ref_now.isoformat(timespec='seconds')
    cleanup_expired_previews(db, now=ref_now)

    idem = explicit_key.strip() if explicit_key else compute_idempotency_key(clean_raw, supplied_notes, ref_now.date().isoformat())
    existing_cmd = db.execute('SELECT * FROM commands WHERE idempotency_key=%s', (idem,)).fetchone()
    if existing_cmd and existing_cmd['state'] not in ('Preview', 'Cancelled'):
        return dict(command_id=existing_cmd['id'], deduplicated=True, plan=existing_cmd['parsed_plan'], state=existing_cmd['state'])

    existing_slots = [dict(r) for r in db.execute("SELECT * FROM schedule_slots WHERE status IN ('Planned','Started')").fetchall()]
    ctx = latest_command_context(db)
    plan = parse_command(clean_raw, supplied_notes=supplied_notes, now=ref_now, last_context=ctx, existing_slots=existing_slots)

    # Apply suggested conflict-free alternative slot only when explicitly chosen, never moving existing commitments!
    slots_to_book = list(plan['planned_slots'])
    if plan['conflict'] and use_suggested_slot and plan['conflict'].get('suggested_starts_at'):
        cursor = study_timer.parse_ts(plan['conflict']['suggested_starts_at'])
        rebuilt = []
        for sl in slots_to_book:
            rebuilt.append({
                **sl,
                'starts_at': cursor.isoformat(timespec='seconds'),
                'starts_ist': study_timer.format_ist(cursor),
            })
            cursor = cursor + timedelta(minutes=sl['duration_minutes'])
        slots_to_book = rebuilt
        plan['planned_slots'] = rebuilt
        plan['conflict_resolved_to'] = rebuilt[0]['starts_ist']
        plan['conflict'] = None

    _assert_slots_fit_budget(slots_to_book, plan.get('budget_minutes'))
    plan_for_db = {k: v for k, v in plan.items() if k != 'notes'}
    plan_for_db['has_notes'] = bool(plan['notes'] or plan['reusable_source_id'])
    plan_for_db['source_kind'] = source_kind
    plan_for_db['origin_label'] = origin_label

    if preview_only:
        prev_rev = int((existing_cmd['parsed_plan'] or {}).get('preview_revision') or 0) if existing_cmd else 0
        rev = prev_rev + 1
        plan_for_db['preview_revision'] = rev
        plan_for_db['previewed_at'] = now_iso
        if existing_cmd:
            db.execute(
                "UPDATE commands SET raw_input=%s,parsed_plan=%s,active_topic=%s,state='Preview',summary='Preview ready — review actions below.',updated_at=%s WHERE id=%s",
                (clean_raw, Jsonb(plan_for_db), plan['topic'], now_iso, existing_cmd['id']),
            )
            cid = existing_cmd['id']
        else:
            cid = db.execute(
                "INSERT INTO commands(idempotency_key,raw_input,parsed_plan,active_topic,state,summary,created_at,updated_at) "
                "VALUES(%s,%s,%s,%s,'Preview',%s,%s,%s) RETURNING id",
                (idem, clean_raw, Jsonb(plan_for_db), plan['topic'], 'Preview ready — review actions below.', now_iso, now_iso),
            ).fetchone()['id']
        if engine._has_web_state(db):
            draft_key = f'{PREVIEW_DRAFT_PREFIX}{cid}'
            if plan['notes']:
                draft_payload = dict(
                    command_id=cid,
                    revision=rev,
                    notes=plan['notes'],
                    source_kind=source_kind,
                    origin_label=origin_label,
                    created_at=now_iso,
                )
                db.execute(
                    'INSERT INTO web_state(key,payload,updated_at) VALUES(%s,%s,%s) '
                    'ON CONFLICT (key) DO UPDATE SET payload=EXCLUDED.payload,updated_at=EXCLUDED.updated_at',
                    (draft_key, Jsonb(draft_payload), now_iso),
                )
            else:
                db.execute('DELETE FROM web_state WHERE key=%s', (draft_key,))
        return dict(command_id=cid, deduplicated=False, plan=plan_for_db, state='Preview')

    if existing_cmd and engine._has_web_state(db):
        db.execute('DELETE FROM web_state WHERE key=%s', (f"{PREVIEW_DRAFT_PREFIX}{existing_cmd['id']}",))

    # 1. Store source ONCE (or reuse active follow-up source)
    source_id = plan['reusable_source_id']
    source_content = plan['notes']
    if source_content:
        lecture_label = ' · '.join(x for x in (plan['course'], plan['week_label'], plan['topic']) if x) or plan['topic']
        source_id = engine.store_source(
            db,
            source_content,
            lecture_title=lecture_label,
            course=plan['course'],
            week_label=plan['week_label'],
            source_kind=source_kind,
            origin_label=origin_label,
        )
    elif source_id:
        s_row = db.execute('SELECT content FROM sources WHERE id=%s', (source_id,)).fetchone()
        source_content = s_row['content'] if s_row else ''

    needs_budget = bool(plan.get('budget_unclear'))
    state = 'NeedsInput' if (plan['missing_notes'] or needs_budget) else 'Active'
    if needs_budget:
        summary_msg = plan.get('budget_prompt') or 'Clarify your available time budget in minutes before booking schedule slots.'
    elif plan['missing_notes']:
        summary_msg = 'Reserved independent schedule steps; paste or attach your lecture notes once to start Study/Reel drafts.'
    else:
        summary_msg = 'Plan active — source linked across requested modules.'

    if existing_cmd:
        cid = existing_cmd['id']
        db.execute(
            'UPDATE commands SET raw_input=%s,parsed_plan=%s,source_id=%s,active_topic=%s,state=%s,summary=%s,updated_at=%s WHERE id=%s',
            (clean_raw, Jsonb(plan_for_db), source_id, plan['topic'], state, summary_msg, now_iso, cid),
        )
    else:
        cid = db.execute(
            'INSERT INTO commands(idempotency_key,raw_input,parsed_plan,source_id,active_topic,state,summary,created_at,updated_at) '
            'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id',
            (idem, clean_raw, Jsonb(plan_for_db), source_id, plan['topic'], state, summary_msg, now_iso, now_iso),
        ).fetchone()['id']

    # 2. Reserve non-conflicting practice/review slots immediately (only when budget is clear and fits!)
    if slots_to_book and not plan['conflict'] and not needs_budget:
        _assert_slots_fit_budget(slots_to_book, plan.get('budget_minutes'))
        existing_cmd_slots = db.execute('SELECT count(*) AS n FROM schedule_slots WHERE command_id=%s', (cid,)).fetchone()['n']
        if not existing_cmd_slots:
            for sl in slots_to_book:
                db.execute(
                    'INSERT INTO schedule_slots(command_id,source_id,slot_kind,title,starts_at,duration_minutes,status,notes,created_at) '
                    "VALUES(%s,%s,%s,%s,%s,%s,'Planned',%s,%s)",
                    (cid, source_id, sl['slot_kind'], sl['title'], sl['starts_at'], sl['duration_minutes'], clean_raw[:200], now_iso),
                )
        saved_mins = db.execute('SELECT coalesce(sum(duration_minutes),0) AS m FROM schedule_slots WHERE command_id=%s', (cid,)).fetchone()['m']
        if plan.get('budget_minutes') is not None and saved_mins > int(plan['budget_minutes']):
            raise ValueError(f'Saved slots ({saved_mins} min) exceed available budget ({plan["budget_minutes"]} min).')

    # 3. Queue requested AI jobs (never queueing an unrelated Build job!)
    if not plan['missing_notes'] and not needs_budget:
        _queue_jobs_for_plan(db, cid, source_id, source_content, plan)
    return dict(command_id=cid, deduplicated=False, plan=plan_for_db, state=state)


def _queue_jobs_for_plan(db, cid, source_id, source_content, plan):
    eff = engine.effective_settings(db)
    label_prefix = ' · '.join(x for x in (plan.get('course'), plan.get('week_label'), plan.get('topic')) if x) or 'Command'
    if plan.get('wants_study') and source_content:
        study_src = source_content
        if len(study_src) > 24000:
            study_src = study_src[:23500]
        engine.queue(
            db, 'study', study_src,
            label=f'Cmd #{cid} · {label_prefix}',
            requested_provider=eff['route']['study'],
            command_id=cid,
            source_id=source_id,
        )
    if plan.get('wants_create'):
        create_parts = [
            f"Learning objective / focus: {plan.get('reel_focus') or plan.get('topic')}",
            f"Audience: Beginners | Format: {plan.get('duration_sec', 30)}-second faceless vertical reel | Language: {plan.get('language', 'Roman Hinglish')}",
        ]
        if source_content:
            create_parts.append('Verified source notes:\n' + source_content[:18000])
        else:
            create_parts.append('Instruction:\n' + plan.get('command_text', '')[:18000])
        create_src = '\n\n'.join(create_parts)[:23900]
        engine.queue(
            db, 'create', create_src,
            label=f'Cmd #{cid} · Reel ({plan.get("topic", "")[:40]})',
            requested_provider=eff['route']['create'],
            command_id=cid,
            source_id=source_id,
        )
        if rules_engine.is_rule_enabled(db, 'concept_to_reel'):
            rules_engine.record_rule_outcome(db, 'concept_to_reel', f'Queued reel for {plan.get("topic", "topic")}')
    if plan.get('wants_build'):
        build_src = (source_content or plan.get('command_text', ''))[:23900]
        engine.queue(
            db, 'build', build_src,
            label=f'Cmd #{cid} · Build',
            requested_provider=eff['route']['build'],
            command_id=cid,
            source_id=source_id,
        )
    if plan.get('wants_review'):
        engine.queue(
            db, 'review', plan.get('command_text', 'Prepare weekly plan')[:4000],
            label=f'Cmd #{cid} · Review',
            requested_provider=eff['route']['review'],
            command_id=cid,
            source_id=source_id,
        )
    engine._sync_command_state(db, cid)


def confirm_preview_command(db, command_id, revision, use_suggested_slot=False, task_choice='', now=None):
    """Confirm a Preview command by authenticated ID & revision, keeping private notes, stable IST time, and conflict checks."""
    if not database.has_os_schema(db):
        raise ValueError('Migration 008 is required to confirm commands.')
    ref_now = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    now_iso = ref_now.isoformat(timespec='seconds')
    cleanup_expired_previews(db, now=ref_now)

    cid = int(command_id or 0)
    cmd = db.execute('SELECT * FROM commands WHERE id=%s FOR UPDATE', (cid,)).fetchone()
    if not cmd:
        raise ValueError('Preview command not found.')
    plan = dict(cmd.get('parsed_plan') or {})
    expected_rev = int(plan.get('preview_revision') or 1)
    given_rev = int(revision or 0)

    # Idempotent handling for double-clicks and POST refreshes
    if cmd['state'] in ('Active', 'NeedsInput', 'Completed', 'PartialFailure'):
        if given_rev == expected_rev:
            return dict(command_id=cid, deduplicated=True, plan=plan, state=cmd['state'])
        raise ValueError('Command was already confirmed under a newer revision.')
    if cmd['state'] != 'Preview':
        raise ValueError('This preview expired or was cancelled. Submit a new preview.')
    if given_rev != expected_rev:
        raise ValueError('Preview revision mismatch — reload /today to review the latest plan before confirming.')

    # Apply optional user choice on small time-budget trade-offs if present
    if task_choice in ('study', 'create') and plan.get('budget_choice_available'):
        plan = _apply_small_budget_choice(plan, task_choice)

    slots_to_book = [dict(s) for s in (plan.get('planned_slots') or ())]
    if slots_to_book:
        if use_suggested_slot and plan.get('conflict') and plan['conflict'].get('suggested_starts_at'):
            cursor = study_timer.parse_ts(plan['conflict']['suggested_starts_at'])
            rebuilt = []
            for sl in slots_to_book:
                rebuilt.append({
                    **sl,
                    'starts_at': cursor.isoformat(timespec='seconds'),
                    'starts_ist': study_timer.format_ist(cursor),
                })
                cursor = cursor + timedelta(minutes=int(sl['duration_minutes']))
            slots_to_book = rebuilt
            plan['planned_slots'] = rebuilt
            plan['conflict_resolved_to'] = rebuilt[0]['starts_ist']
            plan['conflict'] = None

        first_start = study_timer.parse_ts(slots_to_book[0]['starts_at'])
        if first_start < ref_now:
            raise ValueError(
                f"Previewed slot ({study_timer.format_ist(first_start)}) has already passed. "
                f"Run a fresh preview with an updated time."
            )

        existing_slots = [dict(r) for r in db.execute("SELECT * FROM schedule_slots WHERE status IN ('Planned','Started')").fetchall()]
        total_slot_mins = sum(int(s['duration_minutes']) for s in slots_to_book)
        conflict_row, alt_dt = find_slot_conflict(slots_to_book[0]['starts_at'], total_slot_mins, existing_slots)
        if conflict_row:
            plan['conflict'] = dict(
                id=conflict_row['id'],
                title=conflict_row['title'],
                starts_ist=study_timer.format_ist(conflict_row['starts_at']),
                duration_minutes=conflict_row['duration_minutes'],
                suggested_starts_at=alt_dt.isoformat(timespec='seconds') if alt_dt else '',
                suggested_starts_ist=study_timer.format_ist(alt_dt) if alt_dt else '',
            )
        else:
            plan['conflict'] = None
            plan['planned_slots'] = slots_to_book

    source_content = ''
    source_kind = plan.get('source_kind') or 'notes'
    origin_label = plan.get('origin_label') or 'Today omnibox'
    if engine._has_web_state(db):
        draft_key = f'{PREVIEW_DRAFT_PREFIX}{cid}'
        drow = db.execute('SELECT payload FROM web_state WHERE key=%s', (draft_key,)).fetchone()
        if drow and isinstance(drow.get('payload'), dict):
            source_content = str(drow['payload'].get('notes') or '').strip()
            source_kind = drow['payload'].get('source_kind') or source_kind
            origin_label = drow['payload'].get('origin_label') or origin_label
        db.execute('DELETE FROM web_state WHERE key=%s', (draft_key,))

    source_id = plan.get('reusable_source_id')
    if source_content:
        lecture_label = ' · '.join(x for x in (plan.get('course'), plan.get('week_label'), plan.get('topic')) if x) or plan.get('topic') or 'Lecture notes'
        source_id = engine.store_source(
            db,
            source_content,
            lecture_title=lecture_label,
            course=plan.get('course', ''),
            week_label=plan.get('week_label', ''),
            source_kind=source_kind,
            origin_label=origin_label,
        )
    elif source_id:
        s_row = db.execute('SELECT content FROM sources WHERE id=%s', (source_id,)).fetchone()
        source_content = s_row['content'] if s_row else ''

    missing_notes = bool(plan.get('missing_notes') and not source_content and not source_id)
    needs_budget = bool(plan.get('budget_unclear'))
    plan['missing_notes'] = missing_notes
    plan['has_notes'] = bool(source_content or source_id)

    state = 'NeedsInput' if (missing_notes or needs_budget) else 'Active'
    if needs_budget:
        summary_msg = plan.get('budget_prompt') or 'Clarify your available time budget in minutes before booking schedule slots.'
    elif missing_notes:
        summary_msg = 'Reserved independent schedule steps; paste or attach your lecture notes once to start Study/Reel drafts.'
    else:
        summary_msg = 'Plan active — source linked across requested modules.'
    db.execute(
        'UPDATE commands SET parsed_plan=%s,source_id=%s,state=%s,summary=%s,updated_at=%s WHERE id=%s',
        (Jsonb(plan), source_id, state, summary_msg, now_iso, cid),
    )

    if slots_to_book and not plan.get('conflict') and not needs_budget:
        _assert_slots_fit_budget(slots_to_book, plan.get('budget_minutes'))
        existing_cmd_slots = db.execute('SELECT count(*) AS n FROM schedule_slots WHERE command_id=%s', (cid,)).fetchone()['n']
        if not existing_cmd_slots:
            for sl in slots_to_book:
                db.execute(
                    'INSERT INTO schedule_slots(command_id,source_id,slot_kind,title,starts_at,duration_minutes,status,notes,created_at) '
                    "VALUES(%s,%s,%s,%s,%s,%s,'Planned',%s,%s)",
                    (cid, source_id, sl['slot_kind'], sl['title'], sl['starts_at'], sl['duration_minutes'], cmd['raw_input'][:200], now_iso),
                )
        saved_mins = db.execute('SELECT coalesce(sum(duration_minutes),0) AS m FROM schedule_slots WHERE command_id=%s', (cid,)).fetchone()['m']
        if plan.get('budget_minutes') is not None and saved_mins > int(plan['budget_minutes']):
            raise ValueError(f'Saved slots ({saved_mins} min) exceed available budget ({plan["budget_minutes"]} min).')

    if not missing_notes and not needs_budget:
        _queue_jobs_for_plan(db, cid, source_id, source_content, plan)
    return dict(command_id=cid, deduplicated=False, plan=plan, state=state)


def _apply_small_budget_choice(plan, task_choice):
    updated = dict(plan)
    slots = [dict(s) for s in (updated.get('planned_slots') or ())]
    if not slots:
        return updated
    sl = slots[0]
    course_prefix = ' '.join(x for x in (updated.get('course'), updated.get('week_label')) if x)
    topic = updated.get('topic', 'Study session')
    dur_sec = updated.get('duration_sec', 30)
    reel_focus = updated.get('reel_focus', topic)
    if task_choice == 'create':
        sl['slot_kind'] = 'create'
        sl['title'] = f"Review {dur_sec}s Hinglish reel · {reel_focus[:60]}"
        updated['deferred_tasks'] = [f"Deferred {course_prefix + ' · ' if course_prefix else ''}{topic} practice (insufficient {sl['duration_minutes']}m budget for both tasks)"]
    else:
        sl['slot_kind'] = 'study'
        sl['title'] = f"{course_prefix + ' · ' if course_prefix else ''}{topic} practice".strip()
        updated['deferred_tasks'] = [f"Deferred {dur_sec}s Hinglish reel review on {reel_focus[:60]} (insufficient {sl['duration_minutes']}m budget for both tasks)"]
    updated['planned_slots'] = [sl]
    updated['selected_budget_focus'] = task_choice
    return updated


def switch_command_budget_choice(db, command_id, task_choice, now=None):
    """Switch the single booked slot on a small-budget (<25m) command between Study practice and Reel review without overbooking."""
    if task_choice not in ('study', 'create'):
        raise ValueError('Choose study or create for small-budget slot focus.')
    row = db.execute('SELECT * FROM commands WHERE id=%s FOR UPDATE', (int(command_id),)).fetchone()
    if not row:
        raise ValueError('Command not found.')
    plan = dict(row.get('parsed_plan') or {})
    if not plan.get('budget_choice_available'):
        raise ValueError('Both tasks already fit within this command budget.')
    plan = _apply_small_budget_choice(plan, task_choice)
    ts = (study_timer.parse_ts(now) if now is not None else study_timer.now_ist()).isoformat(timespec='seconds')
    db.execute('UPDATE commands SET parsed_plan=%s,updated_at=%s WHERE id=%s', (Jsonb(plan), ts, row['id']))
    slots = plan.get('planned_slots') or ()
    if slots:
        sl = slots[0]
        db.execute(
            "UPDATE schedule_slots SET slot_kind=%s,title=%s WHERE command_id=%s AND status='Planned'",
            (sl['slot_kind'], sl['title'], row['id']),
        )


def supply_missing_budget(db, command_id, budget_minutes_raw, now=None):
    """Resolve an unclear time budget on a NeedsInput command, check preview+saved fit, book slots, and queue jobs."""
    row = db.execute('SELECT * FROM commands WHERE id=%s FOR UPDATE', (int(command_id),)).fetchone()
    if not row or row['state'] != 'NeedsInput' or not row['parsed_plan'].get('budget_unclear'):
        raise ValueError('Command is not waiting for budget clarification.')
    if not str(budget_minutes_raw or '').strip().isdecimal():
        raise ValueError('Enter an exact available time budget between 5 and 480 minutes.')
    mins = int(str(budget_minutes_raw).strip())
    if not (5 <= mins <= 480):
        raise ValueError('Time budget must be between 5 and 480 minutes.')
    ref_now = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    now_iso = ref_now.isoformat(timespec='seconds')
    old_plan = dict(row.get('parsed_plan') or {})
    existing_slots = [dict(r) for r in db.execute("SELECT * FROM schedule_slots WHERE status IN ('Planned','Started')").fetchall()]
    src_id = row.get('source_id') or old_plan.get('reusable_source_id')
    src_content = ''
    if src_id:
        srow = db.execute('SELECT content FROM sources WHERE id=%s', (src_id,)).fetchone()
        src_content = srow['content'] if srow else ''
    rebuilt = parse_command(
        old_plan.get('command_text') or row['raw_input'],
        supplied_notes=src_content,
        now=ref_now,
        existing_slots=existing_slots,
        override_budget_minutes=mins,
    )
    if old_plan.get('requested_start_at') and rebuilt['planned_slots']:
        cursor = study_timer.parse_ts(old_plan['requested_start_at'])
        fixed_slots = []
        for sl in rebuilt['planned_slots']:
            fixed_slots.append({**sl, 'starts_at': cursor.isoformat(timespec='seconds'), 'starts_ist': study_timer.format_ist(cursor)})
            cursor = cursor + timedelta(minutes=int(sl['duration_minutes']))
        rebuilt['planned_slots'] = fixed_slots
        c_row, alt_dt = find_slot_conflict(fixed_slots[0]['starts_at'], sum(s['duration_minutes'] for s in fixed_slots), existing_slots)
        rebuilt['conflict'] = dict(
            id=c_row['id'], title=c_row['title'], starts_ist=study_timer.format_ist(c_row['starts_at']),
            duration_minutes=c_row['duration_minutes'],
            suggested_starts_at=alt_dt.isoformat(timespec='seconds') if alt_dt else '',
            suggested_starts_ist=study_timer.format_ist(alt_dt) if alt_dt else '',
        ) if c_row else None
    _assert_slots_fit_budget(rebuilt['planned_slots'], mins)
    plan_for_db = {k: v for k, v in rebuilt.items() if k != 'notes'}
    if old_plan.get('preview_revision'):
        plan_for_db['preview_revision'] = old_plan['preview_revision']
    plan_for_db['has_notes'] = bool(src_content)
    still_missing_notes = bool(rebuilt['missing_notes'] and not src_content)
    plan_for_db['missing_notes'] = still_missing_notes
    new_state = 'NeedsInput' if still_missing_notes else 'Active'
    db.execute(
        'UPDATE commands SET parsed_plan=%s,source_id=COALESCE(source_id,%s),state=%s,summary=%s,updated_at=%s WHERE id=%s',
        (Jsonb(plan_for_db), src_id, new_state, 'Time budget confirmed — schedule updated.', now_iso, row['id']),
    )
    if rebuilt['planned_slots'] and not rebuilt['conflict']:
        existing_cmd_slots = db.execute('SELECT count(*) AS n FROM schedule_slots WHERE command_id=%s', (row['id'],)).fetchone()['n']
        if not existing_cmd_slots:
            for sl in rebuilt['planned_slots']:
                db.execute(
                    'INSERT INTO schedule_slots(command_id,source_id,slot_kind,title,starts_at,duration_minutes,status,notes,created_at) '
                    "VALUES(%s,%s,%s,%s,%s,%s,'Planned',%s,%s)",
                    (row['id'], src_id, sl['slot_kind'], sl['title'], sl['starts_at'], sl['duration_minutes'], row['raw_input'][:200], now_iso),
                )
        saved_mins = db.execute('SELECT coalesce(sum(duration_minutes),0) AS m FROM schedule_slots WHERE command_id=%s', (row['id'],)).fetchone()['m']
        if saved_mins > mins:
            raise ValueError(f'Saved slots ({saved_mins} min) exceed available budget ({mins} min).')
    if not still_missing_notes:
        _queue_jobs_for_plan(db, row['id'], src_id, src_content, plan_for_db)


def supply_missing_notes(db, command_id, notes_text, source_kind='notes', now=None):
    """Attach the notes and wait for any outstanding time clarification before queuing drafts."""
    row = db.execute('SELECT * FROM commands WHERE id=%s FOR UPDATE', (command_id,)).fetchone()
    if not row or row['state'] != 'NeedsInput' or not row['parsed_plan'].get('missing_notes'):
        raise ValueError('Command is not waiting for notes.')
    clean_notes = str(notes_text or '').strip()
    if not clean_notes:
        raise ValueError('Paste or upload your lecture notes to continue.')
    plan = dict(row['parsed_plan'] or {})
    lecture_label = ' · '.join(x for x in (plan.get('course'), plan.get('week_label'), plan.get('topic')) if x) or row['active_topic'] or 'Lecture notes'
    sid = engine.store_source(
        db,
        clean_notes,
        lecture_title=lecture_label,
        course=plan.get('course', ''),
        week_label=plan.get('week_label', ''),
        source_kind=source_kind,
        origin_label=f'Command #{command_id} notes',
    )
    plan['missing_notes'] = False
    plan['has_notes'] = True
    ts = (study_timer.parse_ts(now) if now is not None else study_timer.now_ist()).isoformat(timespec='seconds')
    needs_time = bool(plan.get('budget_unclear'))
    state = 'NeedsInput' if needs_time else 'Active'
    summary = 'Notes saved. Confirm your available minutes to continue.' if needs_time else 'Notes attached — jobs queued.'
    db.execute(
        "UPDATE commands SET source_id=%s,parsed_plan=%s,state=%s,summary=%s,updated_at=%s WHERE id=%s",
        (sid, Jsonb(plan), state, summary, ts, command_id),
    )
    db.execute('UPDATE schedule_slots SET source_id=%s WHERE command_id=%s AND source_id IS NULL', (sid, command_id))
    if not needs_time:
        _queue_jobs_for_plan(db, command_id, sid, clean_notes, plan)
    return sid


def accept_conflict_alternative(db, command_id, now=None):
    """Book the conflict-free alternative slot on owner approval without touching existing commitments."""
    row = db.execute('SELECT * FROM commands WHERE id=%s FOR UPDATE', (command_id,)).fetchone()
    if not row:
        raise ValueError('Command not found.')
    plan = dict(row['parsed_plan'] or {})
    conflict = plan.get('conflict')
    if not conflict or not conflict.get('suggested_starts_at'):
        raise ValueError('No alternative slot pending on this command.')
    ts = (study_timer.parse_ts(now) if now is not None else study_timer.now_ist()).isoformat(timespec='seconds')
    cursor = study_timer.parse_ts(conflict['suggested_starts_at'])
    rebuilt = []
    for sl in plan.get('planned_slots') or ():
        starts_iso = cursor.isoformat(timespec='seconds')
        db.execute(
            'INSERT INTO schedule_slots(command_id,source_id,slot_kind,title,starts_at,duration_minutes,status,notes,created_at) '
            "VALUES(%s,%s,%s,%s,%s,%s,'Planned',%s,%s)",
            (command_id, row.get('source_id'), sl['slot_kind'], sl['title'], starts_iso, sl['duration_minutes'], row['raw_input'][:200], ts),
        )
        rebuilt.append({**sl, 'starts_at': starts_iso, 'starts_ist': study_timer.format_ist(cursor)})
        cursor = cursor + timedelta(minutes=int(sl['duration_minutes']))
    plan['planned_slots'] = rebuilt
    plan['conflict_resolved_to'] = rebuilt[0]['starts_ist'] if rebuilt else ''
    plan['conflict'] = None
    db.execute('UPDATE commands SET parsed_plan=%s,updated_at=%s WHERE id=%s', (Jsonb(plan), ts, command_id))
