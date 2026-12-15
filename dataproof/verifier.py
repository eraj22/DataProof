"""Independent verifier (G2).

The original verifier re-ran ``execute_plan`` on the same plan, so it could only catch an
output that had been altered after execution. This module adds two checks that do not share
code with the executor:

1. ``sql_recompute`` recomputes the contract with SQLite instead of pandas (a different engine
   and a different code path), so a bug in the pandas executor does not verify itself.
2. ``semantic_check`` compares the question with the contract. It only reports a problem when
   the question states an intent clearly (for example "how many rows" or "average") and the
   contract contradicts it. Questions without a detectable intent pass, so the critic does not
   reject unusual phrasings by default.
"""
import math
import re
import sqlite3

import pandas as pd

OP_WORDS = {
    "mean": ["average", "mean"],
    "sum": ["total", "sum of", "sum"],
    "max": ["maximum", "highest", "largest", "max"],
    "min": ["minimum", "lowest", "smallest", "min"],
    "median": ["median"],
    "nunique": ["distinct", "unique"],
    "count": ["how many", "count", "number of"],
}
ROW_COUNT = re.compile(r"\b(how many (rows|records|entries)|number of (rows|records|entries)|row count)\b")
FILTER_WORDS = {
    "gt": ["greater than", "more than", "above", "over"],
    "ge": ["at least", "greater than or equal"],
    "lt": ["less than", "fewer than", "below", "under"],
    "le": ["at most", "less than or equal"],
}
SQL_OPS = {"eq": "=", "ne": "!=", "gt": ">", "ge": ">=", "lt": "<", "le": "<="}


def _quote(name):
    return '"' + str(name).replace('"', '""') + '"'


def _norm(value):
    """Make pandas and SQLite values comparable."""
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, pd.Timestamp):
        return str(value)
    return value


def values_match(a, b, rel=1e-9, abs_tol=1e-9):
    a, b = _norm(a), _norm(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), rel_tol=rel, abs_tol=abs_tol)
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return False
        key = lambda r: repr(sorted((k, repr(_norm(v))) for k, v in r.items() if k != "value"))
        a_sorted, b_sorted = sorted(a, key=key), sorted(b, key=key)
        for ra, rb in zip(a_sorted, b_sorted):
            if set(ra) != set(rb):
                return False
            if not all(values_match(ra[k], rb[k], rel, abs_tol) for k in ra):
                return False
        return True
    return a == b


def sql_recompute(plan, frame):
    """Recompute a validated contract with SQLite. Returns {value, rows_used}."""
    conn = sqlite3.connect(":memory:")
    try:
        frame.to_sql("t", conn, index=False)
        where, params = [], []
        for f in plan.get("filters", []) or []:
            column = frame[f["column"]]
            if pd.api.types.is_numeric_dtype(column):
                where.append(f"{_quote(f['column'])} {SQL_OPS[f['op']]} ?")
                params.append(float(f["value"]))
            else:  # the pandas executor compares strings, with missing values rendered as 'nan'
                where.append(f"COALESCE(CAST({_quote(f['column'])} AS TEXT), 'nan') {SQL_OPS[f['op']]} ?")
                params.append(str(f["value"]))
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        rows_used = conn.execute("SELECT COUNT(*) FROM t" + where_sql, params).fetchone()[0]
        op, col = plan["operation"], plan.get("column")
        groups = plan.get("group_by", []) or []
        if op == "median":
            value = _sql_median(conn, col, where_sql, params, groups)
        else:
            if op == "count":
                agg = "COUNT(*)" if col is None else f"COUNT({_quote(col)})"
            elif op == "nunique":
                agg = f"COUNT(DISTINCT {_quote(col)})"
            elif op == "sum":
                agg = f"COALESCE(SUM({_quote(col)}), 0)"
            else:
                agg = {"mean": "AVG", "min": "MIN", "max": "MAX"}[op] + f"({_quote(col)})"
            if groups:
                keys = ", ".join(_quote(g) for g in groups)
                cur = conn.execute(f"SELECT {keys}, {agg} FROM t{where_sql} GROUP BY {keys}", params)
                value = [dict(zip(groups + ["value"], row)) for row in cur.fetchall()]
            else:
                value = conn.execute(f"SELECT {agg} FROM t{where_sql}", params).fetchone()[0]
        return {"value": value, "rows_used": rows_used}
    finally:
        conn.close()


