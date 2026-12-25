from pathlib import Path
import json
import database, engine, study_timer
from contracts import display
from workflows import classify_goal_match

def jobs(db,form,field,h,args=None,form_data=None):
    from app import summary
    args=args or {}
    form_data=form_data or {}
    now_dt=study_timer.now_ist()
    cfg=engine.effective_settings(db)
    wstat=engine.worker_status(db,now=now_dt)
    sync=engine.control_sync_status(db,now=now_dt)
    today=now_dt.date()
    has_os=database.has_os_schema(db)
    count=db.execute("SELECT count(*) AS n FROM calls WHERE day=%s",(today,)).fetchone()['n']
    holds=db.execute("SELECT count(*) AS n FROM validation_holds WHERE day=%s",(today,)).fetchone()['n']
    succ_calls=0
    fail_calls=0
    if has_os:
        succ_calls=db.execute("SELECT count(*) AS n FROM calls WHERE day=%s AND outcome='succeeded'",(today,)).fetchone()['n']
        fail_calls=db.execute("SELECT count(*) AS n FROM calls WHERE day=%s AND outcome='failed'",(today,)).fetchone()['n']
    enabled=', '.join(cfg['enable']) or 'None (AI off)'

    if database.is_cloud():
        if wstat['health']=='recent_contact':
            status_label=f'Mac worker active · Mode: {cfg["mode"]} · Enabled: {enabled}'
            badge='<span class="tag">Worker online</span>'
        elif wstat['health']=='paused':
            status_label=f'Mac worker paused ({cfg["mode"]}) · Enabled: {enabled}'
            badge='<span class="tag warn">AI paused</span>'
        elif wstat['health']=='overdue':
            status_label=f'Mac worker offline or delayed · Enabled: {enabled}'
            badge='<span class="tag warn">Worker delayed</span>'
        else:
            status_label='Mac worker not yet seen · Run python3 manage.py run on your Mac'
            badge='<span class="tag warn">No heartbeat yet</span>'
    else:
        status_label=f'Mode: {cfg["mode"]} · Enabled · {enabled}'
        badge='<span class="tag">Local dashboard</span>'

    seen_bits=[]
    if wstat['last_seen_ist']:
        seen_bits.append(f"Last contact {wstat['last_seen_ist']} (worker v{wstat['version'] or engine.VERSION})")
    else:
        seen_bits.append('No worker heartbeat recorded yet')
    if wstat.get('last_success_ist'):
        seen_bits.append(f"Last success {wstat['last_success_ist']}")
    seen_bits.append(f"Poll interval {wstat.get('poll_interval',900)//60}m · Pending queue {wstat.get('pending_count',0)}")

    route_summary=', '.join(f"{k.title()}→{cfg['route'][k]}" for k in engine.rules)
    outcome_note=f'<br><small>Outcomes: {succ_calls} succeeded, {fail_calls} failed' + (f', {holds} local validation hold(s) (0 provider calls used)' if holds else '') + '</small>' if (has_os or holds) else ''
    ack_line=(
        f'<br><span class="tag warn">Pending Mac worker acknowledgement (rev #{sync["requested_revision"]})</span> '
        f'<small>New pause/cap applies before the next job claim; any in-flight call already running may finish.</small>'
        if sync.get('pending_ack') else ''
    )

    html=f"""<section class="tinted"><div class="split"><b>{h(status_label)}</b><div><b>{count} / {cfg['daily_limit']} provider invocations today (IST)</b>{outcome_note}</div></div>
    <p>{badge} <small>Web v{h(engine.VERSION)} · {h(' · '.join(seen_bits))} · Effective worker routes: {h(route_summary)}</small>{ack_line}</p>
    <small>App cap limits model launches per IST day (not a dollar or token guarantee). Pausing holds new claims before each job while in-flight work may finish. Enabled queues send your source only to the requested provider; route mismatches pause for your approval.</small></section>"""

    selected_kind=form_data.get('kind','') if form_data.get('action')=='submit' else ''
    saved_source=form_data.get('source','') if form_data.get('action')=='submit' else ''
    review_ctx_len=len(summary(db)+'\nAvailability and reflection\n')
    review_avail=max(1,24000-review_ctx_len)
    eff_max=review_avail if selected_kind=='review' else 24000
    init_rem=max(0,eff_max-len(saved_source))

    opts=''.join(
        f'<option value="{k}" {"selected" if k==selected_kind else ""}>{k.title()} · {h(cfg["route"][k])}</option>'
        for k in engine.rules
    )
    route_inputs=''.join(
        f'<input type="hidden" name="route_{k}" value="{h(cfg["route"][k])}">'
        for k in engine.rules
    )
    html+='<section><h2>New job</h2>'+form('submit')+route_inputs+'<label>Workflow<select name="kind" id="job-kind">'+opts+'</select></label>'
    html+=(
        f'<label>Source material, feature brief, reel idea or weekly availability'
        f'<textarea id="job-source" name="source" rows="5" maxlength="{eff_max}" required>{h(saved_source)}</textarea></label>'
        f'<p><small id="job-limit-note" data-max="24000" data-review-ctx="{review_ctx_len}">'
        f'<span id="job-char-remaining">{init_rem:,}</span> of <span id="job-char-max">{eff_max:,}</span> characters remaining · '
        f'Review prepends {review_ctx_len:,} characters of 7-day context ({review_avail:,} characters available for your reflection).'
        f'</small></p>'
        f'<label class="choice"><input type="checkbox" name="auto_split" id="job-autosplit" value="1"><span>Safe-split long Study lectures (&gt;24,000 characters) by page/heading instead of truncating</span></label>'
    )
    html+='<button>Queue job</button></form></section>'

    if not database.is_cloud():
        err=engine.BASE/'outbox'/'inbox-errors.txt'
        if err.exists() and err.read_text(): html+='<section><pre>'+h(err.read_text())+'</pre></section>'

    open_goals=[dict(r) for r in db.execute("SELECT * FROM goals WHERE done=0 ORDER BY priority DESC,id")]
    active_slots_used=min(3,sum(1 for g in open_goals if g.get('priority',1)==1))
    free_slots=max(0,3-active_slots_used)
    open_id=int(args.get('open',0) or 0)

    for job in db.execute("SELECT * FROM jobs ORDER BY demo, id DESC"):
        i=job['id']
        state=job['state']
        req_prov=job.get('requested_provider') or job['provider']
        exec_prov=job.get('executed_provider') or (job['provider'] if state in ('Draft','Accepted','Running','Sample') else '')
        cfg_ver=job.get('config_version') or ''
        ver_note=f' · Config {cfg_ver}' if cfg_ver else ''
        if exec_prov and exec_prov!=req_prov:
            prov_title=f'{req_prov} → {exec_prov}'
            prov_meta=f'Requested: {req_prov} · Executed: {exec_prov} (approved reroute){ver_note}'
        elif exec_prov:
            prov_title=exec_prov
            prov_meta=f'Requested: {req_prov} · Executed: {exec_prov}{ver_note}'
        else:
            prov_title=req_prov
            prov_meta=f'Requested: {req_prov} · Executed: pending{ver_note}'

        is_open=' open' if open_id==i else ''
        st_cls='tag warn' if state in ('Paused','UnknownOutcome','Failed','NeedsInput') else 'tag'
        html+=f"""<section id="job-{i}"><div class="split"><h2>#{i} · {h(job['kind'].title())} · {h(prov_title)}</h2><span class="{st_cls}">{h(state)}</span></div>
        <small>{h(prov_meta)}</small>
        <details><summary>Source · {h(job['created'])}</summary><pre>{h(job['source'])}</pre></details>"""
        parsed_result=json.loads(job['result']) if job['result'] else None
        if parsed_result:
            html+=f'<details{is_open}><summary>Read draft</summary><pre>'+h(display(parsed_result))+'</pre></details>'
        if job['detail']: html+='<p>'+h(job['detail'])+'</p>'

        # Per-item Study draft approval (cards + MCQs)
        if state=='Draft' and job['kind']=='study' and not job['demo'] and parsed_result:
            html+='<div class="notice"><b>Select verified Study items to approve</b>'
            html+=form('accept',i)+'<input type="hidden" name="study_preview" value="1">'
            for cidx,card_obj in enumerate(parsed_result.get('cards') or ()):
                cite_badge=f' <span class="tag">{h(card_obj["page"])}</span>' if card_obj.get('page') else ''
                html+=(
                    f'<label class="choice"><input type="checkbox" name="card_idx" value="{cidx}" checked>'
                    f'<span><b>Card {cidx+1}:</b> {h(card_obj["question"])}{cite_badge}<br>'
                    f'<small>Answer: {h(card_obj["answer"])} · Quote: "{h(card_obj["quote"])}"</small></span></label>'
                )
            for midx,mcq_obj in enumerate(parsed_result.get('mcqs') or ()):
                html+=(
                    f'<label class="choice"><input type="checkbox" name="mcq_idx" value="{midx}" checked>'
                    f'<span><b>MCQ {midx+1}:</b> {h(mcq_obj["question"])} '
                    f'<small>(Key: Option {h(mcq_obj["correct_option"])})</small></span></label>'
                )
            html+='<button>Approve selected Study items</button></form></div>'
            html+='<div class="row">'+form('dismiss',i)+'<button class="alt">Dismiss</button></form></div></section>'
            continue

        # Per-goal Merge / Keep / Defer / Skip preview on Review drafts
        if state=='Draft' and job['kind']=='review' and not job['demo'] and parsed_result:
            html+='<div class="notice"><b>Preview commitments before accepting</b>'
            html+=f'<p><small>Open top-3 priority slots available: {free_slots} of 3 (extra selections park safely in Backlog; exact duplicates are skipped).</small></p>'
            html+=form('accept',i)+'<input type="hidden" name="goal_preview" value="1">'
            for idx,g_text in enumerate(parsed_result.get('goals') or ()):
                match_kind,matched=classify_goal_match(g_text,open_goals)
                if match_kind=='exact':
                    checked=''
                    default_act='skip'
                    note='<span class="tag">Already open · duplicate skipped</span>'
                elif match_kind=='overlap':
                    checked='checked'
                    default_act='merge'
                    note=f'<span class="tag warn">Overlaps "{h(matched["title"])}"</span>'
                else:
                    checked='checked'
                    default_act='keep'
                    note='<span class="tag">New commitment</span>'
                sel=(
                    f'<select name="goal_act_{idx}" style="width:auto;margin-left:8px">'
                    f'<option value="keep" {"selected" if default_act=="keep" else ""}>Keep</option>'
                    f'<option value="merge" {"selected" if default_act=="merge" else ""}>Merge / keep</option>'
                    f'<option value="defer" {"selected" if default_act=="defer" else ""}>Defer to backlog</option>'
                    f'<option value="skip" {"selected" if default_act=="skip" else ""}>Skip</option>'
                    f'</select>'
                )
                html+=(
                    f'<div class="split" style="margin:8px 0"><label class="choice" style="margin:0">'
                    f'<input type="checkbox" name="goal_idx" value="{idx}" {checked}>'
                    f'<span>{h(g_text)} {note}</span></label>{sel}</div>'
                )
            html+='<button>Approve review &amp; apply decisions</button></form></div>'
            html+='<div class="row">'+form('dismiss',i)+'<button class="alt">Dismiss</button></form></div></section>'
            continue

        html+='<div class="row">'
        if state=='Draft': html+=form('accept',i)+'<button>Approve and import</button></form>'
        if state in ('Paused','UnknownOutcome','Failed'):
            worker_prov=engine._mac_allowed_provider(db,job['kind'])
            if state=='Paused' and not job['demo'] and 'Route conflict' in (job.get('detail') or ''):
                html+=form('approve_route',i)+f'<button>Approve switch to {h(worker_prov)} &amp; queue</button></form>'
                html+='<a class="btn alt" href="/rules">Change preference in Rules</a>'
                html+=form('cancel',i)+'<button class="alt">Cancel job</button></form>'
            retry_lbl='Confirm &amp; retry (outcome was unknown)' if state=='UnknownOutcome' else 'Queue again'
            html+=form('retry',i)+f'<button class="alt">{retry_lbl}</button></form>'
        if state in {'Paused','Queued','Draft','UnknownOutcome','Failed','NeedsInput','Sample'}:
            html+=form('dismiss',i)+'<button class="alt">Dismiss</button></form>'
        html+='</div></section>'
    return html

def checklist(db,form,h):
    done={r['task'] for r in db.execute('SELECT task FROM checks')}
    lines=(engine.BASE/'TASKS.md').read_text().splitlines()
    total=sum(l.startswith('- [ ] ') for l in lines)
    html=f'<p>{len(done)} of {total} checks completed · Tick a row after you verify it.</p>'
    for line in lines:
        if line.startswith('## '):
            html+=('<section><h2>'+h(line[3:])+'</h2>') if '<section>' not in html else '</section><section><h2>'+h(line[3:])+'</h2>'
        if line.startswith('- [ ] '):
            key,text=line[6:].split(' ',1)
            html+=f'<article id="{h(key)}">'+form('check')+f'<input type="hidden" name="task" value="{h(key)}"><button class="{"alt" if key in done else ""}">{"✓ " if key in done else ""}{h(key)}</button> {h(text)}</form></article>'
    return html+'</section>'
