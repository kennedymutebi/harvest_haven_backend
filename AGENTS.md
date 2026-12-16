# AGENTS.md — Standing Project Rules

Follow these rules in every session without exception:

1. **Never run `git commit`, `git push`, or `git merge`.** Leave all edits uncommitted on the active branch for the user to review and commit.
2. **Never run deploy commands** (no Docker build/push/deploy, no server SSH, no CI/CD triggers).
3. **Never touch any real database or production credentials** (no connections to production/staging MySQL or Redis, no reading or writing production `.env` secrets, no real SMS or email sends).
4. **Never edit `.github/workflows/cd.yml`** unless the user explicitly revokes this rule in writing.
5. **Tests use `harvest_haven.settings_test` only:**
   - Pure-Python domain tests (`auth_domain/tests`, `savings_domain/tests`) must run with the Python standard library only (`python -m unittest discover -s <dir> -t . -v`) without Django or a database.
   - Django tests must run with `--settings=harvest_haven.settings_test` using the external virtualenv at `C:\Users\USER\venvs\harvest_haven\Scripts\python.exe`.
   - Do not add test-only overrides to `harvest_haven/settings.py`.
6. **Protect existing core behavior:**
   - Do not modify `savings_domain/` or existing FIFO withdrawal logic unless explicitly requested.
   - Keep existing admin URLs and API contracts intact (protected by `authentication/test_golden_api.py`).
   - Write new business logic in clean architecture (pure-Python domain/use cases behind repository ports, Django/DRF adapters outside).
7. **MySQL verification reminder:** Before starting any financial or dashboard stage (Stage 2+), remind the user to rerun the full test suite against MySQL (not just SQLite).

## Narrow Exception: Local Restored Backup Copy (`backend_db`)
For local backup-verification tasks only, the agent may connect to **one** local MySQL database — the restored copy named `backend_db` on `127.0.0.1` — exclusively through the git-excluded `harvest_haven/settings_local_copy.py` (user `hh_local`, password from `LOCAL_DB_PASSWORD`, hard-enforcing `HOST == '127.0.0.1'` and `NAME == 'backend_db'`, with `SMS_BACKEND='fake'`, `SMS_ENABLED=False`, and console email). Never SSH/SCP or contact any remote host (including `84.247.171.71`), never read or print production `.env` secrets or environment variable values, never print PII (emails, phone numbers, national IDs, password hashes), never restore/drop/recreate databases, and never write query results into any file inside the repository.
