# Changelog

## 0.2.0 (2026-12)

* `parityhawk purge REPORTS --older-than DAYS`: deletes report folders older than a retention
  period. It only lists them unless you add `--yes`, deletes only files ParityHawk wrote, never
  follows symbolic links, and keeps any other file (and its folder). `PARITYHAWK_RETENTION_DAYS`
  sets a default period. Nothing is deleted on its own.
* run-all's summary.json now says `"tool": "parityhawk"`.

## 0.1.1 (2026-12)

* Personal-data (`pii:`) columns are now fingerprinted with salted SHA-256 inside each database
  (was MD5), with a longer random salt per run. Row matching still uses a fast MD5 checksum,
  which carries no personal data. Needs PostgreSQL 11+, Oracle 12c+ and DuckDB 0.10+.

## 0.1.0 (2026-12)
First release (free core).
- Compare any two of: CSV/Parquet/JSON files, DuckDB, SQLite, PostgreSQL; Snowflake and Oracle in preview.
- Level 1 totals inside each database; drill-down fingerprints for big tables.
- Plain-English explanations for 18 difference patterns, including Unicode form and NULL keys.
- Edge cases: TIMESTAMPTZ compared in UTC, `timestamp_precision` (0/3/6), JSON/array/binary columns skipped,
  declared types used for empty tables, clear error for columns that differ only by case.
- `run-all`: compare every pair file in a folder, with summary.html / summary.json.
- Optional webhook alerts (`--notify`, `PARITYHAWK_WEBHOOK`): verdict and counts only.
- Add-on hook: when ParityHawk Pro is installed and licensed, runs are recorded and root-cause hints appear.
- Examples: Airflow DAG, GitHub Actions, Windows Task Scheduler, cron. CI and token-free PyPI publishing workflows.
- Verdicts MATCH / EXPLAINED / MISMATCH with exit codes for CI.
- report.html (offline, no scripts), result.json, masking on by default.
- `pii:` columns: compared by a salted fingerprint computed inside the database; values never leave it, are hidden in reports (including sum/min/max and PII keys), and the salt is kept out of logs.
- Encryption checks: each run records whether the database connection is TLS-encrypted and warns if not; `options.require_encryption: true` stops instead. Reports and summaries are written owner-only (700/600).
- `parityhawk demo`, `init`, `patterns`, `--dry-run`, `--show-sql`.
