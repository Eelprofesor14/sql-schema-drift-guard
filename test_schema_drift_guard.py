"""Automated unit tests for sql-schema-drift-guard."""

from __future__ import annotations

import json
from pathlib import Path

from benchmark_drift import run_benchmark
from schema_drift_guard import diff_schemas, evaluate_exit_code, lint_migration, main


BASELINE = """
CREATE TABLE organizations (
    id BIGINT PRIMARY KEY,
    slug VARCHAR(100) NOT NULL
);

CREATE TABLE invoices (
    id BIGINT PRIMARY KEY,
    org_id BIGINT NOT NULL REFERENCES organizations(id),
    amount_cents BIGINT NOT NULL,
    notes TEXT,
    legacy_code VARCHAR(16)
);
CREATE INDEX idx_invoices_org ON invoices (org_id);
"""

CANDIDATE_BREAKING = """
CREATE TABLE organizations (
    id BIGINT PRIMARY KEY,
    slug VARCHAR(40) NOT NULL
);

CREATE TABLE invoices (
    id BIGINT PRIMARY KEY,
    org_id INTEGER NOT NULL REFERENCES organizations(id),
    amount_cents INTEGER NOT NULL,
    tenant_key TEXT NOT NULL
);
"""

CANDIDATE_SAFE = """
CREATE TABLE organizations (
    id BIGINT PRIMARY KEY,
    slug VARCHAR(160) NOT NULL
);

CREATE TABLE invoices (
    id BIGINT PRIMARY KEY,
    org_id BIGINT NOT NULL REFERENCES organizations(id),
    amount_cents BIGINT NOT NULL,
    notes TEXT,
    legacy_code VARCHAR(64),
    status VARCHAR(24) NOT NULL DEFAULT 'open'
);
CREATE INDEX idx_invoices_org ON invoices (org_id);
"""


def test_breaking_drift_rules() -> None:
    findings = diff_schemas(BASELINE, CANDIDATE_BREAKING)
    rules = {(f.rule, f.target) for f in findings}
    assert ("TYPE_NARROWING", "organizations.slug") in rules
    assert ("TYPE_NARROWING", "invoices.amount_cents") in rules
    assert ("TYPE_NARROWING", "invoices.org_id") in rules
    assert ("DROP_COLUMN", "invoices.notes") in rules
    assert ("DROP_COLUMN", "invoices.legacy_code") in rules
    assert ("NOT_NULL_WITHOUT_DEFAULT", "invoices.tenant_key") in rules
    assert ("UNINDEXED_FOREIGN_KEY", "invoices.org_id") in rules
    assert evaluate_exit_code(findings, strict=False) == 2


def test_safe_widening_and_default() -> None:
    findings = diff_schemas(BASELINE, CANDIDATE_SAFE)
    assert findings == []
    assert evaluate_exit_code(findings, strict=True) == 0


def test_drop_table_and_nullable_tightening() -> None:
    cand = """
    CREATE TABLE invoices (
        id BIGINT PRIMARY KEY,
        org_id BIGINT NOT NULL REFERENCES organizations(id),
        amount_cents BIGINT NOT NULL,
        notes TEXT NOT NULL,
        legacy_code VARCHAR(16)
    );
    CREATE INDEX idx_invoices_org ON invoices (org_id);
    """
    findings = diff_schemas(BASELINE, cand)
    rules = {(f.rule, f.target) for f in findings}
    assert ("DROP_TABLE", "organizations") in rules
    assert ("SET_NOT_NULL", "invoices.notes") in rules


def test_migration_linter() -> None:
    bad_sql = """
    CREATE INDEX idx_orders_user ON orders (user_id);
    ALTER TABLE orders ADD COLUMN billing_code TEXT NOT NULL;
    ALTER TABLE orders ADD CONSTRAINT fk_org FOREIGN KEY (org_id) REFERENCES orgs(id);
    """
    findings = lint_migration(bad_sql)
    rules = {f.rule for f in findings}
    assert "INDEX_MISSING_CONCURRENTLY" in rules
    assert "NOT_NULL_WITHOUT_DEFAULT" in rules
    assert "CONSTRAINT_MISSING_NOT_VALID" in rules
    assert evaluate_exit_code(findings, strict=False) == 2

    safe_sql = """
    CREATE INDEX CONCURRENTLY idx_orders_user ON orders (user_id);
    ALTER TABLE orders ADD COLUMN billing_code TEXT NOT NULL DEFAULT 'none';
    ALTER TABLE orders ADD CONSTRAINT fk_org FOREIGN KEY (org_id) REFERENCES orgs(id) NOT VALID;
    """
    assert lint_migration(safe_sql) == []


def test_cli_json_and_examples(tmp_path: Path | None = None) -> None:
    root = Path(__file__).resolve().parent
    ex_base = root / "examples" / "baseline.sql"
    ex_bad = root / "examples" / "candidate_breaking.sql"
    ex_ok = root / "examples" / "candidate_safe.sql"
    if ex_base.exists() and ex_bad.exists() and ex_ok.exists():
        rc_bad = main(["diff", str(ex_base), str(ex_bad), "--json"])
        assert rc_bad == 2
        rc_ok = main(["diff", str(ex_base), str(ex_ok), "--strict"])
        assert rc_ok == 0


def test_benchmark_runs() -> None:
    root = Path(__file__).resolve().parent
    results = run_benchmark(root / "benchmark_results.json")
    assert [r["tables"] for r in results] == [100, 500, 2000, 5000]
    assert all(r["avg_ms"] > 0 for r in results)
    saved = json.loads((root / "benchmark_results.json").read_text(encoding="utf-8"))
    assert len(saved["scales"]) == 4


if __name__ == "__main__":
    test_breaking_drift_rules()
    test_safe_widening_and_default()
    test_drop_table_and_nullable_tightening()
    test_migration_linter()
    test_cli_json_and_examples()
    test_benchmark_runs()
    print("ALL SQL SCHEMA DRIFT GUARD TESTS AND BENCHMARKS PASSED")
