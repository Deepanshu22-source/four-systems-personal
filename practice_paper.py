"""H04: Interactive timed weekly practice paper (Writing -> Reviewing -> Graded)."""
from datetime import timedelta
from psycopg.types.json import Jsonb
import database, study_timer
from workflows import next_review


def select_practice_cards(db, today=None, limit=10):
    day = today or study_timer.today_ist()
    start = (day - timedelta(days=6)).isoformat()
    if database.has_os_schema(db):
        return [dict(r) for r in db.execute(
            """SELECT c.id, c.topic, c.question, c.miss_count,
                      sum(CASE WHEN a.correct=0 AND a.day>=%s THEN 1 ELSE 0 END) AS errors
               FROM cards c LEFT JOIN attempts a ON a.card=c.id
               GROUP BY c.id
               ORDER BY errors DESC, c.miss_count DESC, c.due ASC, c.id ASC
               LIMIT %s""",
            (start, limit),
        ).fetchall()]
    return [dict(r) for r in db.execute(
        """SELECT c.id, c.topic, c.question,
                  sum(CASE WHEN a.correct=0 AND a.day>=%s THEN 1 ELSE 0 END) AS errors
           FROM cards c LEFT JOIN attempts a ON a.card=c.id
           GROUP BY c.id ORDER BY errors DESC, c.due, c.id LIMIT %s""",
        (start, limit),
    ).fetchall()]


def start_paper(db, now=None):
    if db.execute("SELECT 1 FROM practice_papers WHERE state IN ('Writing','Reviewing')").fetchone():
        raise ValueError('Finish or grade the active practice paper before starting a new one.')
    ts = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    cards = select_practice_cards(db, today=ts.date())
    if not cards:
        raise ValueError('Save at least one recall card before starting a practice paper.')
    ids = [c['id'] for c in cards]
    row = db.execute(
        'INSERT INTO practice_papers(state,started_at,card_ids,total) VALUES(%s,%s,%s,%s) RETURNING id',
        ('Writing', ts.isoformat(timespec='seconds'), Jsonb(ids), len(ids)),
    ).fetchone()
    return row['id']


def finish_writing(db, paper_id, form_data, now=None):
    paper = db.execute('SELECT * FROM practice_papers WHERE id=%s FOR UPDATE', (paper_id,)).fetchone()
    if not paper or paper['state'] != 'Writing':
        raise ValueError('Practice paper is not in the writing stage.')
    ts = study_timer.parse_ts(now) if now is not None else study_timer.now_ist()
    started = study_timer.parse_ts(paper['started_at'])
    if ts < started:
        raise ValueError('Submission time cannot precede start time.')
    elapsed = int((ts - started).total_seconds())
    responses = {}
    for cid in paper['card_ids']:
        key = f'response_{cid}'
        responses[str(cid)] = str(form_data.get(key, '')).strip()
    db.execute(
        "UPDATE practice_papers SET state='Reviewing',submitted_at=%s,duration_seconds=%s,responses=%s WHERE id=%s",
        (ts.isoformat(timespec='seconds'), elapsed, Jsonb(responses), paper_id),
    )
    return elapsed


def grade_paper(db, paper_id, form_data, today=None):
    paper = db.execute('SELECT * FROM practice_papers WHERE id=%s FOR UPDATE', (paper_id,)).fetchone()
    if not paper or paper['state'] != 'Reviewing':
        raise ValueError('Finish writing the practice paper before grading.')
    day_obj = today or study_timer.today_ist()
    day = day_obj.isoformat()
    has_os = database.has_os_schema(db)
    grades = {}
    score = 0
    for cid in paper['card_ids']:
        verdict = str(form_data.get(f'grade_{cid}', '')).strip()
        if verdict not in ('yes', 'no'):
            raise ValueError('Mark Got it or Missed it for every question.')
        right = int(verdict == 'yes')
        mistake = str(form_data.get(f'mistake_{cid}', '')).strip()
        written = (paper['responses'] or {}).get(str(cid), '')
        grades[str(cid)] = {'correct': right, 'mistake': mistake}
        score += right
        card = db.execute('SELECT * FROM cards WHERE id=%s FOR UPDATE', (cid,)).fetchone()
        if card and card['due'] <= day:
            streak, due = next_review(day_obj, bool(right), card['streak'])
            if has_os:
                db.execute(
                    "INSERT INTO attempts(card,day,correct,mistake,score_origin,own_attempt) VALUES(%s,%s,%s,%s,'self',%s)",
                    (cid, day, right, mistake, written),
                )
                if not right:
                    db.execute(
                        'UPDATE cards SET streak=%s,due=%s,miss_count=miss_count+1,last_misconception=%s WHERE id=%s',
                        (streak, due, mistake or card.get('last_misconception', ''), cid),
                    )
                else:
                    db.execute('UPDATE cards SET streak=%s,due=%s WHERE id=%s', (streak, due, cid))
            else:
                db.execute(
                    'INSERT INTO attempts(card,day,correct,mistake) VALUES(%s,%s,%s,%s)',
                    (cid, day, right, mistake),
                )
                db.execute('UPDATE cards SET streak=%s,due=%s WHERE id=%s', (streak, due, cid))
    db.execute(
        "UPDATE practice_papers SET state='Graded',grades=%s,score=%s WHERE id=%s",
        (Jsonb(grades), score, paper_id),
    )
    return score, paper['total']
