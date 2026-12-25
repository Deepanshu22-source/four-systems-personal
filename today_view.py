"""Mobile-first Today home screen (/today) and Automation Rules screen (/rules)."""
import json
import database, engine, omnibox, rules_engine, study_timer
from contracts import display


def _greeting_ist(now_dt):
    hr = now_dt.hour
    if hr < 12:
        return 'Good morning, Deepanshu'
    if hr < 17:
        return 'Good afternoon, Deepanshu'
    return 'Good evening, Deepanshu'


def _worker_pill(wstat, cfg, h, sync=None):
    health = wstat.get('health', 'never_connected')
    mode_labels = {
        'local_only': 'Local only (0 live AI calls)',
        'antigravity_only': 'Antigravity only (agy)',
        'custom': 'Custom routing',
    }
    mlabel = mode_labels.get(cfg.get('mode', 'local_only'), cfg.get('mode', 'local_only'))
    pending = wstat.get('pending_count', 0)
    ack_note = ' · Pending Mac worker acknowledgement' if (sync and sync.get('pending_ack')) else ''
    if not database.is_cloud():
        if cfg.get('paused') or cfg.get('mode') == 'local_only':
            return f'<span class="tag warn">AI paused · {h(mlabel)}</span> <small>{pending} queued{h(ack_note)}</small>'
        return f'<span class="tag">Local Mac · {h(mlabel)}</span> <small>{pending} queued{h(ack_note)}</small>'
    if cfg.get('paused') or cfg.get('daily_limit', 4) == 0:
        seen_txt = f'last seen {wstat["last_seen_ist"]}' if wstat.get('last_seen_ist') else 'no worker poll yet'
        return f'<span class="tag warn">AI paused / cap {cfg.get("daily_limit", 0)} ({h(mlabel)})</span> <small>{h(seen_txt)} · {pending} waiting{h(ack_note)}</small>'
    if health == 'recent_contact':
        return f'<span class="tag">Mac worker active</span> <small>{h(mlabel)} · seen {h(wstat["last_seen_ist"])} · {pending} queued{h(ack_note)}</small>'
    if health == 'paused':
        return f'<span class="tag warn">AI paused ({h(mlabel)})</span> <small>seen {h(wstat["last_seen_ist"])} · {pending} waiting{h(ack_note)}</small>'
    if health == 'overdue':
        return f'<span class="tag warn">Mac worker asleep / overdue</span> <small>last seen {h(wstat["last_seen_ist"])} · {pending} queued for wake-up{h(ack_note)}</small>'
    return f'<span class="tag warn">Mac worker never connected</span> <small>{pending} queued{h(ack_note)}</small>'


