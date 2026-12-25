"""Shipped automation rules, 3 provider modes, quiet hours, and wake-up catch-up evaluator."""
from datetime import datetime, time, timedelta
from psycopg.types.json import Jsonb
import database, study_timer

PROVIDER_MODES = ('local_only', 'antigravity_only', 'custom')
INBOX_RULE_MAP = {
    'study': 'inbox_lecture',
    'build': 'feature_or_failure',
    'create': 'concept_to_reel',
    'review': 'sunday_6pm_review',
}

DEFAULT_RULES = (
    dict(
        rule_key='inbox_lecture',
        title='New lecture in study inbox',
        trigger_desc='New .txt, .md or .pdf detected in inbox/study',
        conditions={'deduplicate': True, 'max_chars': 24000},
        action_desc='Deduplicate, extract [Page N] text, store private source, and queue 1 Study draft if enabled.',
        destination='study',
        enabled=1,
        next_run_hint='Every worker poll (15 min)',
    ),
    dict(
        rule_key='repeat_mistake',
        title='Repeated recall mistake',
        trigger_desc='A recall card is missed (streak resets to 0, miss_count increments)',
        conditions={'due_offset_days': 1, 'prioritise_paper': True},
        action_desc='Return card tomorrow, record misconception, and boost priority in the next practice paper.',
        destination='study',
        enabled=1,
        next_run_hint='Immediate on card grading',
    ),
    dict(
        rule_key='feature_or_failure',
        title='Selected feature or test failure',
        trigger_desc='Approved Git excerpt or failed fixed local test run',
        conditions={'require_excerpt_selection': True, 'max_repair_drafts': 1},
        action_desc='Prepare focused implementation or diagnostic draft without auto-running generated code.',
        destination='build',
        enabled=1,
        next_run_hint='On owner trigger',
    ),
    dict(
        rule_key='concept_to_reel',
        title='Mark a concept for a reel',
        trigger_desc='Study insight or omnibox request marks a concept for Create',
        conditions={'default_duration_sec': 30, 'language': 'Roman Hinglish'},
        action_desc='Queue 5-scene Roman Hinglish script and render silent 720x1280 storyboard MP4 locally.',
        destination='create',
        enabled=1,
        next_run_hint='Next worker poll when Create is enabled',
    ),
    dict(
        rule_key='published_48h_metrics',
        title='Mark a reel published → 48-hour analytics check',
        trigger_desc='Create item transitions to stage Published',
        conditions={'delay_hours': 48},
        action_desc='Schedule a 48-hour analytics collection slot on Today so metrics are compared at consistent age.',
        destination='create',
        enabled=1,
        next_run_hint='48 hours after publish timestamp',
    ),
    dict(
        rule_key='morning_7am_plan',
        title='Morning 7:00 AM IST daily agenda',
        trigger_desc='07:00 IST daily (1 catch-up on wake if missed)',
        conditions={'hour_ist': 7, 'catchup_once_per_day': True},
        action_desc='Refresh local Today agenda from due cards, top-3 goals, scheduled slots, and pending drafts (0 AI calls).',
        destination='today',
        enabled=1,
        next_run_hint='Daily at 07:00 IST',
    ),
    dict(
        rule_key='evening_9pm_checkin',
        title='Evening 9:00 PM IST short check-in',
        trigger_desc='21:00 IST daily (1 catch-up on wake if missed)',
        conditions={'hour_ist': 21, 'catchup_once_per_day': True},
        action_desc='Flag overdue slots and prompt 1-minute reflection without sending external messages.',
        destination='today',
        enabled=1,
        next_run_hint='Daily at 21:00 IST',
    ),
    dict(
        rule_key='sunday_6pm_review',
        title='End-of-week Sunday 6:00 PM IST review',
        trigger_desc='Sunday >= 18:00 IST (or Monday single wake-up catch-up)',
        conditions={'weekday_ist': 6, 'hour_ist': 18, 'max_priorities': 3},
        action_desc='Aggregate 4-system evidence, deduplicate commitments, and prepare weekly review (at most once per week).',
        destination='review',
        enabled=1,
        next_run_hint='Sunday 18:00 IST',
    ),
)


