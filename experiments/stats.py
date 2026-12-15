"""Paired comparison of two saved result files on the same tasks. Offline.

Reports an exact McNemar test over task-level majority outcomes (one vote per task, so the three
repeats are not treated as independent samples) and a task-level bootstrap 95% CI for the
difference in mean accuracy.

Example:
    python experiments/stats.py results/E1_dsbench_derived.json results/E3_dsbench_derived.json
"""
import argparse
import json
import random
import statistics
from collections import defaultdict
from math import comb
from pathlib import Path


def per_task(path):
    rows = json.loads(Path(path).read_text(encoding="utf-8"))["rows"]
    acc = defaultdict(list)
    for r in rows:
        acc[r["id"]].append(r["correct"])
    return {k: statistics.mean(v) for k, v in acc.items()}


def mcnemar_exact(b, c):
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--boot", type=int, default=10000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--output")
    args = ap.parse_args()
    a, b = per_task(args.a), per_task(args.b)
    ids = sorted(set(a) & set(b))
    if not ids:
        raise SystemExit("The two files share no task ids.")
    only_b = sum(a[i] < 0.5 <= b[i] for i in ids)   # B right, A wrong (majority vote)
    only_a = sum(b[i] < 0.5 <= a[i] for i in ids)
    diffs = [b[i] - a[i] for i in ids]
    rng = random.Random(args.seed)
    boots = sorted(statistics.mean(rng.choice(diffs) for _ in ids) for _ in range(args.boot))
    result = {"a": args.a, "b": args.b, "shared_tasks": len(ids),
              "accuracy_a": statistics.mean(a[i] for i in ids), "accuracy_b": statistics.mean(b[i] for i in ids),
              "difference_b_minus_a": statistics.mean(diffs),
              "bootstrap_95ci": [boots[int(0.025 * args.boot)], boots[int(0.975 * args.boot) - 1]],
              "mcnemar": {"b_right_a_wrong": only_b, "a_right_b_wrong": only_a,
                          "p_value_exact": mcnemar_exact(only_b, only_a)}}
    text = json.dumps(result, indent=2)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
