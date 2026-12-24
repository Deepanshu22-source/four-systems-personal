# Daily use after the Supabase connection works

Complete README.md first. The 146 checks in TASKS.md include 12 for this database setup and 14 optional extensions. The browser, source folders and scheduled worker live on the Mac. All journal entries and queue records live in Supabase. Network access is required even in demo mode.

## 1 · Open the app

Run the demo only after migrating any prior journal. In a project terminal, run these commands.

```bash
source .venv/bin/activate
python3 manage.py demo
python3 app.py
```

The browser opens at a local address printed in Terminal. Keep the window running. Press Control+C to stop. Use a second Terminal in the same folder for the remaining commands. The four examples are built-in fixtures. They are labelled Sample, cost nothing and cannot be imported as genuine results. In Jobs, expand Source and Read draft. In Checklist, click an ID to mark it done. Use a fresh page after restarting the app.

The existing Study, Build and Create tabs let you keep manual records. **Jobs** is where you submit new automated work. Changes to an old feature or a manual card do not silently create another model call.

## 2 · What this sends and what it costs

This project uses your own local accounts for personal work. The AI workers use the official clients. The database setup separately needs a hidden password prompt. Model prompts leave your computer through the official CLI programs. Only put material you can share in the inboxes. Do not point this project at student accounts or expose the server to others.

| Control | What to check |
| --- | --- |
| Codex | Choose ChatGPT sign-in on your own Plus account. The worker checks login status, removes API-key environment variables, ignores custom user config and requests ChatGPT authentication in read-only mode. |
| ChatGPT | Inspect Usage. Turn off automatic reload. Existing credits can still be consumed automatically after plan limits. If preserving that balance is essential, leave Codex modules disabled or route them to agy after checking your Google settings. |
| Antigravity | Use the personal Google account holding Ultra. Set overage to Never. Disable auto top-ups where offered. The worker also requests useG1Credits=false and strict tool permissions for this session. |
| Job cap | The default when enabled is four attempts total per local calendar day. Failed attempts count. A job may use multiple model turns. This is not a token limit or a dollar guarantee. |
| Local work | Scanning, study scheduling, duplicate checks, reports, video rendering and the model-free demo require no paid AI calls. |

Read provider usage before and after the first job. The program cannot see your billing settings or independently confirm the active plan tier. Never accept an upgrade or reload to keep this running if your extra budget is zero.

## 3 · Install the official tools

If using only Antigravity, skip Codex commands and include --antigravity-only in every enable command. If already installed, use the version checks first. For Codex, the Homebrew option is below. Without Homebrew use the official Codex instructions. For Antigravity, open Google's Get started page linked below, choose CLI, and follow the macOS installer instructions. The desktop app alone may not put agy on your PATH. Reopen Terminal after installation.

```bash
brew install --cask codex
codex --version
codex login
codex login status
agy --version
agy login
agy login --status
agy usage
python3 manage.py doctor
```

If Codex shows an API key, stop. Switch to ChatGPT sign-in in the official client. If Google shows the wrong account, switch to the personal Ultra account and check overage again. Enable no module until the sign-in for its assigned provider is correct. The doctor checks installations and login status, without submitting a model prompt. Poppler and FFmpeg are optional.

## 4 · Prove one live job works

1. Open Jobs. Select Study. Copy the text inside examples/study.txt into Source and click Queue job.
2. Expand the queued source. This material is sent to Google when Study is enabled and you run the worker.
3. Verify settings and the current queue. Then run the commands below. The confirmation flag records your decision to enable these inputs. No billing settings are changed by the command.

```bash
python3 manage.py enable study --antigravity-only --limit 1 --confirmed
python3 manage.py run
python3 manage.py list
```

Refresh Jobs. A Draft is ready for review. Confirm all three answers manually and click Approve and import. In Study score a card and run the worker again. Open outbox/today.txt. A Paused entry includes a reason. Fix it before selecting Queue again. A Queued entry can simply mean the limit was reached or the module is disabled.

## 5 · Turn on the four workflows