def parse_quiet_hours(spec):
    """Parse 'HH:MM-HH:MM' into (start_time, end_time), defaulting to 23:00-06:30."""
    raw = str(spec or '23:00-06:30').strip()
    try:
        left, right = raw.split('-', 1)
        h1, m1 = map(int, left.strip().split(':'))
        h2, m2 = map(int, right.strip().split(':'))
        return time(h1, m1), time(h2, m2)
    except Exception:
        return time(23, 0), time(6, 30)


def in_quiet_hours(ts, spec='23:00-06:30'):
    dt = study_timer.parse_ts(ts)
    start_t, end_t = parse_quiet_hours(spec)
    cur_t = dt.timetz().replace(tzinfo=None)
    if start_t <= end_t:
        return start_t <= cur_t < end_t
    return cur_t >= start_t or cur_t < end_t


def ensure_rules(db):
    if not database.has_os_schema(db):
        return []
    for r in DEFAULT_RULES:
        db.execute(
            """INSERT INTO automation_rules(rule_key,title,trigger_desc,conditions,action_desc,destination,enabled,next_run_hint)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (rule_key) DO NOTHING""",
            (
                r['rule_key'], r['title'], r['trigger_desc'], Jsonb(r['conditions']),
                r['action_desc'], r['destination'], r['enabled'], r['next_run_hint'],
            ),
        )
    return [dict(row) for row in db.execute('SELECT * FROM automation_rules ORDER BY rule_key').fetchall()]


def is_rule_enabled(db, rule_key):
    if not database.has_os_schema(db):
        return True
    ensure_rules(db)
    row = db.execute('SELECT enabled FROM automation_rules WHERE rule_key=%s', (rule_key,)).fetchone()
    return bool(row and row['enabled'])


def inbox_kind_eligible(db, kind):
    rkey = INBOX_RULE_MAP.get(kind)
    if not rkey or not database.has_os_schema(db):
        return True
    return is_rule_enabled(db, rkey)


def sunday_review_eligibility(db, cfg, ts):
    if isinstance(ts, str):
        ts = study_timer.parse_ts(ts)
    if database.has_os_schema(db) and not is_rule_enabled(db, 'sunday_6pm_review'):
        return dict(eligible=False, sunday='', already_ran=False, reason='Rule sunday_6pm_review is paused.')
    if not (cfg.get('weekly') and not cfg.get('paused') and cfg.get('mode') != 'local_only' and 'review' in cfg.get('enable', ())):
        return dict(eligible=False, sunday='', already_ran=False, reason='Weekly review dispatch is disabled or paused.')
    if not ((ts.weekday() == 6 and ts.hour >= 18) or ts.weekday() == 0):
        return dict(eligible=False, sunday='', already_ran=False, reason='Outside Sunday >=18:00 IST / Monday catch-up window.')
    sunday = (ts.date() - timedelta(days=1 if ts.weekday() == 0 else 0)).isoformat()
    already = bool(db.execute('SELECT 1 FROM ticks WHERE day=%s', (sunday,)).fetchone())
    if already:
        return dict(eligible=False, sunday=sunday, already_ran=True, reason=f'Sunday review for {sunday} already ran (single-run guard active).')
    return dict(eligible=True, sunday=sunday, already_ran=False, reason=f'Sunday 18:00 IST review eligible for week ending {sunday}.')


def should_schedule_48h_metrics(db, work_id, new_stage, prev_stage):
    if not database.has_os_schema(db) or new_stage != 'Published' or prev_stage == 'Published':
        return False
    if not is_rule_enabled(db, 'published_48h_metrics'):
        return False
    existing = db.execute("SELECT 1 FROM schedule_slots WHERE work_id=%s AND slot_kind='metrics_48h'", (work_id,)).fetchone()
    return not bool(existing)


def _periodic_checkin_eligible(rules_map, rule_key, min_hour, ts):
    rule = rules_map.get(rule_key)
    if not rule or not rule.get('enabled') or ts.hour < min_hour:
        return False
    today_str = ts.date().isoformat()
    last_day = study_timer.parse_ts(rule['last_run_at']).date().isoformat() if rule.get('last_run_at') else ''
    return last_day != today_str


