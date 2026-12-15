"""E4 (G2): compare the v1 same-engine verifier with the independent verifier. Offline; no API calls.

Part A, semantic fault injection: for each answerable task in the chosen split, the oracle plan is
mutated in ways a planner can plausibly get wrong (wrong column, wrong operation, dropped filter,
row count taken from one column) plus the original value corruption. A mutation is kept only if
it changes the answer, so every kept case is a genuinely wrong output. Each verifier sees the
question, the (possibly wrong) plan and its executed output.

Part B, replay: the plans and outputs saved in an earlier E3 result file are re-checked by the
independent verifier, so its effect on real model plans is measured without new API calls.
"""
import argparse
import copy
import json
import sys
from collections import defaultdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dataproof.core import AnalysisError, execute_plan, load_table, verify
from dataproof.verifier import values_match, verify_independent

SWAP_OP = {"sum": "mean", "mean": "sum", "max": "min", "min": "max", "median": "mean", "nunique": "count"}


def mutations(plan, frame):
    out = []
    op, col = plan["operation"], plan.get("column")
    numeric = [c for c in frame.columns if pd.api.types.is_numeric_dtype(frame[c]) and frame[c].notna().any()]
    filter_cols = {f["column"] for f in plan.get("filters", [])}
    if op != "count" and col is not None:
        for other in numeric:
            if other != col and other not in filter_cols:
                out.append(("wrong_column", {**copy.deepcopy(plan), "column": other}))
                break
    if op in SWAP_OP:
        out.append(("wrong_operation", {**copy.deepcopy(plan), "operation": SWAP_OP[op]}))
    if plan.get("filters"):
        out.append(("dropped_filter", {**copy.deepcopy(plan), "filters": []}))
    if op == "count" and col is None:
        with_missing = [c for c in frame.columns if frame[c].isna().any()] or list(frame.columns)
        out.append(("count_one_column", {**copy.deepcopy(plan), "column": with_missing[0]}))
    return out


def verdicts(question, plan, frame, output):
    return {"v1_same_engine": verify(copy.deepcopy(plan), frame, output)["passed"],
            "sql_only": verify_independent(question, plan, frame, output, semantic=False)["passed"],
            "sql_plus_critic": verify_independent(question, plan, frame, output)["passed"]}


def fault_injection(tasks, root, split):
    rows = []
    for task in tasks:
        if task["split"] != split or not task.get("oracle_plan"):
            continue
        frame = load_table(root / task["file"])
        plan = copy.deepcopy(task["oracle_plan"])
        clean = execute_plan(copy.deepcopy(plan), frame)
        rows.append({"id": task["id"], "kind": "clean", **verdicts(task["question"], plan, frame, clean)})
        corrupted = dict(clean)
        corrupted["value"] = clean["value"] + 1 if isinstance(clean["value"], (int, float)) else "corrupted"
        rows.append({"id": task["id"], "kind": "value_corruption", **verdicts(task["question"], plan, frame, corrupted)})
        for kind, wrong in mutations(plan, frame):
            try:
                wrong_out = execute_plan(copy.deepcopy(wrong), frame)
            except (AnalysisError, TypeError, ValueError):
                continue
            if values_match(wrong_out["value"], task["expected"], rel=1e-6, abs_tol=1e-6):
                continue  # mutation did not change the answer, so it is not an error case
            rows.append({"id": task["id"], "kind": kind, **verdicts(task["question"], wrong, frame, wrong_out)})
    summary = defaultdict(dict)
    for kind in sorted({r["kind"] for r in rows}):
        subset = [r for r in rows if r["kind"] == kind]
        for name in ("v1_same_engine", "sql_only", "sql_plus_critic"):
            rate = sum(r[name] for r in subset) / len(subset)
            summary[kind][name] = {"cases": len(subset),
                                   ("clean_acceptance" if kind == "clean" else "detection_rate"): rate if kind == "clean" else 1 - rate}
    return dict(summary), rows


def replay(result_file, tasks, root):
    by_id = {t["id"]: t for t in tasks}
    frames, rows = {}, []
    for run in json.loads(Path(result_file).read_text(encoding="utf-8"))["rows"]:
        if run["status"] != "answered":
            continue
        task = by_id[run["id"]]
        plan = next((t["plan"] for t in reversed(run["trace"]) if t["state"] == "plan"), None)
        output = next((t["output"] for t in run["trace"] if t["state"] == "execute"), None)
        if plan is None or output is None:
            continue
        frame = frames.setdefault(task["file"], load_table(root / task["file"]))
        verdict = verify_independent(task["question"], plan, frame, output)
        rows.append({"id": run["id"], "split": task["split"], "repeat": run["repeat"], "correct": bool(run["correct"]),
                     "independent_passed": verdict["passed"], "reason": verdict.get("reason", "")})
    summary = {}
    for split in sorted({r["split"] for r in rows}):
        s = [r for r in rows if r["split"] == split]
        wrong = [r for r in s if not r["correct"]]
        right = [r for r in s if r["correct"]]
        summary[split] = {"answered_runs": len(s), "wrong_answers": len(wrong),
                          "wrong_answers_caught": sum(not r["independent_passed"] for r in wrong),
                          "correct_answers": len(right),
                          "correct_answers_falsely_rejected": sum(not r["independent_passed"] for r in right)}
    return summary, rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default="data/dsbench_derived/manifest.json")
    ap.add_argument("--split", default="test")
    ap.add_argument("--replay", default="results/E3_dsbench_derived.json")
    ap.add_argument("--output", default="results/E4_semantic_verifier.json")
    args = ap.parse_args()
    manifest = Path(args.manifest).resolve()
    tasks = json.loads(manifest.read_text(encoding="utf-8"))
    fi_summary, fi_rows = fault_injection(tasks, manifest.parent, args.split)
    rp_summary, rp_rows = replay(args.replay, tasks, manifest.parent)
    result = {"fault_injection_split": args.split, "fault_injection": fi_summary,
              "replay_source": args.replay, "replay": rp_summary,
              "note": "Critic rules were written after the validation-split row-count failures; "
                      "test-split numbers are the unbiased ones.",
              "fault_injection_rows": fi_rows, "replay_rows": rp_rows}
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"fault_injection": fi_summary, "replay": rp_summary}, indent=2))


if __name__ == "__main__":
    main()
