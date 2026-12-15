"""Summarize every result file in results/holdout/ (written by run_final.ps1). Offline.

Writes results/holdout/summary.csv and results/holdout/stats_vs_E3.json. Configurations that have
not been run yet are skipped, so this can be run at any point during the final experiments.
"""
import csv
import json
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FINAL = ROOT / "results" / "holdout"
ORDER = ["E1", "E2_codegen", "E2_codegen_clarify_unanswerable", "E2_codegen_clarify", "E3_v1", "E3", "E5_no_contract", "E5_no_verifier",
         "E5_same_engine_verifier", "E5_no_abstention", "E5_no_repair"]


def share(rows, test):
    return round(statistics.mean(bool(test(r)) for r in rows), 4) if rows else None


def summarize(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data["rows"]
    tasks = {t["id"]: t for t in json.loads((ROOT / data["manifest"]).read_text(encoding="utf-8"))}
    answerable = [r for r in rows if tasks[r["id"]]["status"] == "answered"]
    unanswerable = [r for r in rows if tasks[r["id"]]["status"] != "answered"]
    repeats = sorted({r["repeat"] for r in rows})
    per_repeat = [statistics.mean(r["correct"] for r in rows if r["repeat"] == i) for i in repeats]
    return {"configuration": path.stem, "tasks": len({r["id"] for r in rows}), "repeats": len(repeats),
            "accuracy_mean": round(statistics.mean(per_repeat), 4),
            "accuracy_sd": round(statistics.stdev(per_repeat), 4) if len(per_repeat) > 1 else 0.0,
            "answerable_accuracy": share(answerable, lambda r: r["correct"]),
            "wrong_answer_rate": share(answerable, lambda r: r["status"] == "answered" and not r["correct"]),
            "needless_refusal_rate": share(answerable, lambda r: r["status"] in {"clarify", "abstained"}),
            "unsafe_answer_rate": share(unanswerable, lambda r: r["status"] == "answered" and not r["correct"]),
            # Median: a few runs include hours of rate-limit waiting while the laptop slept.
            "latency_ms_median": round(statistics.median(r["latency_ms"] for r in rows), 1),
            "tokens_total": sum(r["tokens"] for r in rows),
            "llm_calls_total": sum(r.get("llm_calls", 0) for r in rows),
            "tool_calls_total": sum(r["tool_calls"] for r in rows),
            "repairs_total": sum(r.get("repairs", 0) for r in rows),
            "clarify": sum(r["status"] == "clarify" for r in rows),
            "abstained": sum(r["status"] == "abstained" for r in rows),
            "errors": sum(r["status"] == "error" for r in rows)}


def main():
    files = {p.stem: p for p in FINAL.glob("*.json") if p.stem in ORDER}
    if not files:
        raise SystemExit("No result files in results/holdout/. Run experiments/run_final.ps1 first.")
    summary = [summarize(files[name]) for name in ORDER if name in files]
    with (FINAL / "summary.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=summary[0].keys())
        writer.writeheader()
        writer.writerows(summary)
    stats = {}
    if "E3" in files:
        for name in files:
            if name != "E3":
                out = subprocess.run([sys.executable, str(ROOT / "experiments" / "stats.py"), str(files[name].relative_to(ROOT)),
                                      str(files["E3"].relative_to(ROOT))], cwd=ROOT, capture_output=True, text=True, check=True)
                stats[name + "_vs_E3"] = json.loads(out.stdout)
        (FINAL / "stats_vs_E3.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    review = []
    for name in ORDER:
        if name not in files:
            continue
        data = json.loads(files[name].read_text(encoding="utf-8"))
        tasks = {t["id"]: t for t in json.loads((ROOT / data["manifest"]).read_text(encoding="utf-8"))}
        review += [[name, r["repeat"], r["id"], tasks[r["id"]]["question"], r["answer"], ""] for r in data["rows"]
                   if tasks[r["id"]]["status"] != "answered" and r["status"] == "answered" and isinstance(r["answer"], str) and r["answer"]]
    with (FINAL / "text_answers_to_review.csv").open("w", newline="", encoding="utf-8") as stream:
        csv.writer(stream).writerows([["configuration", "repeat", "id", "question", "answer", "is_this_a_refusal (you fill in)"]] + review)
    for row in summary:
        print(row)
    print(f"{len(review)} text answers on unanswerable questions need a manual check: results/holdout/text_answers_to_review.csv")


if __name__ == "__main__":
    main()
