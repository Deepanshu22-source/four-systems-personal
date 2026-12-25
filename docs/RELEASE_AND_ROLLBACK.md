# Four Systems Personal AI OS — Migration, Release, Rollback & Daily Guide

> **Current Status:** All upgrades are tested locally on branch `feat/personal-ai-os` against disposable PostgreSQL 18 clusters (`0` live AI calls during automated tests). Live Vercel Production (`main`) and your production Supabase database remain **untouched** until you explicitly run the release steps below.

---

## 1. Data Privacy Boundary (What Stays on Your Mac vs. Supabase vs. AI CLI)

| Layer | Stored / Sent Data | Never Leaves Your Mac |
| --- | --- | --- |
| **MacBook Air M2 (`~/Projects/FourSystemsSupabase`)** | Original PDFs/files in `inbox/`, rendered `720x1280` `storyboard.mp4` & `card-*.png` in `outbox/`, `settings.json`, `~/.config/four-systems/postgres.json`, plaintext JSON backups, and CLI OAuth sessions (`agy`). | Large PDFs, `.mp4` videos, local Git repositories, test execution, and database/CLI credentials. |
| **Supabase PostgreSQL (`four_systems` private schema)** | Structured cards, quizzes, attempts, timer segments, work items, reel metrics, goals, reviews, command timelines, permitted lecture/diff excerpts (`<=24,000` chars), and SHA-256 web session hashes. | Protected by TLS `verify-full`, `REVOKE ALL FROM PUBLIC, anon, authenticated`, and RLS for `four_systems_app`. |
| **Official `agy` CLI (Google AI Ultra)** | Only the queued `source` excerpt for enabled workflows when your Mac worker runs (`useG1Credits=false`, `toolPermission='strict'`, `--sandbox`, `--mode plan`). | Never receives unrelated records, hidden home folders (`~/.config`, `~/.ssh`, `~/.gemini`), or unapproved route switches. |

---

## 2. Pre-Release Backup & Additive Migration (`008_personal_os.sql`)

Run these commands in your private Terminal on your MacBook Air M2 **only when you are ready to authorise the production upgrade**:

```bash
cd ~/Projects/FourSystemsSupabase
source .venv/bin/activate

# 1. Pause live AI dispatches and take a full pre-upgrade JSON backup (0600 permissions)
python3 manage.py pause
python3 manage.py backup

# 2. Apply additive migration 008_personal_os.sql (preserves all existing rows and all 146 checklist IDs)
python3 setup_db.py --migrate

# 3. Verify all 19 journal tables + restricted four_systems_app login
python3 manage.py dbcheck
```

---

## 3. Dry-Run & Single-Job Owner Smoke Test (₹0 Extra Spend)

Before resuming background scheduling, verify your CLI sign-in, Google AI Ultra `overage = Never` setting, and run the dry-run smoke test:

```bash
# Check CLI versions, agy login, Poppler, and FFmpeg (0 prompts sent)
python3 manage.py doctor

# Dry-run: prints provider destination, mode, today's IST launch count, and payload size (0 launches)
python3 manage.py smoke-test

# Optional 1-job live smoke test (only after confirming Google AI Ultra overage is set to Never):
python3 manage.py resume
python3 manage.py smoke-test --execute --confirmed
```

---

## 4. Authorising Cloud Web Release (GitHub → Vercel)

Once `setup_db.py --migrate` and `manage.py dbcheck` succeed:

```bash
cd ~/Projects/FourSystemsSupabase
git checkout main
git merge --ff-only feat/personal-ai-os
git push origin main
```

Pushing to `main` triggers your connected Vercel project (`four-systems-personal` in `fra1` Frankfurt) to deploy `/today`, `/rules`, and all upgraded workflows to **https://four-systems-personal.vercel.app**.

---

## 5. Pause, Resume & macOS `launchd` Scheduler Controls

```bash
cd ~/Projects/FourSystemsSupabase
source .venv/bin/activate

# Temporarily hold all AI launches while keeping local features & heartbeats running
python3 manage.py pause
python3 manage.py resume

# Switch to Local-only mode (0 external AI calls; deterministic templates & scheduling continue)
python3 manage.py off

# Enable all 4 workflows on Google AI Ultra (Antigravity-only, capped at 4 launches/IST day)
python3 manage.py enable study build create review --antigravity-only --limit 4 --weekly --video --confirmed

# Install, inspect, or remove the 15-minute macOS LaunchAgent
python3 manage.py unschedule
python3 manage.py schedule
launchctl list | grep foursystems
```