Run the following only after reviewing all four inboxes, old jobs and the seven-day report. The command replaces the list of enabled modules, limit, weekly flag and video flag. Prior attempts today still count. Changing the route affects queued jobs too.

```bash
python3 manage.py enable study build create review --antigravity-only --limit 4 --weekly --confirmed
python3 manage.py run
```

A job starts when a worker runs. Each run scans the inboxes, regenerates the agenda and handles queued work in order until the cap. Existing live inputs are deduplicated by module and content. To try a revised brief, change its content. Sample records never consume the cap. No provider fallback occurs automatically. To change the default assignment, edit only the route values in settings.json to agy or codex and inspect doctor before restarting. Use the same trusted computer account for all commands.

### Study → Antigravity

Drop a text passage in inbox/study or submit it on Jobs. The result includes a recap, three questions, answers and exact quotes. Python checks the quotes are present after whitespace and case normalization. A matching quote cannot establish that an answer follows from the quote. Approve verified cards only. A miss resets the interval to one day. Correct answers progress through 3, 7, 14 and 30 days. Each Sunday and Monday the worker refreshes a practice set of up to ten cards, prioritising recent mistakes, with separate questions.txt and answers.txt. The current set can change as the record changes. Your actual recall is self-marked.

### Build → Antigravity or Codex

Start with examples/build.txt or your own small feature request. Include sanitised relevant code or a selected diff. A draft contains acceptance criteria, subtasks, proposed code, tests and a review. Approval records an Idea in Build and references the exported draft. It never executes returned code. Apply reviewed changes on your own branch. Run project-specific tests and paste real test outcomes in Build. Use a follow-up job for a failed test. No repository, deployment account or CI credentials are connected by default.

### Create → Antigravity

Supply a verified idea, audience and limited facts. The draft includes alternative hooks, five scenes, script, visual directions, caption, verification steps and six-second subtitle timings. A basic silent MP4 storyboard is optional. No live trend research, proprietary stock assets, voice recording, social upload or analytics login is included. Mark Published after you post. Enter views and saves at the same age, such as 48 hours. The app computes 1,000 × saves / views for non-zero views. Do not infer causality from two reels.

### Review → Antigravity or Codex

Every run writes outbox/today.txt locally. The weekly flag queues a seven-day summary at the first available run on Sunday from 18:00 local time, with Monday catch-up. It includes recall performance, recent mistakes, edited feature and content records, their evidence, next steps, views, saves and commitments. Check these fields for sensitive details before enabling weekly mode. A manually submitted Review also includes your availability text. Automatic reviews use only logged data, with no knowledge of your calendar. Approval saves the review and adds the suggested goals. Check existing commitments to avoid similar goals. The report is a rolling window, so Monday catch-up uses Monday's view. Existing ChatGPT reminders cannot read this private journal.

## 6 · Optional file and video support

Plain UTF-8 .txt, .md, .diff and .patch inputs work immediately. For text PDFs install Poppler. The reader skips hidden files, waits three seconds after a save, and rejects empty, oversized or unreadable sources. Keep each file below 10 MB and each job under 24,000 characters, including any review context. Split longer notes by topic. Scans need OCR. Inspect outbox/inbox-errors.txt after a scan.

To make local video previews, use a virtual environment. Keep it in the project and use the same Python interpreter to schedule the worker. Skip this section if you only want text and SRT files.

```bash
brew install poppler ffmpeg
source .venv/bin/activate
python3 -m pip install Pillow
python3 manage.py demo --video
```

Open outbox/sample-3/storyboard.mp4 in a fresh demo. If your journal contains other jobs, use the Create sample ID shown on Jobs. The 720 × 1280 storyboard shows five text cards and produces a separate SRT. For automatic previews add --video to your enable command. To render again without another model attempt run `python3 manage.py export 3 --video`, replacing 3 with your job ID. Check your editor's subtitle timings against your own recording. The renderer is designed for Latin letters and looks for an installed Mac font. It does not call Flow.

