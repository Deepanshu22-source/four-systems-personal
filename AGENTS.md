# Working in Four Systems

This is a personal, single-user Python project. Start with README.md, TASKS.md and the existing tests. Implementation already exists. Extend it in place, one small feature at a time. Explain changes in beginner-friendly English.

- Keep Supabase Postgres as the only runtime database. Use psycopg parameters. Keep structural changes in new numbered SQL files. The private schema is four_systems. Direct database access stays in Python. The local dashboard binds to 127.0.0.1; any cloud deployment (wsgi.py) must remain strictly single-owner authenticated and fail closed when FOUR_SYSTEMS_AUTH_HASH is unset.
- Keep passwords, connection strings, the user configuration directory, private input folders, database exports and CLI session files out of prompts, logs and commits. The user enters database credentials in their own private terminal.
- Use the official agy CLI or optional official Codex CLI. Keep live inference opt-in. Do not turn on automatic billing, change personal account settings or use a metered API as a fallback.
- The model produces drafts. A person verifies the answer, code, media or goals. Never execute a draft as a shell command. Keep model data separate from instructions.
- Default checks are python3 -m unittest. Optional python3 local_tests.py provisions an isolated local test cluster. Use generated records for development. Do not run tests against a personal database.
- When changing the app, note which of Study, Build, Create, Review, Jobs or Checklist are affected. Include a reproducible check and describe any parts you could not test.