def render_today(db, form, field, h, args=None, form_data=None):
    args = args or {}
    form_data = form_data or {}
    now_dt = study_timer.now_ist()
    today_str = now_dt.date().isoformat()
    has_os = database.has_os_schema(db)
    cfg = engine.effective_settings(db)
    wstat = engine.worker_status(db, now=now_dt)
    sync = engine.control_sync_status(db, now=now_dt)

    due_cards = [dict(r) for r in db.execute('SELECT id,topic,question,due,course FROM cards WHERE due<=%s ORDER BY due,id', (today_str,)).fetchall()]
    active_timer = db.execute("SELECT * FROM study_sessions WHERE state IN ('Running','Paused') LIMIT 1").fetchone()
    draft_jobs = [dict(r) for r in db.execute("SELECT * FROM jobs WHERE state='Draft' AND demo=0 ORDER BY id DESC").fetchall()]
    attention_jobs = [dict(r) for r in db.execute("SELECT * FROM jobs WHERE state IN ('Paused','UnknownOutcome','NeedsInput') AND demo=0 ORDER BY id DESC").fetchall()]
    recent_accepted = [dict(r) for r in db.execute("SELECT * FROM jobs WHERE state='Accepted' AND demo=0 ORDER BY id DESC LIMIT 4").fetchall()]
    open_goals = [dict(r) for r in db.execute('SELECT * FROM goals WHERE done=0 ORDER BY priority DESC,agenda_order ASC,id ASC').fetchall()]
    top3_goals = [g for g in open_goals if g.get('priority', 1) == 1][:3]

    slots = []
    commands = []
    needs_input_cmds = []
    conflict_cmds = []
    metrics_due_reels = []
    if has_os:
        slots = [dict(r) for r in db.execute(
            "SELECT * FROM schedule_slots WHERE status IN ('Planned','Started','Overdue') ORDER BY starts_at ASC,id ASC LIMIT 8"
        ).fetchall()]
        commands = [dict(r) for r in db.execute('SELECT * FROM commands ORDER BY id DESC LIMIT 6').fetchall()]
        needs_input_cmds = [c for c in commands if c['state'] == 'NeedsInput']
        conflict_cmds = [c for c in commands if (c.get('parsed_plan') or {}).get('conflict')]
        if rules_engine.is_rule_enabled(db, 'published_48h_metrics'):
            metrics_due_reels = [dict(r) for r in db.execute(
                "SELECT id,title,post_id,metrics_due_at FROM work WHERE kind='create' AND stage='Published' "
                "AND views='' AND metrics_due_at IS NOT NULL AND metrics_due_at<=%s",
                (now_dt.isoformat(timespec='seconds'),),
            ).fetchall()]

    # Determine the single clearest primary Next Action (<10 second answer #1)
    if active_timer:
        next_title = f"Continue active study timer: {active_timer['topic']} ({active_timer['state']})"
        next_href, next_cta = '/study#timer', 'Open timer'
    elif needs_input_cmds:
        next_title = f"Attach missing lecture notes for: {needs_input_cmds[0]['active_topic'] or 'recent command'}"
        next_href, next_cta = f"#cmd-{needs_input_cmds[0]['id']}", 'Attach notes'
    elif draft_jobs:
        j0 = draft_jobs[0]
        next_title = f"Review & approve finished {j0['kind'].title()} draft (#{j0['id']})"
        next_href, next_cta = f"/jobs?open={j0['id']}#job-{j0['id']}", 'Review draft'
    elif due_cards:
        next_title = f"Recall {len(due_cards)} due card(s) — starting with {due_cards[0]['topic']}"
        next_href, next_cta = '/study', 'Start recall'
    elif slots:
        s0 = slots[0]
        next_title = f"Upcoming slot: {s0['title']} ({s0['duration_minutes']} min at {study_timer.format_ist(s0['starts_at'])})"
        next_href, next_cta = '#schedule', 'View schedule'
    elif top3_goals:
        next_title = f"Work on priority #1: {top3_goals[0]['title']}"
        next_href, next_cta = '/review', 'Open priorities'
    else:
        next_title = 'Add today’s IITM lecture or start a focused study timer.'
        next_href, next_cta = '#omnibox', 'Enter a command'

    calls_today = db.execute('SELECT count(*) AS n FROM calls WHERE day=%s', (now_dt.date(),)).fetchone()['n']

    # Top status bar + 10-second 3-question summary cards
    top = (
        f'<section class="tinted">'
        f'<div class="split"><div><b>{h(_greeting_ist(now_dt))}</b><br>'
        f'<small>{now_dt:%A, %d %B %Y · %I:%M %p} IST · {calls_today}/{cfg["daily_limit"]} provider launches today</small></div>'
        f'<div>{_worker_pill(wstat, cfg, h, sync=sync)}</div></div>'
        f'<article><div class="split"><div><small><b>1 · WHAT SHOULD I DO NEXT?</b></small><br>'
        f'<b>{h(next_title)}</b></div>'
        f'<a class="btn" href="{h(next_href)}">{h(next_cta)}</a></div></article>'
        f'<div class="row" style="margin-top:12px">'
        f'<a class="btn alt" href="#omnibox">Add lecture</a>'
        f'<a class="btn alt" href="/study#timer">Start study timer</a>'
        f'<a class="btn alt" href="/build">Review my code</a>'
        f'<a class="btn alt" href="/create">Make a reel</a>'
        f'<a class="btn alt" href="/review">Plan my week</a>'
        f'</div></section>'
    )

    # Question 2 (Finished) & Question 3 (Needs approval / attention)
    q2 = '<section><h2>2 · What the assistant finished</h2>'
    if not draft_jobs and not recent_accepted and not slots:
        q2 += '<p><small>Finished AI drafts, reserved study slots, and imported cards/scripts appear here.</small></p>'
    for dj in draft_jobs[:3]:
        q2 += (
            f'<article><div class="split"><span><span class="tag">Draft ready</span> <b>#{dj["id"]} · {h(dj["kind"].title())}</b></span>'
            f'<a class="btn alt" href="/jobs?open={dj["id"]}#job-{dj["id"]}">Open draft</a></div>'
            f'<small>{h(dj["label"])}</small></article>'
        )
    for aj in recent_accepted[:3]:
        dest = {'study': '/study', 'build': '/build', 'create': '/create', 'review': '/review'}[aj['kind']]
        q2 += (
            f'<article><div class="split"><span><span class="tag">Imported</span> <b>#{aj["id"]} · {h(aj["kind"].title())}</b></span>'
            f'<div class="row"><a href="{dest}">Open {h(aj["kind"].title())}</a> · '
            f'<a href="/jobs?open={aj["id"]}#job-{aj["id"]}">Draft</a></div></div></article>'
        )
    q2 += '</section>'

    q3 = '<section><h2>3 · Needs your approval or attention</h2>'
    attention_items = 0
    for c in needs_input_cmds:
        attention_items += 1
        q3 += (
            f'<article><span class="tag warn">Missing notes</span> <b>{h(c["active_topic"])}</b>'
            f'<p><small>Attach lecture notes below to generate your Study questions &amp; Reel draft. Independent schedule steps are already saved.</small></p></article>'
        )
    for c in conflict_cmds:
        conf = (c.get('parsed_plan') or {}).get('conflict') or {}
        attention_items += 1
        q3 += (
            f'<article><span class="tag warn">Schedule conflict</span> <b>{h(c["active_topic"])}</b>'
            f'<p><small>Conflicts with "{h(conf.get("title", ""))}" at {h(conf.get("starts_ist", ""))}. '
            f'Existing slot was kept untouched. Suggested free slot: <b>{h(conf.get("suggested_starts_ist", ""))}</b>.</small></p>'
            f'{form("command_accept_alt", c["id"])}<button class="alt">Book suggested slot ({h(conf.get("suggested_starts_ist", ""))})</button></form></article>'
        )
    for dj in draft_jobs:
        attention_items += 1
        q3 += (
            f'<article><div class="split"><span><b>Approve #{dj["id"]} · {h(dj["kind"].title())}</b></span>'
            f'<div class="row">{form("accept", dj["id"])}<button>Approve</button></form>'
            f'<a class="btn alt" href="/jobs?open={dj["id"]}#job-{dj["id"]}">Inspect</a></div></div></article>'
        )
    for pj in attention_jobs[:4]:
        attention_items += 1
        conflict_actions = ''
        if pj['state'] == 'Paused' and 'Route conflict' in (pj.get('detail') or ''):
            mac_p = engine._mac_allowed_provider(db, pj['kind'])
            conflict_actions = (
                f'{form("approve_route", pj["id"])}<button>Use Mac provider ({h(mac_p)})</button></form>'
                f'<a class="btn alt" href="/rules">Change preference</a>'
                f'{form("cancel", pj["id"])}<button class="alt">Cancel</button></form>'
            )
        q3 += (
            f'<article><span class="tag warn">{h(pj["state"])}</span> <b>Job #{pj["id"]} · {h(pj["kind"].title())}</b>'
            f'<p><small>{h(pj["detail"] or "Held for your review.")}</small></p>'
            f'<div class="row">{conflict_actions}<a class="btn alt" href="/jobs?open={pj["id"]}#job-{pj["id"]}">Resolve in Jobs</a></div></article>'
        )
    if not database.is_cloud():
        inbox_err = engine.BASE / 'outbox' / 'inbox-errors.txt'
        if inbox_err.exists() and inbox_err.read_text(encoding='utf-8').strip():
            attention_items += 1
            q3 += (
                f'<article><span class="tag warn">Inbox file rejected</span> <b>Invalid file in inbox/</b>'
                f'<pre><small>{h(inbox_err.read_text(encoding="utf-8"))}</small></pre></article>'
            )
    for mr in metrics_due_reels:
        attention_items += 1
        q3 += (
            f'<article><span class="tag warn">48h metrics due</span> <b>{h(mr["title"])}</b>'
            f'<p><small>Published 48+ hours ago — import or log views &amp; saves in Create.</small></p>'
            f'<a class="btn alt" href="/create?id={mr["id"]}#analytics">Log 48h metrics</a></article>'
        )
    if due_cards:
        attention_items += 1
        q3 += f'<article><div class="split"><span><b>{len(due_cards)} recall card(s) due today</b></span><a class="btn alt" href="/study">Review cards</a></div></article>'
    if not attention_items:
        q3 += '<p><small>Nothing urgent waiting on your approval right now.</small></p>'
    q3 += '</section>'

    # Omnibox Command Bar (with file upload, editable preview, and DBMS example filler)
    saved_cmd = form_data.get('command_text', '') if form_data.get('action') == 'omnibox' else ''
    saved_notes = form_data.get('notes_text', '') if form_data.get('action') == 'omnibox' else ''
    if args.get('cmd_example') == '1' and not saved_cmd:
        saved_cmd = (
            'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
            'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on the mistake beginners make with LEFT JOIN. '
            'I have 45 minutes tomorrow.'
        )
        saved_notes = (
            'An INNER JOIN returns only rows with matching keys in both tables. '
            'A LEFT JOIN keeps every row from the left table and fills unmatched right columns with NULL. '
            'A common beginner mistake is filtering a right-table column in WHERE (such as WHERE r.score > 0), '
            'which drops NULL rows and silently turns the LEFT JOIN into an INNER JOIN; put right-table predicates in ON instead.'
        )

    last_ctx = omnibox.latest_command_context(db) if has_os else {}
    ctx_hint = (
        f'<small>Active topic remembered for follow-ups (e.g. "make this a reel too"): <b>{h(last_ctx["active_topic"])}</b></small>'
        if last_ctx.get('active_topic') else ''
    )
    omni = (
        f'<section id="omnibox"><div class="split"><h2>One command · Four systems</h2>'
        f'<a href="/today?cmd_example=1#omnibox">Try SQL joins example</a></div>'
        f'<small>Plain English or Hinglish (today/aaj, tomorrow/kal, Sunday, 7 pm / shaam 7 baje in IST). '
        f'Stores your source once, books practice slots even while your Mac sleeps, and never creates unrelated Build jobs.</small>'
        f'{ "<p>" + ctx_hint + "</p>" if ctx_hint else "" }'
        f'<form method="post" action="/save" enctype="multipart/form-data">'
        f'<input type="hidden" name="token" value="{h(form.__closure__[0].cell_contents if getattr(form, "__closure__", None) else "")}">'
    )
    # Use standard form('omnibox') markup upgraded for multipart
    omni = (
        f'<section id="omnibox"><div class="split"><h2>One command · Four systems</h2>'
        f'<a href="/today?cmd_example=1#omnibox">Try SQL joins example</a></div>'
        f'<small>Plain English or Hinglish (today/aaj, tomorrow/kal, Sunday, 7 pm / shaam 7 baje in IST). '
        f'Stores your source once, books practice slots even while your Mac sleeps, and never creates unrelated Build jobs.</small>'
        f'{ "<p>" + ctx_hint + "</p>" if ctx_hint else "" }'
        + form('omnibox').replace('<form method="post" action="/save">', '<form method="post" action="/save" enctype="multipart/form-data">')
        + field('command_text', 'What did you finish or what should we plan?', saved_cmd, lines=3, needed=True,
                hint='I finished DBMS Week 3 on SQL joins. Schedule practice kal shaam 7 baje and draft a 30-second Hinglish reel...')
        + field('notes_text', 'Source notes / lecture excerpt (saved once & shared across linked steps)', saved_notes, lines=4,
                hint='Paste your lecture notes, definitions, or sanitised diff here...')
        + '<label>Or attach private notes file (.txt, .md, text .pdf up to 5 MB — never exposed publicly)'
          '<input type="file" name="source_file" accept=".txt,.md,.pdf,.diff,.patch"></label>'
        + '<div class="row"><button name="submit_mode" value="run">Run plan</button>'
          '<button name="submit_mode" value="preview" class="alt">Preview interpretation first</button></div></form></section>'
    )

    # Top-3 Priorities & Upcoming Schedule Slots
    sched_box = '<section id="schedule"><h2>Today’s priorities &amp; reserved slots</h2>'
    if top3_goals:
        sched_box += '<small><b>Active weekly priorities (max 3)</b></small>'
        for idx, g in enumerate(top3_goals, 1):
            sched_box += f'<article><div class="split"><span><b>{idx}. {h(g["title"])}</b> <span class="tag">{h(g.get("goal_status", "Planned"))}</span></span><a href="/review">Manage</a></div></article>'
    else:
        sched_box += '<p><small>No active weekly priorities chosen yet — add up to three in Review.</small></p>'

    if slots:
        sched_box += '<p style="margin-top:14px"><small><b>Reserved time slots (IST)</b></small></p>'
        for sl in slots:
            st_tag = 'tag warn' if sl['status'] in ('Overdue', 'Blocked') else 'tag'
            sched_box += (
                f'<article><div class="split"><span><b>{h(sl["title"])}</b><br>'
                f'<small>{h(study_timer.format_ist(sl["starts_at"]))} · {sl["duration_minutes"]} min</small></span>'
                f'<div class="row"><span class="{st_tag}">{h(sl["status"])}</span>'
                f'{form("slot_status", sl["id"])}<input type="hidden" name="status" value="Completed"><button class="alt">Done</button></form></div></div></article>'
            )
    sched_box += '</section>'

    # Activity Timeline (Source -> Tasks -> Draft -> Approval -> Result)
    timeline = '<section id="timeline"><h2>Command activity timeline</h2>'
    if not has_os or not commands:
        timeline += '<p><small>Submit one command on the left (or try the SQL joins example) to see Source → Slots → Drafts → Approvals → Results linked in one place.</small></p>'
    for cmd in commands:
        cid = cmd['id']
        plan = cmd.get('parsed_plan') or {}
        c_jobs = [dict(r) for r in db.execute('SELECT id,kind,state,requested_provider,executed_provider,detail FROM jobs WHERE command_id=%s ORDER BY id', (cid,)).fetchall()]
        c_slots = [dict(r) for r in db.execute('SELECT id,title,starts_at,duration_minutes,status FROM schedule_slots WHERE command_id=%s ORDER BY starts_at', (cid,)).fetchall()]
        src_row = db.execute('SELECT id,course,week_label,lecture_title FROM sources WHERE id=%s', (cmd['source_id'],)).fetchone() if cmd.get('source_id') else None

        st_cls = 'tag warn' if cmd['state'] in ('NeedsInput', 'PartialFailure', 'Preview') else 'tag'
        timeline += f'<article id="cmd-{cid}"><div class="split"><b>Command #{cid} · {h(cmd["active_topic"] or "Plan")}</b><span class="{st_cls}">{h(cmd["state"])}</span></div>'
        timeline += f'<p><small>{h(cmd["raw_input"])}</small></p>'

        if cmd['state'] == 'Preview':
            rev = int(plan.get('preview_revision') or 1)
            notes_badge = (
                'Private draft source stored securely on server (not exposed in form fields).'
                if plan.get('has_notes')
                else 'No lecture notes attached yet — confirming reserves conflict-free slots and asks once for notes.'
            )
            timeline += '<div class="notice"><b>Editable plan preview (0 AI launches spent, 0 active slots booked)</b><ul>'
            for op in plan.get('operations') or ():
                timeline += f'<li><small>{h(op)}</small></li>'
            for def_item in plan.get('deferred_tasks') or ():
                timeline += f'<li><small><span class="tag warn">Deferred</span> {h(def_item)}</small></li>'
            timeline += f'</ul><p><small>{h(notes_badge)} · Estimated AI launches when worker runs: {plan.get("estimated_launches", 0)}</small></p>'
            confirm_form = form('omnibox_confirm', cid) + f'<input type="hidden" name="revision" value="{rev}">'
            if plan.get('budget_choice_available'):
                b_mins = plan.get('budget_minutes', 15)
                confirm_form += (
                    f'<p><small><b>{b_mins}-minute budget choice:</b> Both tasks cannot fit without overbooking. Choose which slot to book today:</small></p>'
                    f'<label class="choice"><input type="radio" name="task_choice" value="study" checked>'
                    f'<span>Prioritise {b_mins}m Study practice today (defer Reel review)</span></label>'
                    f'<label class="choice"><input type="radio" name="task_choice" value="create">'
                    f'<span>Prioritise {b_mins}m Reel review today (defer Study practice)</span></label>'
                )
            if plan.get('conflict') and plan['conflict'].get('suggested_starts_ist'):
                p_conf = plan['conflict']
                confirm_form += (
                    f'<p><small><span class="tag warn">Conflict detected</span> Overlaps "{h(p_conf.get("title", ""))}" at {h(p_conf.get("starts_ist", ""))}. '
                    f'Suggested free slot: <b>{h(p_conf.get("suggested_starts_ist", ""))}</b>.</small></p>'
                    f'<div class="row"><button name="use_suggested_slot" value="1">Confirm &amp; book suggested free slot</button>'
                    f'<button class="alt">Confirm &amp; start plan (decide slot later)</button></div></form>'
                )
            else:
                confirm_form += '<button>Confirm &amp; start plan</button></form>'
            timeline += confirm_form + '</div>'

        if src_row:
            s_badge = ' · '.join(x for x in (src_row['course'], src_row['week_label'], src_row['lecture_title']) if x)
            card_cnt = db.execute('SELECT count(*) AS n FROM cards WHERE source_id=%s', (src_row['id'],)).fetchone()['n']
            timeline += f'<p><small><b>1. Source #{src_row["id"]}:</b> {h(s_badge)} (stored once · {card_cnt} approved card(s) linked)</small></p>'

        if cmd['state'] == 'NeedsInput':
            if plan.get('budget_unclear'):
                timeline += (
                    f'<div class="notice"><b>{h(plan.get("budget_prompt") or "Confirm available time budget before booking slots")}</b>'
                    + form('command_supply_budget', cid)
                    + field('budget_minutes', 'Exact available time budget (minutes, 5–480)', hint='15')
                    + '<button>Confirm budget &amp; book slots</button></form></div>'
                )
            if plan.get('missing_notes'):
                notes_button = 'Save notes' if plan.get('budget_unclear') else 'Save notes &amp; queue drafts'
                timeline += (
                    f'<div class="notice"><b>Attach missing notes once to resume Study/Reel generation</b>'
                    + form('command_supply_notes', cid).replace('<form method="post" action="/save">', '<form method="post" action="/save" enctype="multipart/form-data">')
                    + field('notes_text', 'Paste lecture notes', lines=3)
                    + '<label>Or upload notes (.txt, .md, .pdf)<input type="file" name="source_file" accept=".txt,.md,.pdf"></label>'
                    + f'<button>{notes_button}</button></form></div>'
                )

        if c_slots:
            slot_bits = '; '.join(f"{s['title']} ({s['duration_minutes']}m at {study_timer.format_ist(s['starts_at'])})" for s in c_slots)
            timeline += f'<p><small><b>2. Reserved slot(s):</b> {h(slot_bits)}</small></p>'

        if cmd['state'] != 'Preview' and plan.get('deferred_tasks'):
            for def_item in plan['deferred_tasks']:
                timeline += f'<p><small><span class="tag warn">Deferred (budget limit)</span> {h(def_item)}</small></p>'
            if plan.get('budget_choice_available'):
                cur_focus = plan.get('selected_budget_focus') or 'study'
                alt_focus = 'create' if cur_focus == 'study' else 'study'
                alt_lbl = 'Switch reserved slot to Reel review' if alt_focus == 'create' else 'Switch reserved slot to Study practice'
                timeline += (
                    form('command_budget_choice', cid)
                    + f'<input type="hidden" name="task_choice" value="{alt_focus}">'
                    + f'<button class="alt">{alt_lbl}</button></form>'
                )

        if c_jobs:
            timeline += '<p><small><b>3. Linked workflow tasks:</b></small></p>'
            for cj in c_jobs:
                j_tag = 'tag warn' if cj['state'] in ('Paused', 'Failed', 'UnknownOutcome') else 'tag'
                retry_only = ''
                if cj['state'] in ('Paused', 'Failed', 'UnknownOutcome'):
                    retry_only = form('retry', cj['id']) + '<button class="alt">Retry failed step only</button></form>'
                elif cj['state'] == 'Draft':
                    retry_only = form('accept', cj['id']) + '<button>Approve</button></form>'
                dest_link = f'/jobs?open={cj["id"]}#job-{cj["id"]}'
                timeline += (
                    f'<div class="split" style="margin:6px 0"><span><span class="{j_tag}">{h(cj["state"])}</span> '
                    f'<a href="{dest_link}"><b>Job #{cj["id"]} · {h(cj["kind"].title())}</b></a> '
                    f'<small>({h(cj["executed_provider"] or cj["requested_provider"])})</small></span>'
                    f'<div class="row">{retry_only}</div></div>'
                )

        if plan.get('optional_exam_suggestion'):
            timeline += (
                f'<p><small>{h(plan["optional_exam_suggestion"])} '
                f'<a href="/build?example=1">Open Build (optional)</a></small></p>'
            )
        timeline += '</article>'
    timeline += '</section>'

    from app import grid
    return top + grid(q2, q3) + grid(omni, sched_box) + timeline


