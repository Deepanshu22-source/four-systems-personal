# Four Systems Personal AI OS — Implementation Plan & Completed Evidence Log

## 1. Baseline Inspection (25 December 2026 · IST)

- **Repository & Branch State**
  - Origin repository: `https://github.com/Deepanshu22-source/four-systems-personal`
  - Baseline commit (`main` & live Vercel Production `dpl_5knBhvZnnwZKbqEGFqMDebBFyLCn`): `c1a321950c968647c2f6193cbdede9ff41b4804d`
  - Upgrade working branch: `feat/personal-ai-os` (local-only commit; `origin/main`, live Vercel deployment, and live Supabase database remain untouched pending separate owner authorisation)
- **Installed Local Tooling Verified**
  - Python `3.13.7` virtualenv (`.venv`) with `psycopg 3.3.11` and `Pillow 13.0.0`
  - Official Antigravity CLI: `agy 1.6.4` (`~/.local/bin/agy`) — verified flags `-p/--print`, `--output-format json`, `--mode plan`, `--sandbox`, `--settings <json>`, `--disable-slash-commands`, `--print-timeout`, `--json-schema`
  - Media & PDF tools: `pdftotext` (`/opt/homebrew/bin/pdftotext`), `ffmpeg` (`/opt/homebrew/bin/ffmpeg`), disposable PostgreSQL 18 (`initdb`, `pg_ctl`)
  - Optional tools absent on host: `codex` (ChatGPT CLI), `tesseract` (local OCR), `manim` (math scene animation) — dynamically detected and cleanly disabled/degraded without paid fallbacks

---

## 2. Completed Phases & Verification Evidence

- [x] **Phase 1 · Baseline, Branch Isolation & Implementation Plan**
  - *Changed files:* `docs/IMPLEMENTATION.md`
  - *Verification:* Isolated onto `feat/personal-ai-os`; baseline `45/45` tests green; zero production mutations.

- [x] **Phase 2 · Additive Migration `008`, Leases, Provider Modes & Production-Refusal Test Guards**
  - *Changed files:* `supabase/migrations/008_personal_os.sql`, `database.py`, `setup_db.py`, `transfer.py`, `rules_engine.py`, `engine.py`, `manage.py`, `test_project.py`, `pg_checks.py`
  - *Working capabilities:* 4 new RLS-protected tables (`sources`, `commands`, `schedule_slots`, `automation_rules`), additive columns on `jobs`, `calls`, `cards`, `quizzes`, `attempts`, `work`, `goals`, `reviews`; backward-compatible `has_os_schema(db)` detection so pre-`008` databases never error; `assert_disposable_test_params()` refusing `.supabase.com` / non-loopback hosts; 3 modes (`local_only` default on fresh install, `antigravity_only`, `custom`); `FOR UPDATE SKIP LOCKED` renewable leases (`lease_owner`, `lease_expires_at`); post-dispatch crash `UnknownOutcome` hold; prompt/source-version local cache (`0` launches spent on cache hits); and `manage.py smoke-test` dry-run / 1-job owner check.

- [x] **Phase 3 · `Today` Home Screen, English/Hinglish Omnibox Planner, Activity Timeline & `Rules` Engine**
  - *Changed files:* `omnibox.py`, `today_view.py`, `web_auth.py`, `style.css`, `app.py`, `wsgi.py`, `test_omnibox.py`, `pg_checks.py`
  - *Working routes:* `/`, `/today`, `/rules`, `/login`, `/logout`, `/save` (both URL-encoded and stdlib `multipart/form-data` private file uploads)
  - *Verification:* `DBMS Week 3 SQL joins` single-command test passed (`1` deduplicated source, `30m` SQL practice + `15m` Hinglish reel review slots booked while worker asleep, `0` unrelated Build jobs, optional exam-app suggestion shown separately, duplicate submission idempotency, conflict-free alternative slot suggestion without moving existing commitments, missing-notes recovery, follow-up topic memory, and partial-failure single-step retry).

- [x] **Phase 4 · Upgraded `Study` Personal Tutor & `Review` Chief of Staff**
  - *Changed files:* `contracts.py`, `practice_paper.py`, `workflows.py`, `calendar_ics.py`, `ui.py`, `app.py`, `wsgi.py`, `test_workflows.py`, `pg_checks.py`
  - *Working routes:* `/study`, `/review`, `/jobs`, `/goals.ics`
  - *Verification:* Safe >24k lecture splitting without lost sections, staged-hint Learning Mode (`Hint stage 1`, `Hint stage 2`, own attempt first), per-item card & MCQ draft approval, repeat-mistake `miss_count` priority boost, subject-level weekly stats with `<5` attempts small-sample guard & `<=1` reel suggestion, local daily agenda with reorder & 45m focus block protection, 6-state goals, `Merge / Keep / Defer / Skip` review preview, double-run Sunday review deduplication (`1` scheduled job, `0` duplicate goals, `manual` vs `accepted_ai` origin labels), and `TZID=Asia/Kolkata` timed slot + goal `.ics` export.

- [x] **Phase 5 · Upgraded `Build` Dev Assistant & `Create` Content Factory**
  - *Changed files:* `git_inspect.py`, `movie.py`, `analytics.py`, `app.py`, `wsgi.py`, `test_analytics.py`, `pg_checks.py`
  - *Working routes:* `/build`, `/create`, `/media/job-<id>/<asset>`
  - *Verification:* `exam_retry_missed` fixture (`True`, `False`, `None`, missing key, empty, perfect score); owner-configured fixed local test runner (`shell=False`, shell-operator blocking, commit/exit-code/time capture, failed-test `Shipped` block, 1-draft diagnostic loop guard); Create duration/language controls, private authenticated `/media/...` preview, local MP4/SRT re-render with `0` AI calls, 48h post-publish metrics reminder, JSON + CSV analytics import, `"Already imported"` no-ops, side-by-side conflict comparison (`Keep recorded` vs `Replace`), share/follow conversion per 1,000 views, and observation-window comparisons.

- [x] **Phase 6 · Five Required Synthetic Demonstrations, Multi-Viewport Browser Audit & Release Guide**
  - *Changed files:* `docs/RELEASE_AND_ROLLBACK.md`, `docs/IMPLEMENTATION.md`
  - *Verification commands & actual results:*
    - `python3 -m unittest -v` → **`31 / 31` passed (`0` live AI calls)**
    - `python3 local_tests.py` → **`24 / 24` passed on disposable PostgreSQL 18 cluster + `Private schema access checks passed`**
    - All **5 required synthetic demonstration scenarios** executed end-to-end with real FFmpeg `720x1280` `storyboard.mp4` rendering and `0` live AI calls.
    - Live browser responsive & accessibility audit across all **8 routes × 4 viewports (`360px`, `390px`, `768px`, `1440px` = 32 checks)**: **`0` horizontal overflow**, visible green `:focus-visible` keyboard Tab traversal, inline error + `PRESERVED_TOKEN` input retention on `/create`, and all **`146` checklist items** preserved on `/tasks`.

---

## 3. Open / Manual Release Boundaries

- **Production database & Vercel deployment untouched:** Per owner instructions, `008_personal_os.sql` has **not** been applied to live Supabase and `feat/personal-ai-os` has **not** been merged/pushed to `origin/main` yet. Follow `docs/RELEASE_AND_ROLLBACK.md` when ready to authorise release.
- **Optional host tools not installed locally:** `codex` CLI, `tesseract` OCR, and `manim` are not installed on this Mac; all three are optional and gracefully disabled/fallback-protected.
