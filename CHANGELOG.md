# Changelog

## 0.3.4 (2026-12-27)

- **Feedback line**: after a normal run at a terminal, one line on stderr links to the GitHub issues page so you can
  say what worked, broke or is missing. Nothing is sent and nothing is collected. It stays off with `--json` or
  `--quiet`, in CI, when output isn't a terminal, and when `PARITYHAWK_NO_FEEDBACK=1` (or `HAWK_NO_FEEDBACK=1`) is set.

## 0.3.3 (2026-12-25)

- **Migration progress**: `run-all` shows how many pairs are proven, the change since the last run, pairs that went
  backwards, progress per `owner:`, and what to fix next (the way Spotify runs big migrations). History stays in
  `progress-history.jsonl` in your reports folder.

## 0.3.1 (2026-12-24)

- **Private HTTP API**: `parityhawk api` lets your own systems use ParityHawk. It listens only on this computer unless you choose
  otherwise, needs a token, describes itself at `/openapi.json`, and gives each app
  its own key, allowed calls, speed limit and end date (`--keys`). Long work can run in the background
  (`Prefer: respond-async`). No new dependencies.
- **Fixed on Windows**: comparing columns that hold a time zone stopped with "Time zone is not available". The time-zone
  data Windows lacks (`tzdata`) is now installed with ParityHawk there.

## 0.3.0 (2026-12-22)

Big warehouses and lakes:
* **Spark** (`type: spark`): Databricks and EMR jobs and notebooks, Synapse Spark, Dataproc or a
  local Spark. Totals and fingerprints run as Spark jobs across the cluster; tables, views,
  queries, or a `path:` with `format: parquet | delta | iceberg | csv | json | orc`. Tested against
  DuckDB on local Spark 4: same verdicts and the same differences.
* **Databricks SQL warehouse, BigQuery and Amazon Redshift** (`type: databricks | bigquery |
  redshift`), in preview: written to each one's documented SQL, not yet tested on a live account.
* **Lake files**: `type: file` now reads folders (with partition folders such as `region=south`),
  wildcards, `s3://`, `gs://` and Azure paths with the machine's own cloud login, and Delta and
  Iceberg tables (`format: delta | iceberg`).
* **Old and new run at the same time** (`options: parallel: false` to turn it off).
* **Groups grow with the table** (`buckets: auto`, the new default: about 2,000 rows a group).
* **An estimate when very many rows differ**: the report now says about how many rows differ in
  all, not only how many were explained. 20 million rows with 4 million differing now reads
  "about 3,943,522 in all (estimate); 19,495 explained", where it said 19,495.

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
