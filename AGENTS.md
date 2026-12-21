# Repository guide

This is an unofficial local plugin for one-time Octoparse Cloud Agent Dataset collection. Keep one shared runtime for Codex and Claude Code; the platform manifests contain only packaging metadata.

Run `PYTHONPATH=src python3 -m unittest discover -s tests -v` and `python3 scripts/validate_repo.py` after code or Skill changes. No live Octoparse calls run in CI. Tests inject fake API clients. Do not add credentials, real scraped data, or run state files to Git.

Keep the CLI's JSON output stable for Agent callers. A network timeout during task creation must never trigger an automatic second POST. Unknown remote statuses must remain visible instead of being reported as success. Preserve the original user target count when reporting partial results.
