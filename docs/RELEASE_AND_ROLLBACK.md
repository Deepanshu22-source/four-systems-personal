# Four Systems Personal AI OS — Migration, Release, Rollback & Mac Checklist

> **Verified vs. Unverified State:** Git `main` already includes the `cfcb637` Personal AI OS merge, and your local working tree now contains all 7 post-review repairs verified against disposable loopback PostgreSQL 18 (`32` unit + `31` integration tests passing, `0` live AI calls). Your **live Vercel deployment version, live Supabase schema migration status, Mac `launchd` worker state, and subscription/billing settings have not been modified or queried remotely** and should be checked explicitly with the checklist below before enabling unattended dispatch.

---

## 1. Data Privacy Boundary (Mac vs. Supabase vs. Official AI CLI)

| Layer | Stored / Sent Data | Never Leaves Your Mac |
| --- | --- | --- |
| **MacBook Air (`~/Projects/FourSystemsSupabase`)** | Original PDFs/files in `inbox/`, rendered `720x1280` `storyboard.mp4` & `card-*.png` in `outbox/`, `settings.json`, `~/.config/four-systems/postgres.json`, `0600` JSON backups, and local CLI OAuth sessions (`agy`). | Full PDFs, `.mp4` renders, local Git repositories, fixed local test execution, and database/CLI credentials. |
| **Supabase PostgreSQL (`four_systems` private schema)** | Structured cards, quizzes, attempts, timer segments, work items, reel metrics, goals, reviews, command timelines, owner controls (`web_state['owner_controls']`), worker heartbeats (`web_state['worker_status']`), permitted excerpts (`<=24,000` chars), and SHA-256 session hashes. | Protected by TLS `verify-full`, `REVOKE ALL FROM PUBLIC, anon, authenticated`, and RLS for `four_systems_app`. |
| **Official `agy` CLI (Google AI Ultra)** | Only the queued `source` excerpt for locally + remotely enabled workflows when your Mac worker claims a job (`useG1Credits=false`, `toolPermission='strict'`, `--sandbox`, `--mode plan`). | Never receives hidden home folders (`~/.config`, `~/.ssh`, `~/.gemini`), locally disabled workflows, or unapproved provider reroutes. |

---

## 2. Short Mac Checklist (Local Pause, Migrations, Worker Acknowledgement & Safe Dry Run)

Run these commands in your private Terminal inside `~/Projects/FourSystemsSupabase`:

```bash
cd ~/Projects/FourSystemsSupabase
source .venv/bin/activate

# 1. Hold new AI launches locally first (any in-flight call already running may finish)
python3 manage.py pause

# 2. Check current database schema readiness (explicitly audits all 22 tables + 008 OS columns)
python3 manage.py dbcheck

# 3. If dbcheck reports missing 008 OS tables/columns, take an encrypted-disk backup and migrate:
python3 manage.py backup
python3 setup_db.py --migrate
python3 manage.py dbcheck

# 4. Check local CLI sign-in & confirm Google AI Ultra overage is set to Never (0 prompts sent)
python3 manage.py doctor

# 5. Run a 100% read-only single-job dry run (0 DB writes, 0 jobs queued, 0 launches)
python3 manage.py smoke-test

# 6. Trigger one safe worker poll while paused to record worker acknowledgement in web_state['worker_status']
python3 manage.py run
```

After step 6, open `/rules` (locally or on your authenticated web dashboard) and confirm:
- **Requested controls** match your desired pause/cap settings.
- **Applied on Mac worker** shows your fresh poll timestamp in IST and **Acknowledged** (no `Pending Mac worker acknowledgement` warning).

When you want to test **exactly one** isolated sample Study launch (skipping `inbox/`, weekly routines, and all other queued jobs):

```bash
python3 manage.py resume
python3 manage.py smoke-test --execute --confirmed
```

---

## 3. Releasing Verified `main` Commits to GitHub & Vercel (When Ready)

Note: `feat/personal-ai-os` was already merged into `main` at `cfcb637` — **do not** run stale branch-merge commands. Once you commit your local repairs on `main` and complete the Mac migration check above:

```bash
cd ~/Projects/FourSystemsSupabase
git status
git push origin main
```

Pushing `main` triggers your connected Vercel project (`four-systems-personal`) to deploy the updated `/today`, `/rules`, and `/jobs` views.

---

## 4. Pause, Resume & macOS `launchd` Background Worker Controls

```bash
cd ~/Projects/FourSystemsSupabase
source .venv/bin/activate

# Hold or resume dispatches locally (pause wins if EITHER local settings.json OR web /rules is paused)
python3 manage.py pause
python3 manage.py resume

# Switch to Local-only mode (0 external AI calls; deterministic scheduling, cards, timers & analytics continue)
python3 manage.py off

# Enable workflows on Google AI Ultra (Antigravity-only, capped per IST day; lower of local vs web cap wins)
python3 manage.py enable study build create review --antigravity-only --limit 4 --weekly --video --confirmed

# Manage the optional 15-minute macOS LaunchAgent
python3 manage.py unschedule
python3 manage.py schedule
launchctl list | grep foursystems
```

---

## 5. Rollback Policy (Prefer Application Rollback With Preserved Data)

### Recommended: Application & Deployment Rollback (Preserves All Data)
Migration `008_personal_os.sql` and all post-review repairs are **100% additive** (every new table is independent and every new column carries safe defaults). **Always prefer rolling back the web deployment or local Git checkout while leaving your PostgreSQL data intact** — never run destructive `DROP TABLE` or `DROP COLUMN` commands during an incident rollback:

```bash
# 1. Pause local Mac worker immediately
cd ~/Projects/FourSystemsSupabase
source .venv/bin/activate
python3 manage.py pause

# 2. Roll back Vercel web traffic to a previous healthy deployment (zero database loss):
npx --yes vercel rollback

# 3. Roll back local Mac worker code to an earlier commit (e.g. cfcb637 or c1a3219) while keeping all DB rows:
git checkout <previous-commit-sha>
```

Because `001`–`007` and `008` queries read only their known columns and new columns have defaults, rolling back the application code preserves every card, attempt, quiz, timer log, feature, reel metric, goal, review, source, command, and scheduled slot for inspection or forward recovery.

### Full Backup Restore Into a Fresh Empty Database (Disaster Recovery Only)
If you ever provision a brand-new empty Supabase project and want to restore a `0600` JSON snapshot from `~/.config/four-systems/backups/`:

```bash
python3 manage.py off
python3 transfer.py ~/.config/four-systems/backups/journal-YYYYMMDD-HHMMSS-ffffff.json
python3 manage.py dbcheck
```
