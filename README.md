# sql-schema-drift-guard

Zero-dependency Python DDL snapshot diff & SQL migration safety checker for CI pipelines. Catches silent breaking schema changes (`DROP TABLE`, `DROP COLUMN`, `TYPE` narrowing, `ADD NOT NULL` without `DEFAULT`, missing `NOT VALID` constraints, and non-concurrent indexes) before production deployments.

## Features
- **Zero external dependencies:** Python 3.10+ standard library only (`pip install` unnecessary).
- **Two modes:**
  - `diff <baseline.sql> <candidate.sql>` — compares two full DDL snapshots across normalized types (`INT4`/`INT` -> `INTEGER`, `INT8` -> `BIGINT`, `CHARACTER VARYING(n)` -> `VARCHAR(n)`), nullability, column drops, table drops, and unindexed foreign keys.
  - `lint <migration.sql>` — audits raw migration scripts for lock hazards (`ALTER COLUMN ... TYPE`, `ADD CONSTRAINT` without `NOT VALID`, `CREATE INDEX` without `CONCURRENTLY`, `ADD NOT NULL` without `DEFAULT`).
- **Deterministic CI exit codes:** `0` clean, `1` warning (when `--strict`), `2` critical breaking/locking hazard. Supports `--json` output.

## Measured Benchmark (Python 3.15.2, Zero Dependencies)

Run `python benchmark_drift.py` to reproduce on your machine (`benchmark_results.json`):

| Schema Size (Tables) | Total SQL Pair Size | Mean Parse + Diff Time | Throughput (tables/s) | Injected Hazards Caught |
|---:|---:|---:|---:|---:|
| 100 | 45,714 B | 60.05 ms | 1,665.4 | 4 |
| 500 | 231,353 B | 295.37 ms | 1,692.8 | 14 |
| 2,000 | 933,338 B | 1,166.61 ms | 1,714.4 | 52 |
| 5,000 | 2,343,284 B | 3,069.59 ms | 1,628.9 | 129 |

## Quick Start
```bash
python test_schema_drift_guard.py
python schema_drift_guard.py diff examples/baseline.sql examples/candidate_breaking.sql --strict
python schema_drift_guard.py diff examples/baseline.sql examples/candidate_safe.sql --strict --json
```

## Author & License
MIT License — Santiago Zazo (https://github.com/Eelprofesor14/sql-schema-drift-guard)
