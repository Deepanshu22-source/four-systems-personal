from pathlib import Path
import json, datetime
import database, engine
from contracts import display

def jobs(db,form,field,h):
    cfg=engine.settings()
    if database.is_cloud():
        status_label='Cloud & mobile queue · Dispatched by your Mac worker'
    else:
        enabled=', '.join(cfg['enable']) or 'None (AI off)'
        status_label=f'Enabled · {enabled}'
    count=db.execute("SELECT count(*) AS n FROM calls WHERE day=%s",(datetime.date.today(),)).fetchone()['n']
    html=f"""<section class="tinted"><div class="split"><b>{h(status_label)}</b><b>{count} / {cfg['daily_limit']} daily attempts</b></div>
    <p>Submit a job or drop a file into its inbox. Run python3 manage.py run or enable the Mac scheduler. Refresh for results.</p>
    <small>All submissions are stored in Supabase. Enabled queues send your source to the assigned provider. Review includes your last seven days. Keep private details and keys out.</small></section>"""
    opts=''.join(f'<option value="{k}">{k.title()} · {h(cfg["route"][k])}</option>' for k in engine.rules)
    html+='<section><h2>New job</h2>'+form('submit')+'<label>Workflow<select name="kind">'+opts+'</select></label>'
    html+=field('source','Source material, feature brief, reel idea or weekly availability',lines=5,needed=True)
    html+='<button>Queue job</button></form></section>'
    err=engine.BASE/'outbox'/'inbox-errors.txt'
    if err.exists() and err.read_text(): html+='<section><pre>'+h(err.read_text())+'</pre></section>'
    for job in db.execute("SELECT * FROM jobs ORDER BY demo, id DESC"):
        i=job['id']
        state=job['state']
        provider=cfg['route'][job['kind']] if state=='Queued' else job['provider']
        html+=f"""<section><div class="split"><h2>#{i} · {h(job['kind'].title())} · {h(provider)}</h2><span class="tag">{h(state)}</span></div>
        <details><summary>Source · {h(job['created'])}</summary><pre>{h(job['source'])}</pre></details>"""
        if job['result']:
            html+='<details><summary>Read draft</summary><pre>'+h(display(json.loads(job['result'])))+'</pre></details>'
        if job['detail']: html+='<p>'+h(job['detail'])+'</p>'
        html+='<div class="row">'
        if state=='Draft': html+=form('accept',i)+'<button>Approve and import</button></form>'
        if state=='Paused': html+=form('retry',i)+'<button>Queue again</button></form>'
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