def _sql_median(conn, col, where_sql, params, groups):
    def median_of(extra_where, extra_params):
        clause = where_sql + (" AND " if where_sql else " WHERE ") + f"{_quote(col)} IS NOT NULL" + extra_where
        values = [r[0] for r in conn.execute(f"SELECT {_quote(col)} FROM t{clause} ORDER BY {_quote(col)}",
                                             params + extra_params)]
        if not values:
            return None
        mid = len(values) // 2
        return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2
    if not groups:
        return median_of("", [])
    keys = ", ".join(_quote(g) for g in groups)
    out = []
    for key in conn.execute(f"SELECT DISTINCT {keys} FROM t{where_sql}", params).fetchall():
        extra = "".join(f" AND {_quote(g)} IS ?" for g in groups)
        out.append(dict(zip(groups + ["value"], list(key) + [median_of(extra, list(key))])))
    return out


def mentioned_columns(question, frame):
    """Columns whose exact name appears in the question, longest names first, without overlaps."""
    q = question.lower()
    found, taken = [], []
    for col in sorted(frame.columns, key=lambda c: -len(str(c))):
        pattern = r"(?<![\w.])" + re.escape(str(col).lower()) + r"(?![\w.])"
        for m in re.finditer(pattern, q):
            if not any(m.start() < e and s < m.end() for s, e in taken):
                taken.append((m.start(), m.end()))
                found.append(col)
                break
    return found


def semantic_check(question, plan, frame):
    """Return a list of contradictions between the question and the contract."""
    q = " " + question.lower() + " "
    issues = []
    op, col = plan.get("operation"), plan.get("column")
    filters = plan.get("filters", []) or []
    if ROW_COUNT.search(q):
        if op != "count" or col is not None:
            issues.append("The question asks for a row count, so the contract must use count with column null; "
                          "counting one column skips its missing values.")
        return issues
    mentioned = mentioned_columns(question, frame)
    q_intent = q  # column names such as "Number of Small systems" must not count as intent words
    for c in mentioned:
        q_intent = re.sub(r"(?<![\w.])" + re.escape(str(c).lower()) + r"(?![\w.])", " ", q_intent)
    intended = [name for name, words in OP_WORDS.items()
                if any(re.search(r"\b" + re.escape(w) + r"\b", q_intent) for w in words)]
    if len(intended) == 1 and op != intended[0]:
        issues.append(f"The question asks for '{intended[0]}' but the contract uses '{op}'.")
    filter_cols = {f["column"] for f in filters}
    metric_candidates = [c for c in mentioned if c not in filter_cols]
    if op not in {"count", None} and metric_candidates and col not in mentioned:
        issues.append(f"The contract uses column '{col}', which the question does not mention; "
                      f"the question mentions {metric_candidates}.")
    wants_filter = [name for name, words in FILTER_WORDS.items()
                    if any(re.search(r"\b" + re.escape(w) + r"\b", q) for w in words)]
    if "ge" in wants_filter and "gt" in wants_filter:  # "greater than or equal" also contains "greater than"
        wants_filter.remove("gt")
    if "le" in wants_filter and "lt" in wants_filter:
        wants_filter.remove("lt")
    if re.search(r"\b(where|whose|with)\b", q) and wants_filter and not filters:
        issues.append("The question states a condition but the contract has no filter.")
    if len(wants_filter) == 1 and filters and not any(f["op"] == wants_filter[0] for f in filters):
        issues.append(f"The question's comparison is '{wants_filter[0]}' but no filter uses it.")
    for f in filters:
        if mentioned and f["column"] not in mentioned:
            issues.append(f"Filter column '{f['column']}' is not mentioned in the question.")
    return issues


def verify_independent(question, plan, frame, output, semantic=True):
    """Verdict from SQL recomputation plus the question-to-contract critic."""
    checks = {"plan_valid": True}
    try:
        expected = sql_recompute(plan, frame)
    except (sqlite3.Error, KeyError, TypeError, ValueError) as exc:
        return {"passed": False, "checks": {"plan_valid": True, "sql_recompute": False},
                "reason": "SQL recomputation failed: " + str(exc)}
    checks["sql_value_match"] = values_match(expected["value"], output.get("value"))
    checks["sql_rows_match"] = expected["rows_used"] == output.get("rows_used")
    checks["source_columns"] = sorted(set(([plan.get("column")] if plan.get("column") else [])
                                          + (plan.get("group_by") or []) + [f["column"] for f in plan.get("filters") or []]))
    issues = semantic_check(question, plan, frame) if semantic else []
    checks["semantic_issues"] = issues
    passed = checks["sql_value_match"] and checks["sql_rows_match"] and not issues
    verdict = {"passed": bool(passed), "checks": checks}
    if not passed:
        reasons = []
        if not checks["sql_value_match"]:
            reasons.append(f"SQL recomputation gave {expected['value']!r}, executor gave {output.get('value')!r}.")
        if not checks["sql_rows_match"]:
            reasons.append(f"SQL used {expected['rows_used']} rows, executor used {output.get('rows_used')}.")
        verdict["reason"] = " ".join(reasons + issues)
    return verdict
