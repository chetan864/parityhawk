# ParityHawk

**Sign off your data migration with proof, not spot checks.**

You get every row that differs between your old and new tables and a plain-English reason for each, so you can fix what matters, explain the rest and switch the old system off with confidence.

A bank moves its warehouse to a new platform. Everything looks fine until month-end, when balances are off by a few cents on thousands of accounts and nobody knows why.
ParityHawk compares the old and new tables, finds every row that differs, and tells you *why* in plain English: *"the old system rounded at every step"*, *"CHAR padding"*, *"time-zone shift of +5:30"*.
It runs offline. Your data never leaves your databases.

```
pip install parityhawk
parityhawk demo
```

📘 **[User guide](https://chetan864.github.io/parityhawk/guide.html)** · 🌐 **[Website](https://chetan864.github.io/parityhawk/)** · 🧾 **[Sample report](https://chetan864.github.io/parityhawk/sample-report.html)**

---

## What you get

```
Rows: 1,204,331 vs 1,204,331  ✅
Rows with differences: 4,812
  • 4,790 rows  amount: Rounding  [explained]
      e.g. key 45: old 21.65  →  new 21.66
  • 22 rows  region: CHAR padding  [explained]
      e.g. key 50: old 'NY··'  →  new 'NY'

Verdict: 🟡 EXPLAINED  Differences found, and every one has a known cause.
```

(Text values are masked in real reports by default; shown unmasked here.)

Plus `report.html` to share and `result.json` plus an exit code for CI and Airflow.

## How it works

```
 INPUTS                       PROCESS (on your machine)                 OUTPUTS
┌──────────────┐     ┌─────────────────────────────────────┐     ┌──────────────────┐
│ pair.yml     │────▶│ 1. Connect read-only                │     │ Screen summary   │
│ (what to     │     │ 2. Learn columns and types          │     │ report.html      │
│  compare)    │     │ 3. Totals, inside each database     │────▶│ result.json      │
├──────────────┤     │ 4. Find differing rows (drill-down) │     │ Exit code 0/1/2  │
│ OLD table    │────▶│ 5. Explain each difference          │     │                  │
│ NEW table    │────▶│ 6. Verdict                          │     │                  │
└──────────────┘     └─────────────────────────────────────┘     └──────────────────┘
```

* **Read-only.** ParityHawk only runs `SELECT`. Connections are opened read-only where the database allows it.
* **Big tables.** Each database returns one fingerprint per group of keys. Only groups that differ are drilled into, so TB tables do not get copied.
* **Private.** Only totals, fingerprints and the differing rows reach your machine. Text values are masked in reports by default. Columns listed under `pii:` (SSN, PAN, email…) are compared by a salted SHA-256 fingerprint inside the database, so their values never leave it at all. ParityHawk checks that database connections are TLS-encrypted (`require_encryption: true` makes it mandatory) and writes reports readable by your user only.

## Your first real comparison

```
parityhawk init pair.yml          # writes a commented starter file
parityhawk compare pair.yml       # compare
parityhawk compare pair.yml --dry-run   # show the queries first, run nothing heavy
```

Many tables, every night:

```
parityhawk run-all pairs --out reports                 # one report per table + summary.html
parityhawk run-all pairs --notify https://hooks.slack.com/...   # optional alert: verdict and counts only
```

Ready-made Airflow, GitHub Actions, Windows Task Scheduler and cron files are in [examples/](examples/).

A minimal `pair.yml`:

```yaml
name: sales_fact
old:
  type: oracle
  connect: {user: "${ORA_USER}", password: "${ORA_PASSWORD}", dsn: "legacy-host:1521/ORCL"}
  table: SALES.SALES_FACT
  where: business_date = DATE '2026-12-01'
new:
  type: snowflake
  connect: {account: "${SF_ACCOUNT}", user: "${SF_USER}", password: "${SF_PASSWORD}",
            warehouse: COMPUTE_WH, database: ANALYTICS, schema: MARTS}
  table: FCT_SALES
  where: business_date = '2026-12-01'
key: order_id
```

Passwords are never written in the file: `${NAME}` is read from the environment variable `NAME`.

## Migration progress across many tables

A migration of hundreds of tables needs one place that shows how far it has come. Spotify runs
its big migrations that way: a map of what's left, progress per team, and someone driving it to
100%. `parityhawk run-all` now prints and saves that view:

```
Migration progress: 312 of 400 pairs proven (78%), +6 points since last run
Went backwards since last run: gl_balances
  risk-team: 40 of 70 (57.1%)
  payments: 272 of 330 (82.4%)
Fix next: fx_rates (3 rows), branch_codes (12 rows), ...
```

- Proven means MATCH, or every difference EXPLAINED.
- Add `owner: payments` to a pair file to see progress per team.
- "Fix next" lists the pairs closest to proven first, so the number moves quickly.
- History stays in `progress-history.jsonl` in your reports folder, and `summary.json` has it all.

## Supported sources

| Source | Install | Status |
|---|---|---|
| CSV, Parquet, JSON files | included | ✅ tested |
| DuckDB | included | ✅ tested |
| SQLite | included | ✅ tested |
| PostgreSQL | `pip install "parityhawk[postgres]"` | ✅ tested |
| Snowflake | `pip install "parityhawk[snowflake]"` | 🧪 preview (not yet tested on a live account) |
| Oracle (12c+) | `pip install "parityhawk[oracle]"` | 🧪 preview (not yet tested on a live database) |
| Spark (Databricks or EMR jobs and notebooks, Synapse Spark, Dataproc, local) | `pip install "parityhawk[spark]"` | ✅ tested on local Spark 4 |
| Databricks SQL warehouse | `pip install "parityhawk[databricks]"` | 🧪 preview |
| BigQuery | `pip install "parityhawk[bigquery]"` | 🧪 preview |
| Amazon Redshift | `pip install "parityhawk[redshift]"` | 🧪 preview |
| Lake files: folders, wildcards, `s3://`, `gs://`, Azure, Delta, Iceberg | included (DuckDB) | ✅ folders and wildcards tested; cloud, Delta and Iceberg in preview |

Any source can be compared with any other, for example Oracle → Snowflake, Teradata extract → Databricks, or CSV extract → Postgres.

### Big tables

The heavy work runs inside each database or Spark cluster: totals, then one fingerprint per group
of keys. Only the groups that differ are drilled into, and only a few rows come back to your
computer. Old and new run at the same time. The number of groups grows with the table (about
2,000 rows a group, up to about a million groups). When very many rows differ, the report gives an
estimate of how many differ in all and explains a sample of them. Use `where:` to compare one
partition or day at a time.

```yaml
new:
  type: spark                 # inside a Databricks or EMR job it uses that cluster's session
  path: s3://lake/sales/fct_sales
  format: delta               # parquet | delta | iceberg | csv | json | orc
  where: business_date = '2026-12-01'
old:
  type: file
  path: s3://exports/legacy/sales/2026-12-01/*.parquet   # signs in with this machine's AWS login
```

## Differences it explains

Rounding · floating-point drift · CHAR padding · extra spaces · Unicode form · upper/lower case · NULL vs empty text · number written differently (`'007'` vs `7`) · data type change · time-zone shift · date cut-off · missing/extra rows · duplicate keys · NULL keys · missing columns.

Edge cases such as TIMESTAMPTZ (compared in UTC), fractions of a second, JSON/binary columns and empty tables are covered in the [guide](https://chetan864.github.io/parityhawk/guide.html#edge).
Run `parityhawk patterns` for the full list.

## Verdicts and exit codes

| Verdict | Meaning | Exit code |
|---|---|---|
| ✅ MATCH | Same answers (or every difference accepted) | 0 |
| ❌ MISMATCH | Some differences have no known cause | 1 |
| 🟡 EXPLAINED | Every difference has a known cause, but you have not accepted them yet | 2 |
| Error | Bad config, connection failed, … | 3 |

## Retention and deletion

ParityHawk keeps no data of its own between runs: the only things it stores are the report folders you ask for with `--out`. Nothing is deleted on its own. When reports pile up (for example one dated folder a day), delete the old ones:

```bash
parityhawk purge /opt/parity/reports --older-than 180        # lists what would go; deletes nothing
parityhawk purge /opt/parity/reports --older-than 180 --yes  # deletes it
```

Only files ParityHawk writes (`report.html`, `result.json`, `summary.html`, `summary.json`) in folders it made are deleted, then any folder left empty. Anything else you keep there stays. Set `PARITYHAWK_RETENTION_DAYS=180` to make that the default period for a scheduled clean-up. ParityHawk Pro's run history has its own settings.

## Use it from your own systems (API)

```
parityhawk api --pairs ./pairs
```

This starts an open API on your own computer and prints its token. From any language:

```
curl http://127.0.0.1:8703/v1/compare-rows \
  -H "Authorization: Bearer YOUR-TOKEN" -H "Content-Type: application/json" \
  -d '{"key": "id", "old": [{"id": 1, "amount": 10.0}, {"id": 2, "amount": 5.55}], "new": [{"id": 1, "amount": 10.0}, {"id": 2, "amount": 5.56}]}'
```

It listens only on your computer unless you choose otherwise. `/openapi.json` describes every call. With `--keys` each app gets
its own token, allowed calls, speed limit and end date. Long work can run in the background: send `Prefer: respond-async`.
[All the calls, a beginner guide and a runbook](https://chetan864.github.io/api.html#parityhawk)

## Plans

| Plan | Who | Price |
|---|---|---|
| **Free** (this repo, MIT) | Engineers | $0 |
| **Pro**: offline progress dashboard, Ask box, run history, root-cause hints | 1 person | $499 one-time + tax |
| **Team**: approvals with approver, reason and ticket; auditor sign-off pack | Up to 10 people | $2,490 / year + tax |
| **Enterprise**: PowerCenter/Autosys/CSV import, unlimited users, priority support | One organisation | $9,900 / year + tax |

Buy at [chetan864.github.io/parityhawk](https://chetan864.github.io/parityhawk/#plans). Checkout by Paddle (Merchant of Record); 30-day refunds.

## Feedback

After a normal run at a terminal, ParityHawk prints one line on stderr with a link to
[its GitHub issues page](https://github.com/chetan864/parityhawk/issues), where you can say what worked, what broke
or what you'd want next. That's all it does: it makes no network call and sends nothing. The line stays off with
`--json` or `--quiet`, in CI, and when output goes to a file or pipe. To turn it off, set `PARITYHAWK_NO_FEEDBACK=1`
(or `HAWK_NO_FEEDBACK=1` for every Hawk tool).

## Licence

MIT. See [LICENSE](LICENSE). Contact: chetan.vs9202@gmail.com