def set_rule_enabled(db, rule_key, enabled):
    if not database.has_os_schema(db):
        raise ValueError('Apply migration 008 to manage automation rules.')
    ensure_rules(db)
    updated = db.execute(
        'UPDATE automation_rules SET enabled=%s WHERE rule_key=%s',
        (1 if enabled else 0, rule_key),
    ).rowcount
    if not updated:
        raise ValueError('Unknown rule key.')


def record_rule_outcome(db, rule_key, outcome, now=None):
    if not database.has_os_schema(db):
        return
    ts = (study_timer.parse_ts(now) if now is not None else study_timer.now_ist()).isoformat(timespec='seconds')
    db.execute(
        'UPDATE automation_rules SET last_run_at=%s,last_outcome=%s WHERE rule_key=%s',
        (ts, str(outcome)[:240], rule_key),
    )


def evaluate_periodic_rules(db, cfg, now=None, dry_run=False):
    """Evaluate 7am morning, 9pm evening, and overdue slot transitions with at most 1 catch-up per period."""
    ts = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    today_str = ts.date().isoformat()
    actions = []
    if not database.has_os_schema(db):
        return actions
    rules_map = {r['rule_key']: r for r in ensure_rules(db)}

    # 1. Mark past Planned slots as Overdue locally (0 AI calls)
    overdue_rows = db.execute(
        "SELECT id,title,starts_at FROM schedule_slots WHERE status='Planned' AND starts_at + (duration_minutes || ' minutes')::interval < %s",
        (ts.isoformat(timespec='seconds'),),
    ).fetchall()
    if overdue_rows:
        actions.append(f"Mark {len(overdue_rows)} elapsed planned slot(s) as Overdue.")
        if not dry_run:
            for s in overdue_rows:
                db.execute("UPDATE schedule_slots SET status='Overdue' WHERE id=%s", (s['id'],))

    # 2. Morning 07:00 IST catch-up (once per calendar day in IST)
    if _periodic_checkin_eligible(rules_map, 'morning_7am_plan', 7, ts):
        due_cards = db.execute('SELECT count(*) AS n FROM cards WHERE due<=%s', (today_str,)).fetchone()['n']
        msg = f'Morning catch-up ({today_str}): {due_cards} recall card(s) due, local agenda ready (0 AI calls).'
        actions.append(msg)
        if not dry_run:
            record_rule_outcome(db, 'morning_7am_plan', msg, now=ts)

    # 3. Evening 21:00 IST short check-in (once per calendar day in IST)
    if _periodic_checkin_eligible(rules_map, 'evening_9pm_checkin', 21, ts):
        open_slots = db.execute(
            "SELECT count(*) AS n FROM schedule_slots WHERE status IN ('Planned','Overdue') AND starts_at::date=%s",
            (today_str,),
        ).fetchone()['n']
        msg = f'Evening check-in ({today_str}): {open_slots} remaining/overdue slot(s) flagged on Today.'
        actions.append(msg)
        if not dry_run:
            record_rule_outcome(db, 'evening_9pm_checkin', msg, now=ts)

    # 4. Shared inbox eligibility preview (dry-run only; live execution runs via engine.scan using the exact same helper)
    if dry_run and not database.is_cloud():
        import engine
        inbox_items, _ = engine.eligible_inbox_items(db)
        for kind, rkey, fpath, _, _ in inbox_items:
            actions.append(f'Inbox rule ({rkey}) eligible: {fpath.name} ready to queue {kind.title()} draft.')

    # 5. Shared Sunday 6:00 PM IST / Monday catch-up review eligibility check
    sun_check = sunday_review_eligibility(db, cfg, ts)
    if sun_check['eligible']:
        actions.append(sun_check['reason'])
    elif dry_run and sun_check.get('already_ran'):
        actions.append(sun_check['reason'])

    if quiet := in_quiet_hours(ts, cfg.get('quiet_hours', '23:00-06:30')):
        actions.append(f"Quiet hours active ({cfg.get('quiet_hours', '23:00-06:30')} IST): non-urgent notifications suppressed.")
    return actions
