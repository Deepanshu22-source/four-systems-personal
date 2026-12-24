# Four Systems for Antigravity and Supabase

Use this as a complete Antigravity workspace on one Mac. You can edit and run all four workflows from the same project. The Python dashboard listens only on this computer. Supabase hosts the database. Scheduled jobs still need the Mac, network and relevant CLI sign-in.

## 1 · Open the folder

Unzip once into a stable, private folder on your Mac. In Google Antigravity open the folder that directly contains AGENTS.md, app.py and this README. Start with prompt 1 in ANTIGRAVITY_PROMPTS.md or run these commands from the project terminal. Use Python 3.10 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 -m unittest
```

The default suite uses no credentials. Optional integration tests use a disposable PostgreSQL installation. If initdb and pg_ctl are on PATH, run `python3 local_tests.py`. These tests use a fresh loopback database with synthetic records and simulated AI replies. They do not touch Supabase.

## 2 · Set up one Supabase project

1. Sign in to the [Supabase dashboard](https://supabase.com/dashboard) and create a fresh project in a Free organisation. Use a separate project from any production exam app. Store its database password in your own password manager.
2. Open **Connect** and select **Session pooler** on port 5432. Record the host without port or protocol, and the reference that follows postgres. in the username. Do not paste the connection string into Antigravity chat. The program requires session mode for its worker lock and search path.
3. Download the server root certificate from Database Settings. Keep it at a stable path outside this workspace. The connection uses TLS with hostname verification. Keep the private four_systems schema out of the Data API's exposed schemas.
4. Read setup_db.py and supabase/migrations/001_personal.sql. The setup command applies the migration itself. You do not need to paste SQL into the dashboard.
5. In your own Terminal window, change to this project folder, activate the environment and run the setup. Enter the password only at the hidden terminal prompt.

```bash
source .venv/bin/activate
python3 setup_db.py
python3 manage.py dbcheck
```

Setup asks for the project reference twice, pooler host, certificate path and admin database password. It creates a private schema, nine tables, policies, indexes and a dedicated app login. It does not save the admin password. A randomly generated, restricted login password is stored in plaintext in ~/.config/four-systems/postgres.json, accessible to your macOS user. Protect this file like a password. Never upload it, show its contents to an agent or commit it. No Supabase service key, browser key or Supabase MCP server is needed.

The first dbcheck should show zero rows in all nine tables. It does not test cloud billing or external AI accounts. Do not use this single-user application as a public website. Every record belongs to the same journal. A multi-user release needs a separate authentication and tenant isolation design.

### Setup recovery

- A successful setup that has not reached the pooler yet can be checked again with dbcheck after a short wait. Do not rerun the migration.
- On setup failure postgres.pending may remain in the private configuration directory. It preserves the app credential in case a network error occurred after commit. Check the expected project in the SQL editor using the read-only query below. If both entries exist and belong to this exact setup, rename that pending file to postgres.json only if a configuration file does not exist, then run dbcheck. If neither exists, move the pending file to a private backup and retry after fixing the host, certificate, password or permission problem. If the project or role belongs to an earlier setup or you are uncertain, leave the files and schema untouched.
- If the server rejects a certificate, verify the session host, certificate path and project. Keep certificate verification enabled.

```sql
SELECT to_regnamespace('four_systems') AS app_schema,
       to_regrole('four_systems_app') AS app_role,
       to_regclass('four_systems.cards') AS cards;
```

## 3 · Optional import before the demo

Skip this section if you have no previous journal. The importer refuses a destination containing any records, including demos and checklist ticks. In your **old** folder stop the old scheduler if installed, turn AI off, close the app and back up the original journal. Keep the old project intact. In your **new** folder run the following with your actual backup path.

```bash
python3 manage.py off
python3 transfer.py "/path/to/old/journal.sqlite3"
python3 manage.py dbcheck
python3 manage.py backup
```

The import reads SQLite only for this one-time transfer. Old queued and interrupted jobs become Paused. The new app uses Supabase for all persistent database records. Compare counts and check your saved cards, feature records, reviews and commitments. An exported JSON backup can also be passed to transfer.py for recovery in a fresh empty destination. The same machine configuration supports one Supabase project at a time. Backups are plaintext under ~/.config/four-systems/backups. Keep them private. Media and original files remain local and should be backed up separately.

## 4 · Try all four systems without live AI

```bash
python3 manage.py demo
python3 app.py
```

The demo writes four labelled examples to Supabase. It does not call a model. Open Jobs, select Read draft, then try the Checklist. Stop the browser server with Control+C. Use a second terminal with the same environment activated to run commands while the dashboard is open.

| Workflow | Input | Output | Records |
| --- | --- | --- | --- |
| Study | A permitted lecture excerpt | Three recall cards with matching quotes, revision dates, practice paper | cards, attempts |
| Build | A small feature brief or sanitised diff | Implementation proposal and test cases for manual review | work |
| Create | One verified ML idea | Script, storyboard, captions, SRT and optional silent preview | work |
| Review | Weekly progress and optional time budget | Evidence, uncertainties and up to three goals | goals, reviews |
| Shared controls | Inputs, approvals, due dates and limits | Queue, attempt counter, checklist and weekly deduplication | jobs, calls, checks, ticks |

## 5 · Choose which AI client handles the jobs

You can develop the entire app in Antigravity regardless of routing. The worker executes the installed clients on your Mac. Inspect both the source and your subscription limits before enabling any live module. The demo and setup do not enable live calls or scheduling.

**Antigravity only.** Install the official [Antigravity CLI](https://antigravity.google/docs/getting-started/?tab=cli), sign in using agy login and confirm agy login --status. Check the selected personal Ultra account and set credit overage to Never. Queue one harmless study example using the Jobs tab. The command below authorises only study jobs with one attempt today.

```bash
python3 manage.py enable study --antigravity-only --limit 1 --confirmed
python3 manage.py run
```

Once you have inspected a successful result and reviewed every pending source, use this for all four modules.

```bash
python3 manage.py enable study build create review --antigravity-only --limit 4 --weekly --confirmed
```

**Optional use of both plans.** After checking Codex's ChatGPT sign-in, usage and automatic reload settings, run the following instead. The off command resets routing to the original two-provider allocation. Study and Create use Antigravity. Build and Review use Codex. Existing purchased credits can still be consumed after allowances run out. The app's limit counts attempts across providers, not tokens or costs.

```bash
python3 manage.py off
python3 manage.py enable study build create review --limit 4 --weekly --confirmed
```

Read START_HERE.md for the full workflow guide, local video tools, backup commands, billing precautions and optional background scheduling. For the 146 individual steps use Checklist or TASKS.md. To avoid surprises, keep all personal records out of shared workspaces. Source text and generated results are saved to Supabase, even when model jobs are disabled. Enabling inference also sends queued material to the assigned provider.

### Official references

- [Supabase pricing and free allowance](https://supabase.com/pricing)
- [Postgres session connections](https://supabase.com/docs/guides/database/connecting-to-postgres)
- [Root certificate and TLS](https://supabase.com/docs/guides/database/psql)
- [Database roles](https://supabase.com/docs/guides/database/postgres/roles)
- [Antigravity workspace instructions](https://antigravity.google/docs/commands/learn/)