---

## 6. Tested Rollback Plan

### Code Rollback (Instant, Zero Data Loss)
Because migration `008_personal_os.sql` is **100% additive** (all new columns have safe defaults and existing columns/constraints are preserved), rolling back the web app or Mac worker to `c1a3219` works immediately without dropping tables:

```bash
cd ~/Projects/FourSystemsSupabase
git checkout c1a3219
# Optional: roll back Vercel production instantaneously via Vercel CLI:
npx --yes vercel rollback
```

### Schema Rollback (Only if you ever want to remove `008` objects)
Run only after backing up `sources`, `commands`, `schedule_slots`, and `automation_rules` via `python3 manage.py backup`:

```sql
SET LOCAL search_path TO four_systems, pg_catalog;
DROP TABLE IF EXISTS schedule_slots, automation_rules;
ALTER TABLE jobs DROP COLUMN IF EXISTS command_id, DROP COLUMN IF EXISTS source_id,
  DROP COLUMN IF EXISTS config_version, DROP COLUMN IF EXISTS prompt_cache_key,
  DROP COLUMN IF EXISTS lease_owner, DROP COLUMN IF EXISTS lease_expires_at,
  DROP COLUMN IF EXISTS dispatch_uncertain;
ALTER TABLE work DROP COLUMN IF EXISTS command_id, DROP COLUMN IF EXISTS source_id,
  DROP COLUMN IF EXISTS published_at, DROP COLUMN IF EXISTS metrics_due_at, DROP COLUMN IF EXISTS meta;
ALTER TABLE cards DROP COLUMN IF EXISTS course, DROP COLUMN IF EXISTS week_label,
  DROP COLUMN IF EXISTS lecture_title, DROP COLUMN IF EXISTS source_id, DROP COLUMN IF EXISTS source_job,
  DROP COLUMN IF EXISTS hint, DROP COLUMN IF EXISTS card_kind, DROP COLUMN IF EXISTS miss_count,
  DROP COLUMN IF EXISTS last_misconception;
ALTER TABLE quizzes DROP COLUMN IF EXISTS course, DROP COLUMN IF EXISTS source_id, DROP COLUMN IF EXISTS source_job;
ALTER TABLE attempts DROP COLUMN IF EXISTS score_origin, DROP COLUMN IF EXISTS own_attempt;
ALTER TABLE goals DROP COLUMN IF EXISTS goal_status, DROP COLUMN IF EXISTS first_action,
  DROP COLUMN IF EXISTS estimated_minutes, DROP COLUMN IF EXISTS finish_condition, DROP COLUMN IF EXISTS agenda_order;
ALTER TABLE reviews DROP COLUMN IF EXISTS period_start, DROP COLUMN IF EXISTS period_end, DROP COLUMN IF EXISTS origin;
ALTER TABLE calls DROP COLUMN IF EXISTS outcome;
DROP TABLE IF EXISTS commands, sources;
```

### Full Disaster Recovery into a Fresh Empty Database
```bash
python3 manage.py off
python3 transfer.py ~/.config/four-systems/backups/journal-YYYYMMDD-HHMMSS-ffffff.json
python3 manage.py dbcheck
```

---

## 7. Everyday Phone & Mac Workflow

1. **Phone (`https://four-systems-personal.vercel.app` → `/today`):** Sign in to land on **Today**. Type one natural English or Hinglish command (e.g., *"I finished DBMS Week 3 on SQL joins..."*), paste or attach notes, and tap **Run plan**. Your practice slots reserve immediately even while your MacBook is shut.
2. **Mac Wake-Up:** When your MacBook Air opens, `launchd` wakes `manage.py run`, claims queued work with a renewable lease, runs `agy`, renders silent `720x1280` `.mp4` storyboards locally, and updates your phone timeline.
3. **Human Approval:** Tap **Approve** on `Today` or `Jobs` after checking quotes, answers, code criteria, or Hinglish scripts — nothing enters your permanent journal or marks code `Tested`/`Shipped` without you.
