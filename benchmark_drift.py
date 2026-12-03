"""
Benchmark suite for sql-schema-drift-guard across synthetic 100 to 5,000 table schemas.
Measures actual parse + diff wall-clock latency in Python stdlib.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Dict, List

from schema_drift_guard import diff_schemas


def synthesize_schema(n_tables: int, inject_drift: bool = False) -> str:
    blocks: List[str] = []
    for i in range(n_tables):
        col_type = "INTEGER" if (inject_drift and i % 100 == 0) else "BIGINT"
        extra_col = ",\n    required_tag VARCHAR(32) NOT NULL" if (inject_drift and i % 150 == 1) else ""
        drop_col_block = "" if (inject_drift and i % 200 == 2) else ",\n    notes TEXT"
        fk_idx = (
            ""
            if (inject_drift and i % 250 == 3)
            else f"\nCREATE INDEX idx_tbl_{i}_org ON tbl_{i} (org_id);"
        )
        blocks.append(
            f"CREATE TABLE tbl_{i} (\n"
            f"    id BIGINT PRIMARY KEY,\n"
            f"    org_id {col_type} NOT NULL REFERENCES orgs(id),\n"
            f"    title VARCHAR(120) NOT NULL,\n"
            f"    payload JSONB DEFAULT '{{}}'{drop_col_block}{extra_col}\n"
            f");{fk_idx}"
        )
    return "\n\n".join(blocks)


def run_benchmark(out_path: Path | None = None) -> List[Dict[str, object]]:
    scales = [100, 500, 2000, 5000]
    results: List[Dict[str, object]] = []

    for n in scales:
        base_sql = synthesize_schema(n, inject_drift=False)
        cand_sql = synthesize_schema(n, inject_drift=True)
        # Warmup once for largest consistency, then average 3 runs
        runs_ms: List[float] = []
        findings_count = 0
        for _ in range(3):
            t0 = time.perf_counter()
            findings = diff_schemas(base_sql, cand_sql)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            runs_ms.append(elapsed_ms)
            findings_count = len(findings)

        avg_ms = sum(runs_ms) / len(runs_ms)
        results.append(
            {
                "tables": n,
                "sql_bytes_pair": len(base_sql) + len(cand_sql),
                "avg_ms": round(avg_ms, 2),
                "min_ms": round(min(runs_ms), 2),
                "tables_per_sec": round(n / (avg_ms / 1000.0), 1),
                "findings_detected": findings_count,
            }
        )

    payload = {
        "python_version": sys.version.split()[0],
        "scales": results,
    }
    target = out_path or (Path(__file__).resolve().parent / "benchmark_results.json")
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return results


if __name__ == "__main__":
    res = run_benchmark()
    print(json.dumps(res, indent=2))