## 7 · Run on a Mac schedule

First prove each assigned CLI works from the project folder. Leave your Mac logged in. If using the virtual environment, activate it in this Terminal before scheduling. Run the next command once.

```bash
python3 manage.py schedule
```

This creates a per-user LaunchAgent named local.foursystems.supabase and starts it immediately. It requests another run every 900 seconds. The browser need not stay open. The Mac must be awake for execution and online for model jobs. Sleep, sign-out, a locked keychain, a missing login or throttling can delay or prevent a result. The job does not run in ChatGPT's cloud. Check outbox/today.txt modification time and worker.log. If the folder moves, unschedule before moving and schedule again with the new path. To stop new AI work, remove the scheduler and back up the journal, run these commands.

```bash
python3 manage.py off
python3 manage.py unschedule
python3 manage.py backup
```

Use unschedule only if installed. Off prevents new dispatches on the next settings check. It does not cancel a request already sent. If the scheduler stays installed while AI is off it still prepares local summaries. Backups include the database only. Copy the exports and input files separately. To restore, follow README.md and import a JSON backup into an empty project. Never replace the live journal to test recovery.

## 8 · Troubleshooting

| Symptom | Action |
| --- | --- |
| Missing command | Reopen Terminal. Check PATH and update the official CLI. Reinstall the scheduler after a PATH change. |
| Login fails | Reauthenticate interactively. Never paste a token into this project. |
| Paused provider | A failed job blocks that provider until all its paused jobs are retried or dismissed. Check limits first. Another provider can continue. |
| Invalid JSON or quote | Check source quality, shorten the passage or clarify the brief. Retry once. If it persists, use the manual study or feature form. |
| Missing file | Wait three seconds, check the extension, run the worker and inspect inbox-errors.txt. Duplicate content is skipped even if renamed. |
| Unexpected account activity | Turn AI off, unschedule and check both provider dashboards. The daily limit is local to one journal. |
| No video | Confirm FFmpeg, a compatible font and Pillow in the same Python environment. Re-export locally. |
| An entry is dismissed | It remains in Supabase for audit. Do not enter data you need automatically erased. |
| Mac background access fails | Confirm the manual run works, inspect worker.log, keep files in a non-synced home folder and verify that login is still valid. |

Privacy details. The journal and job sources are in Supabase. Backups, exports and logs on your Mac are plaintext. Sources can also appear in provider history or local process information. Antigravity receives its prompt as a command argument. A basic secret check is only a precaution. Inspect every input. CLI permissions depend on your client version and existing policy. The worker uses temporary directories and requests text-only behaviour, strict Google permissions and read-only Codex, but it is not an isolation boundary for untrusted files. Do not feed it unknown material or allow broad connected tools.

## 9 · Code map

- app.py and ui.py serve the local dashboard and process form submissions.
- engine.py scans files, counts attempts, schedules the review, handles approvals and prepares exports.
- providers.py starts the official command-line clients. No tokens are copied.
- contracts.py defines prompts, expected output, validation and offline sample replies.
- workflows.py computes due dates and the seven-day summary.
- movie.py produces subtitles and an optional silent MP4.
- manage.py contains the Terminal commands and Mac scheduling setup.
- test_project.py and test_workflows.py run without live model requests.

## Official references

- [OpenAI Codex installation](https://github.com/openai/codex)
- [Codex scripted use and saved authentication](https://developers.openai.com/codex/noninteractive/)
- [ChatGPT and Codex usage credits](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business)
- [API and ChatGPT billing](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform)
- [Antigravity CLI installation](https://antigravity.google/docs/getting-started/?tab=cli)
- [Antigravity headless mode](https://antigravity.google/docs/cli/headless/)
- [Antigravity flags and settings](https://antigravity.google/docs/cli/reference/)
- [Ultra limits and overage](https://support.google.com/googleone/answer/16286513?hl=en)
- [Flow usage credits](https://support.google.com/flow/answer/16526234)
- [Meta Insights](https://developers.facebook.com/docs/insights/overview)