def render_rules(db, form, field, h, args=None):
    args = args or {}
    now_dt = study_timer.now_ist()
    eff_cfg = engine.effective_settings(db)
    form_cfg = engine.requested_settings(db)
    sync = engine.control_sync_status(db, now=now_dt)
    has_os = database.has_os_schema(db)
    rules_list = rules_engine.ensure_rules(db) if has_os else []
    dry_results = rules_engine.evaluate_periodic_rules(db, eff_cfg, dry_run=True) if (has_os and args.get('dry_run') == '1') else []

    mode_desc = {
        'local_only': 'Local only — deterministic scheduling, flashcards, quizzes, timers, analytics, and templates (0 external AI calls).',
        'antigravity_only': 'Antigravity only — all enabled modules use your personal Google AI Ultra agy CLI (useG1Credits=false, overage=Never).',
        'custom': 'Custom — deliberate client selection per workflow (Codex stays off unless ChatGPT sign-in & credit protection are confirmed).',
    }

    req_summary = (
        f"Mode: {form_cfg['mode']} · Pause: {'On' if form_cfg.get('paused') else 'Off'} · "
        f"Daily cap: {form_cfg['daily_limit']}/day · Enabled: {', '.join(form_cfg['enable']) or 'None'}"
    )
    if sync['requested_present'] and sync['requested_ok']:
        req_line = f"<b>Requested controls (rev #{sync['requested_revision']}):</b> {h(req_summary)} <small>(saved {h(sync['requested_updated_ist'])})</small>"
    elif not sync['requested_ok']:
        req_line = f"<b>Requested controls:</b> <span class=\"tag warn\">Hold</span> {h(sync['requested_error'])}"
    else:
        req_line = f"<b>Requested controls (default/local):</b> {h(req_summary)}"

    if sync['worker_connected']:
        app_p = sync['applied']
        app_en = ', '.join(app_p.get('enable') or ()) or 'None'
        health_note = ' · worker poll overdue / asleep' if sync['worker_health'] == 'overdue' else ''
        applied_line = (
            f"<b>Applied on Mac worker (last poll {h(sync['worker_last_seen_ist'])}{h(health_note)}):</b> "
            f"Mode: {h(app_p.get('mode', 'local_only'))} · Pause: {'On' if app_p.get('paused') else 'Off'} · "
            f"Daily cap: {app_p.get('daily_limit', 0)}/day · Enabled: {h(app_en)} "
            f"<small>(ack rev #{sync['ack_revision']})</small>"
        )
    else:
        applied_line = '<b>Applied on Mac worker:</b> <small>No real Mac worker poll recorded yet (last seen: never).</small>'

    if sync['pending_ack']:
        overdue_warn = ' Mac worker poll is currently overdue / asleep; queued jobs wait until wake-up.' if sync['worker_health'] == 'overdue' else ''
        ack_banner = (
            f'<p><span class="tag warn">Pending Mac worker acknowledgement</span> '
            f'<small>Mac worker will apply revision #{sync["requested_revision"]} before its next job claim (and between queued jobs).{h(overdue_warn)}</small></p>'
        )
    elif sync['requested_present']:
        ack_banner = (
            f'<p><span class="tag">Acknowledged</span> '
            f'<small>Applied on Mac worker at {h(sync["worker_last_seen_ist"])} (revision #{sync["ack_revision"]}).</small></p>'
        )
    else:
        ack_banner = ''

    left = '<section><h2>Provider mode &amp; safety controls</h2>'
    left += f'<p><b>Effective mode:</b> <span class="tag">{h(eff_cfg["mode"])}</span> · Effective pause: <b>{"On" if eff_cfg.get("paused") else "Off"}</b> · Effective cap: <b>{eff_cfg["daily_limit"]}/day</b></p>'
    left += f'<p><small>{h(mode_desc.get(eff_cfg["mode"], ""))}</small></p>'
    left += (
        f'<div class="notice"><small>{req_line}<br>{applied_line}</small>{ack_banner}'
        f'<small><b>Dispatch safety:</b> Pausing or lowering the cap holds all new claims immediately before the next job (including subsequent jobs in one poll); '
        f'any in-flight call already running on your Mac may finish. Lower caps and either pause (local or web) always win; remote settings never enable a module or provider disabled locally.</small></div>'
    )
    left += form('save_mode_controls')
    mode_opts = ''.join(
        f'<option value="{m}" {"selected" if form_cfg["mode"]==m else ""}>{m.replace("_", " ").title()}</option>'
        for m in rules_engine.PROVIDER_MODES
    )
    left += f'<label>Operating mode<select name="mode">{mode_opts}</select></label>'
    left += '<small><b>Enabled AI workflows (ignored in Local only mode; intersected with Mac local permissions):</b></small>'
    for k in engine.rules:
        chk = 'checked' if k in form_cfg['enable'] else ''
        r_prov = form_cfg['route'][k]
        left += (
            f'<div class="split" style="margin:6px 0">'
            f'<label class="choice" style="margin:0"><input type="checkbox" name="enable_kinds" value="{k}" {chk}>'
            f'<span><b>{h(k.title())}</b></span></label>'
            f'<select name="route_{k}" style="width:auto;margin:0">'
            f'<option value="agy" {"selected" if r_prov=="agy" else ""}>agy (Google AI Ultra)</option>'
            f'<option value="codex" {"selected" if r_prov=="codex" else ""}>codex (ChatGPT Plus opt-in)</option>'
            f'</select></div>'
        )
    left += f'<div class="row">{field("daily_limit", "Daily launch cap (0–20)", str(form_cfg["daily_limit"]))}'
    left += f'{field("daily_budget_minutes", "Daily study budget (min)", str(form_cfg.get("daily_budget_minutes", 90)))}</div>'
    left += field('quiet_hours', 'Quiet hours (IST, HH:MM-HH:MM)', form_cfg.get('quiet_hours', '23:00-06:30'))
    pause_chk = 'checked' if form_cfg.get('paused') else ''
    left += f'<label class="choice"><input type="checkbox" name="paused" value="1" {pause_chk}><span><b>Global pause</b> — hold all new AI launches while keeping local features active</span></label>'
    left += '<button>Save automation controls</button></form></section>'

    right = '<section><div class="split"><h2>Automation rules</h2><a class="btn alt" href="/rules?dry_run=1">Run dry-run check</a></div>'
    right += (
        '<small>All rules execute inside this app and your existing Mac worker — no extra background daemons or external notifications are created. '
        '<b>Scope:</b> Pausing a rule stops its automatic trigger (such as <code>inbox/</code> auto-ingestion, scheduled Sunday 6 PM / Monday catch-up reviews, '
        'automatic 48-hour post-publish metric reminders, missed-card paper priority boosts, and 7 AM / 9 PM automatic check-ins) while leaving unconsumed files and weekly ticks untouched. '
        'Explicit manual actions you submit directly in Today, Study, Build, Create, Review or Jobs remain available anytime.</small>'
    )
    if dry_results:
        right += '<div class="notice"><b>Dry-run result (0 database writes, 0 AI launches)</b><ul>'
        for line in dry_results:
            right += f'<li><small>{h(line)}</small></li>'
        right += '</ul></div>'
    for r in rules_list:
        en = bool(r['enabled'])
        last_ist = study_timer.format_ist(r['last_run_at']) if r.get('last_run_at') else 'Never'
        right += (
            f'<article><div class="split"><b>{h(r["title"])}</b>'
            f'<span class="tag{"" if en else " warn"}">{"Enabled" if en else "Paused"}</span></div>'
            f'<p><small><b>Trigger:</b> {h(r["trigger_desc"])}<br>'
            f'<b>Action ({h(r["destination"].title())}):</b> {h(r["action_desc"])}<br>'
            f'<b>Last outcome:</b> {h(r["last_outcome"])} ({h(last_ist)}) · <b>Next:</b> {h(r["next_run_hint"])}</small></p>'
            f'{form("toggle_rule")}<input type="hidden" name="rule_key" value="{h(r["rule_key"])}">'
            f'<input type="hidden" name="enabled" value="{"0" if en else "1"}">'
            f'<button class="alt">{"Disable rule" if en else "Enable rule"}</button></form></article>'
        )
    right += '</section>'

    from app import grid
    return grid(left, right)
