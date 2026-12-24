# Antigravity prompts in build order

Open this folder as the workspace. Select the project agent. Use the first prompt once, then the relevant prompts as you work. Run password prompts yourself outside the agent conversation.

## 1 · First session

> Read AGENTS.md, README.md and TASKS.md. Inspect the existing implementation of all four systems. Use Python 3.10+ to create a project virtual environment, install requirements.txt and run the offline test suite. Explain where a queued study job is saved and how it becomes three approved cards. Show me the next two setup steps. Keep live AI off. Do not create cloud resources, read private files, or handle passwords.

## 2 · Database review

> Review database.py, setup_db.py and supabase/migrations/001_personal.sql. Map the nine tables to the UI. Explain what the app role can do, how the pooler username is built and what data will be stored in the cloud. If PostgreSQL tools are installed, run local_tests.py in the virtual environment. Never connect to my personal project during tests.

## 3 · Learning assistant

> Implement H02 as a small extension. Start with manually entered four-choice questions. Add a numbered migration and a test for exactly one correct option. Never show the answer before submission. Preserve existing recall cards and revision dates. Demonstrate with synthetic DBMS questions.

## 4 · Development assistant

> Implement H05. Let me choose one local repository and preview a read-only Git summary. Show filenames and change counts first, exclude private settings and generated files, and require me to select any excerpts before queueing. Test with a temporary repository. Do not execute generated code or push changes.

## 5 · Reel analytics

> Implement H09 for a local JSON export. Use stable post identifiers, capture the observation time, reject duplicates, preserve unknown metrics, and preview changes before import. Test with a 2,000-view reel with 12 saves and a zero-view case. Do not access my social account.

## 6 · Weekly review

> Implement H11 with a start, pause, resume and stop timer for a study topic. Calculate active minutes excluding pauses. Include observed time in the weekly summary separately from estimates. Test a session that spans midnight in Asia/Kolkata.

## 7 · Before a release

> Review the changed files only. Run the offline suite and isolated database tests if available. Check the single-user boundary, migration safety, capped dispatch, no paid fallback, no exposed credentials and no automatic publication. Summarise remaining risks. Do not deploy anything.
