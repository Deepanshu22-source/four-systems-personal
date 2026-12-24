from pathlib import Path
import json
import database, engine, study_timer
from contracts import display
from workflows import classify_goal_match

def jobs(db,form,field,h,args=None,form_data=None):
    from app import summary
    args=args or {}
    form_data=form_data or {}
    cfg=engine.effective_settings(db)
    wstat=engine.worker_status(db)
    today=study_timer.today_ist()
    count=db.execute("SELECT count(*) AS n FROM calls WHERE day=%s",(today,)).fetchone()['n']
    holds=db.execute("SELECT count(*) AS n FROM validation_holds WHERE day=%s",(today,)).fetchone()['n']
    enabled=', '.join(cfg['enable']) or 'None (AI off)'

    if database.is_cloud():
        if wstat['state']=='online':
            status_label=f'Mac worker active · Enabled: {enabled}'
            badge='<span class="tag">Worker online</span>'
        elif wstat['state']=='stale':
            status_label=f'Mac worker offline or delayed · Enabled: {enabled}'
            badge='<span class="tag warn">Worker delayed</span>'
        else:
            status_label='Mac worker not yet seen · Run python3 manage.py run on your Mac'
            badge='<span class="tag warn">No heartbeat yet</span>'
    else:
        status_label=f'Enabled · {enabled}'
        badge='<span class="tag">Local dashboard</span>'

    seen_note=(
        f"Last seen {wstat['last_seen_ist']} (worker v{wstat['version'] or engine.VERSION})"
        if wstat['last_seen_ist']
        else 'No worker heartbeat recorded yet'
    )
    route_summary=', '.join(f"{k.title()}→{cfg['route'][k]}" for k in engine.rules)
    hold_note=(
        f'<br><small>{holds} local validation hold(s) today (0 provider calls used)</small>'
        if holds else ''
    )

    html=f"""<section class="tinted"><div class="split"><b>{h(status_label)}</b><div><b>{count} / {cfg['daily_limit']} provider invocations today (IST)</b>{hold_note}</div></div>
    <p>{badge} <small>Web v{h(engine.VERSION)} · {h(seen_note)} · Effective worker routes: {h(route_summary)}</small></p>
    <small>All submissions are stored in Supabase. Enabled queues send your source to the requested provider only; route mismatches pause for your approval. Keep private details and keys out.</small></section>"""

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
        if exec_prov and exec_prov!=req_prov:
            prov_title=f'{req_prov} → {exec_prov}'
            prov_meta=f'Requested: {req_prov} · Executed: {exec_prov} (approved reroute)'
        elif exec_prov:
            prov_title=exec_prov
            prov_meta=f'Requested: {req_prov} · Executed: {exec_prov}'
        else:
            prov_title=req_prov
            prov_meta=f'Requested: {req_prov} · Executed: pending'

        is_open=' open' if open_id==i else ''
        html+=f"""<section id="job-{i}"><div class="split"><h2>#{i} · {h(job['kind'].title())} · {h(prov_title)}</h2><span class="tag">{h(state)}</span></div>
        <small>{h(prov_meta)}</small>
        <details><summary>Source · {h(job['created'])}</summary><pre>{h(job['source'])}</pre></details>"""
        parsed_result=json.loads(job['result']) if job['result'] else None
        if parsed_result:
            html+=f'<details{is_open}><summary>Read draft</summary><pre>'+h(display(parsed_result))+'</pre></details>'
        if job['detail']: html+='<p>'+h(job['detail'])+'</p>'

        if state=='Draft' and job['kind']=='review' and not job['demo'] and parsed_result:
            html+='<div class="notice"><b>Preview commitments before accepting</b>'
            html+=f'<p><small>Open top-3 priority slots available: {free_slots} of 3 (extra selections park safely in Backlog; exact duplicates are skipped).</small></p>'
            html+=form('accept',i)+'<input type="hidden" name="goal_preview" value="1">'
            for idx,g_text in enumerate(parsed_result.get('goals') or ()):
                match_kind,matched=classify_goal_match(g_text,open_goals)
                if match_kind=='exact':
                    checked=''
                    note='<span class="tag">Already open · duplicate skipped</span>'
                elif match_kind=='overlap':
                    checked='checked'
                    note=f'<span class="tag warn">Overlaps "{h(matched["title"])}"</span>'
                else:
                    checked='checked'
                    note='<span class="tag">New commitment</span>'
                html+=(
                    f'<label class="choice"><input type="checkbox" name="goal_idx" value="{idx}" {checked}>'
                    f'<span>{h(g_text)} {note}</span></label>'
                )
            html+='<button>Approve review &amp; merge selected</button></form></div>'
            html+='<div class="row">'+form('dismiss',i)+'<button class="alt">Dismiss</button></form></div></section>'
            continue

        html+='<div class="row">'
        if state=='Draft': html+=form('accept',i)+'<button>Approve and import</button></form>'
        if state=='Paused':
            worker_prov=cfg['route'][job['kind']]
            if not job['demo'] and worker_prov!=req_prov and 'Route conflict' in (job.get('detail') or ''):
                html+=form('approve_route',i)+f'<button>Approve switch to {h(worker_prov)} &amp; queue</button></form>'
            html+=form('retry',i)+'<button class="alt">Queue again</button></form>'
        if state in {'Paused','Queued','Draft','Sample'}: html+=form('dismiss',i)+'<button class="alt">Dismiss</button></form>'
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
