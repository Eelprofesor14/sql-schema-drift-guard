"""
sql-schema-drift-guard: Zero-dependency SQL DDL diff & migration safety checker.
Detects breaking schema drift and table-locking DDL migrations before deployment.

Author: Santiago Zazo (2026) | License: MIT
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


TYPE_WIDTH_RANK: Dict[str, int] = {
    "SMALLINT": 1,
    "INTEGER": 2,
    "BIGINT": 3,
    "REAL": 10,
    "DOUBLE PRECISION": 11,
}

SQL_COMMENT_LINE_RE = re.compile(r"--[^\n]*")
SQL_COMMENT_BLOCK_RE = re.compile(r"/\*.*?\*/", re.DOTALL)

CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_\"][A-Za-z0-9_$.\"]*)\s*\(",
    re.IGNORECASE,
)

CREATE_INDEX_RE = re.compile(
    r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?P<concurrently>CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(?P<idx>[A-Za-z_\"][A-Za-z0-9_$.\"]*)\s+ON\s+(?P<table>[A-Za-z_\"][A-Za-z0-9_$.\"]*)"
    r"(?:\s+USING\s+[A-Za-z_]+)?\s*\((?P<cols>[^)]+)\)",
    re.IGNORECASE,
)


@dataclass
class ColumnDef:
    name: str
    raw_type: str
    norm_type: str
    nullable: bool = True
    has_default: bool = False
    is_primary_key: bool = False
    references_table: Optional[str] = None


@dataclass
class TableDef:
    name: str
    columns: Dict[str, ColumnDef] = field(default_factory=dict)
    indexes: List[List[str]] = field(default_factory=list)


@dataclass
class Finding:
    severity: str  # "CRITICAL" or "WARNING"
    rule: str
    target: str
    message: str


def strip_sql_comments(sql: str) -> str:
    no_blocks = SQL_COMMENT_BLOCK_RE.sub(" ", sql)
    return SQL_COMMENT_LINE_RE.sub(" ", no_blocks)


def clean_ident(ident: str) -> str:
    cleaned = ident.strip().replace('"', "").lower()
    if "." in cleaned:
        cleaned = cleaned.split(".")[-1]
    return cleaned


def normalize_sql_type(raw: str) -> str:
    s = " ".join(raw.upper().split())
    s = re.sub(r"\s*\(\s*", "(", s)
    s = re.sub(r"\s*,\s*", ",", s)
    s = re.sub(r"\s*\)", ")", s)
    if s in ("INT", "INT4"):
        return "INTEGER"
    if s in ("INT8",):
        return "BIGINT"
    if s in ("INT2",):
        return "SMALLINT"
    if s in ("BOOL",):
        return "BOOLEAN"
    if s in ("FLOAT4",):
        return "REAL"
    if s in ("FLOAT8", "DOUBLE"):
        return "DOUBLE PRECISION"
    if s.startswith("CHARACTER VARYING"):
        return s.replace("CHARACTER VARYING", "VARCHAR", 1)
    return s


def split_top_level_commas(body: str) -> List[str]:
    parts: List[str] = []
    cur: List[str] = []
    depth = 0
    in_sq = False
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "'" and (i == 0 or body[i - 1] != "\\"):
            in_sq = not in_sq
            cur.append(ch)
        elif not in_sq:
            if ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth = max(0, depth - 1)
                cur.append(ch)
            elif ch == "," and depth == 0:
                item = "".join(cur).strip()
                if item:
                    parts.append(item)
                cur = []
            else:
                cur.append(ch)
        else:
            cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def parse_column_line(item: str) -> Optional[ColumnDef]:
    upper_item = item.strip().upper()
    constraint_starts = (
        "PRIMARY KEY",
        "FOREIGN KEY",
        "UNIQUE",
        "CHECK",
        "CONSTRAINT",
        "EXCLUDE",
    )
    if upper_item.startswith(constraint_starts):
        return None

    m = re.match(r'^([A-Za-z_"][A-Za-z0-9_"]*)\s+(.+)$', item.strip(), re.DOTALL)
    if not m:
        return None
    col_name = clean_ident(m.group(1))
    rest = m.group(2).strip()

    kw_match = re.search(
        r"\b(NOT\s+NULL|NULL|DEFAULT|PRIMARY\s+KEY|UNIQUE|CHECK|REFERENCES|GENERATED|COLLATE)\b",
        rest,
        re.IGNORECASE,
    )
    raw_type = rest[: kw_match.start()].strip() if kw_match else rest.strip()
    norm_type = normalize_sql_type(raw_type)

    nullable = not bool(re.search(r"\bNOT\s+NULL\b", rest, re.IGNORECASE))
    is_pk = bool(re.search(r"\bPRIMARY\s+KEY\b", rest, re.IGNORECASE))
    if is_pk:
        nullable = False
    has_default = bool(re.search(r"\bDEFAULT\b|\bGENERATED\b|\bSERIAL\b|\bBIGSERIAL\b", rest, re.IGNORECASE))

    ref_m = re.search(r"\bREFERENCES\s+([A-Za-z_\"][A-Za-z0-9_$.\"]*)", rest, re.IGNORECASE)
    ref_table = clean_ident(ref_m.group(1)) if ref_m else None

    return ColumnDef(
        name=col_name,
        raw_type=raw_type,
        norm_type=norm_type,
        nullable=nullable,
        has_default=has_default,
        is_primary_key=is_pk,
        references_table=ref_table,
    )


def parse_schema(sql_text: str) -> Dict[str, TableDef]:
    cleaned = strip_sql_comments(sql_text)
    tables: Dict[str, TableDef] = {}

    for m in CREATE_TABLE_RE.finditer(cleaned):
        table_name = clean_ident(m.group(1))
        start_idx = m.end()
        depth = 1
        i = start_idx
        in_sq = False
        while i < len(cleaned) and depth > 0:
            ch = cleaned[i]
            if ch == "'" and (i == 0 or cleaned[i - 1] != "\\"):
                in_sq = not in_sq
            elif not in_sq:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
            i += 1
        if depth != 0:
            continue
        body = cleaned[start_idx : i - 1]
        tdef = tables.setdefault(table_name, TableDef(name=table_name))

        for item in split_top_level_commas(body):
            up = item.strip().upper()
            fk_m = re.match(
                r"(?:CONSTRAINT\s+\S+\s+)?FOREIGN\s+KEY\s*\(([^)]+)\)\s*REFERENCES\s+([A-Za-z_\"][A-Za-z0-9_$.\"]*)",
                item.strip(),
                re.IGNORECASE,
            )
            if fk_m:
                fk_cols = [clean_ident(c) for c in fk_m.group(1).split(",")]
                ref_tbl = clean_ident(fk_m.group(2))
                for fc in fk_cols:
                    if fc in tdef.columns:
                        tdef.columns[fc].references_table = ref_tbl
                continue

            pk_m = re.match(
                r"(?:CONSTRAINT\s+\S+\s+)?PRIMARY\s+KEY\s*\(([^)]+)\)",
                item.strip(),
                re.IGNORECASE,
            )
            if pk_m:
                pk_cols = [clean_ident(c) for c in pk_m.group(1).split(",")]
                for pc in pk_cols:
                    if pc in tdef.columns:
                        tdef.columns[pc].is_primary_key = True
                        tdef.columns[pc].nullable = False
                if pk_cols:
                    tdef.indexes.append(pk_cols)
                continue

            if up.startswith(("UNIQUE", "CHECK", "CONSTRAINT", "EXCLUDE")):
                uq_m = re.search(r"\bUNIQUE\s*\(([^)]+)\)", item.strip(), re.IGNORECASE)
                if uq_m:
                    uq_cols = [clean_ident(c) for c in uq_m.group(1).split(",")]
                    tdef.indexes.append(uq_cols)
                continue

            col = parse_column_line(item)
            if col is not None:
                tdef.columns[col.name] = col
                if col.is_primary_key:
                    tdef.indexes.append([col.name])

    for idx_m in CREATE_INDEX_RE.finditer(cleaned):
        tname = clean_ident(idx_m.group("table"))
        raw_cols = [clean_ident(c.split()[0]) for c in idx_m.group("cols").split(",") if c.strip()]
        if tname in tables and raw_cols:
            tables[tname].indexes.append(raw_cols)

    return tables


def classify_type_change(old_type: str, new_type: str) -> Optional[str]:
    if old_type == new_type:
        return None
    if old_type in TYPE_WIDTH_RANK and new_type in TYPE_WIDTH_RANK:
        if TYPE_WIDTH_RANK[new_type] < TYPE_WIDTH_RANK[old_type]:
            return "TYPE_NARROWING"
        return None

    m_old_v = re.match(r"^VARCHAR\((\d+)\)$", old_type)
    m_new_v = re.match(r"^VARCHAR\((\d+)\)$", new_type)
    if old_type == "TEXT" and m_new_v:
        return "TYPE_NARROWING"
    if m_old_v and new_type == "TEXT":
        return None
    if m_old_v and m_new_v:
        if int(m_new_v.group(1)) < int(m_old_v.group(1)):
            return "TYPE_NARROWING"
        return None

    m_old_num = re.match(r"^NUMERIC\((\d+),(\d+)\)$", old_type)
    m_new_num = re.match(r"^NUMERIC\((\d+),(\d+)\)$", new_type)
    if m_old_num and m_new_num:
        if int(m_new_num.group(1)) < int(m_old_num.group(1)) or int(m_new_num.group(2)) < int(m_old_num.group(2)):
            return "TYPE_NARROWING"
        return None

    return "TYPE_CHANGED"


def diff_schemas(baseline_sql: str, candidate_sql: str) -> List[Finding]:
    base = parse_schema(baseline_sql)
    cand = parse_schema(candidate_sql)
    findings: List[Finding] = []

    for tname in sorted(base):
        if tname not in cand:
            findings.append(
                Finding("CRITICAL", "DROP_TABLE", tname, f"Table '{tname}' was removed from candidate schema.")
            )
            continue

        b_tbl = base[tname]
        c_tbl = cand[tname]

        for cname, b_col in sorted(b_tbl.columns.items()):
            if cname not in c_tbl.columns:
                findings.append(
                    Finding("CRITICAL", "DROP_COLUMN", f"{tname}.{cname}", f"Column '{tname}.{cname}' was dropped.")
                )
                continue
            c_col = c_tbl.columns[cname]

            t_issue = classify_type_change(b_col.norm_type, c_col.norm_type)
            if t_issue is not None:
                findings.append(
                    Finding(
                        "CRITICAL",
                        t_issue,
                        f"{tname}.{cname}",
                        f"Column '{tname}.{cname}' type changed from {b_col.norm_type} to {c_col.norm_type}.",
                    )
                )

            if b_col.nullable and not c_col.nullable:
                findings.append(
                    Finding(
                        "CRITICAL",
                        "SET_NOT_NULL",
                        f"{tname}.{cname}",
                        f"Existing nullable column '{tname}.{cname}' became NOT NULL (may fail on existing NULL rows).",
                    )
                )

        for cname, c_col in sorted(c_tbl.columns.items()):
            if cname not in b_tbl.columns and not c_col.nullable and not c_col.has_default:
                findings.append(
                    Finding(
                        "CRITICAL",
                        "NOT_NULL_WITHOUT_DEFAULT",
                        f"{tname}.{cname}",
                        f"New NOT NULL column '{tname}.{cname}' lacks a DEFAULT expression.",
                    )
                )

    for tname, c_tbl in sorted(cand.items()):
        leading_indexed = {idx[0] for idx in c_tbl.indexes if idx}
        for cname, c_col in sorted(c_tbl.columns.items()):
            if c_col.references_table and not c_col.is_primary_key and cname not in leading_indexed:
                findings.append(
                    Finding(
                        "WARNING",
                        "UNINDEXED_FOREIGN_KEY",
                        f"{tname}.{cname}",
                        f"Foreign key column '{tname}.{cname}' (-> {c_col.references_table}) has no leading index.",
                    )
                )

    return findings


def lint_migration(migration_sql: str) -> List[Finding]:
    cleaned = strip_sql_comments(migration_sql)
    statements = [s.strip() for s in cleaned.split(";") if s.strip()]
    findings: List[Finding] = []

    for stmt in statements:
        if re.search(r"\bDROP\s+TABLE\b", stmt, re.IGNORECASE):
            findings.append(Finding("CRITICAL", "DROP_TABLE", "migration", f"Destructive statement: {stmt[:80]}"))
        if re.search(r"\bDROP\s+COLUMN\b", stmt, re.IGNORECASE):
            findings.append(Finding("CRITICAL", "DROP_COLUMN", "migration", f"Breaking column drop: {stmt[:80]}"))
        if re.search(r"\bTRUNCATE\b", stmt, re.IGNORECASE):
            findings.append(Finding("CRITICAL", "TRUNCATE_TABLE", "migration", f"Data-loss TRUNCATE: {stmt[:80]}"))
        if re.search(r"\bADD\s+(?:COLUMN\s+)?\S+.*\bNOT\s+NULL\b", stmt, re.IGNORECASE) and not re.search(
            r"\bDEFAULT\b", stmt, re.IGNORECASE
        ):
            findings.append(
                Finding("CRITICAL", "NOT_NULL_WITHOUT_DEFAULT", "migration", f"ADD NOT NULL without DEFAULT: {stmt[:80]}")
            )
        if re.search(r"\bALTER\s+TABLE\b.*\bALTER\s+COLUMN\b.*\bTYPE\b", stmt, re.IGNORECASE):
            findings.append(
                Finding("CRITICAL", "ALTER_COLUMN_TYPE_LOCK", "migration", f"Table-rewrite lock risk: {stmt[:80]}")
            )
        if re.search(r"\bALTER\s+TABLE\b.*\bADD\s+CONSTRAINT\b", stmt, re.IGNORECASE) and not re.search(
            r"\bNOT\s+VALID\b", stmt, re.IGNORECASE
        ):
            findings.append(
                Finding(
                    "CRITICAL",
                    "CONSTRAINT_MISSING_NOT_VALID",
                    "migration",
                    f"ADD CONSTRAINT without NOT VALID holds ACCESS EXCLUSIVE lock: {stmt[:80]}",
                )
            )
        if re.search(r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\b", stmt, re.IGNORECASE) and not re.search(
            r"\bCONCURRENTLY\b", stmt, re.IGNORECASE
        ):
            findings.append(
                Finding(
                    "WARNING",
                    "INDEX_MISSING_CONCURRENTLY",
                    "migration",
                    f"CREATE INDEX without CONCURRENTLY blocks table writes: {stmt[:80]}",
                )
            )

    return findings


def evaluate_exit_code(findings: Sequence[Finding], strict: bool) -> int:
    if any(f.severity == "CRITICAL" for f in findings):
        return 2
    if strict and any(f.severity == "WARNING" for f in findings):
        return 1
    return 0


def format_report(findings: Sequence[Finding], as_json: bool, strict: bool) -> str:
    crit = sum(1 for f in findings if f.severity == "CRITICAL")
    warn = sum(1 for f in findings if f.severity == "WARNING")
    code = evaluate_exit_code(findings, strict)
    if as_json:
        return json.dumps(
            {
                "critical_count": crit,
                "warning_count": warn,
                "exit_code": code,
                "findings": [asdict(f) for f in findings],
            },
            indent=2,
        )
    if not findings:
        return "OK: zero schema drift or migration hazards found."
    lines = [f"Found {crit} CRITICAL and {warn} WARNING issues (exit {code}):"]
    for f in findings:
        lines.append(f"  [{f.severity}] {f.rule} ({f.target}): {f.message}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SQL DDL diff & migration safety checker for CI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_diff = sub.add_parser("diff", help="Compare baseline.sql against candidate.sql")
    p_diff.add_argument("baseline", type=Path)
    p_diff.add_argument("candidate", type=Path)
    p_diff.add_argument("--strict", action="store_true", help="Exit 1 on warnings")
    p_diff.add_argument("--json", action="store_true", help="Emit JSON output")

    p_lint = sub.add_parser("lint", help="Check a SQL migration script for locking/breaking DDL")
    p_lint.add_argument("migration", type=Path)
    p_lint.add_argument("--strict", action="store_true", help="Exit 1 on warnings")
    p_lint.add_argument("--json", action="store_true", help="Emit JSON output")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.command == "diff":
        b_sql = args.baseline.read_text(encoding="utf-8")
        c_sql = args.candidate.read_text(encoding="utf-8")
        findings = diff_schemas(b_sql, c_sql)
    else:
        m_sql = args.migration.read_text(encoding="utf-8")
        findings = lint_migration(m_sql)

    print(format_report(findings, as_json=args.json, strict=args.strict))
    return evaluate_exit_code(findings, strict=args.strict)


if __name__ == "__main__":
    sys.exit(main())
