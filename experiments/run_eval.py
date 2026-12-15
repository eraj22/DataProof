"""Run one configuration on a labelled task manifest.

Every Groq reply is stored in llm_cache.jsonl next to the output file, keyed by model, messages and
repeat number. This gives three properties:

* A run that stops (quota, network, Ctrl+C) resumes without paying for finished calls again.
* Configurations that send the same first request (E3 and the verifier, repair and abstention
  ablations) share the same reply, so an ablation differs only in the component removed.
* A refused request is never scored. The run waits, or stops without writing a result file.
"""
import argparse
import hashlib
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dataproof import core
from dataproof.core import Config, ProviderError, load_table, run
from experiments.scoring import is_correct

MODES = {"E1": Config(provider="heuristic", contract=False, verifier=False, abstention=False, repair=False),
         "E2_codegen": Config(provider="codegen"),
         "E2_codegen_clarify": Config(provider="codegen", codegen_may_clarify=True),
         "E3": Config(),
         "E3_v1": Config(independent=False, repair=False),  # system as evaluated before the G2/repair upgrade
         "E3_offline_pilot": Config(provider="heuristic"),
         "E5_no_contract": Config(contract=False),
         "E5_no_verifier": Config(verifier=False),
         "E5_same_engine_verifier": Config(independent=False),
         "E5_no_abstention": Config(abstention=False),
         "E5_no_repair": Config(repair=False)}


class ReplyStore:
    """Append-only store of model replies. Holds prompts' hashes and replies, never the API key."""
    def __init__(self, path):
        self.path, self.repeat, self.data = Path(path), 0, {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue  # a line cut off by Ctrl+C; that call is simply repeated
                self.data[item["key"]] = item["entry"]

    def _key(self, request):
        return hashlib.sha256(json.dumps([self.repeat, request], sort_keys=True).encode()).hexdigest()

    def get(self, request):
        return self.data.get(self._key(request))

    def put(self, request, entry):
        key = self._key(request)
        self.data[key] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write("\n" + json.dumps({"key": key, "repeat": self.repeat, "entry": entry}))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True, help="JSON list of id,split,file,question,expected,status")
    ap.add_argument("--mode", choices=list(MODES), required=True)
    ap.add_argument("--split", choices=["dev", "validation", "test"], nargs="+", default=["test"])
    ap.add_argument("--only", choices=["answerable", "unanswerable"], help="Run a subset of the tasks")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--request-delay", type=float, default=4.0, help="Seconds between Groq requests to respect token limits")
    ap.add_argument("--max-wait-hours", type=float, default=6.0, help="Longest wait for one call before stopping")
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    if args.repeats < 1:
        ap.error("repeats must be positive")
    manifest = Path(args.manifest).resolve()
    items = json.loads(manifest.read_text(encoding="utf-8"))
    selected = [x for x in items if x["split"] in args.split]
    if args.only:
        selected = [x for x in selected if (x["status"] == "answered") == (args.only == "answerable")]
    if not selected:
        ap.error("no tasks for split")
    output = Path(args.output)
    store = core.CACHE = ReplyStore(output.parent / "llm_cache.jsonl")
    core.MAX_WAIT_S = args.max_wait_hours * 3600
    frames = {t["file"]: load_table(manifest.parent / t["file"]) for t in selected}
    rows, total = [], args.repeats * len(selected)
    for repeat in range(args.repeats):
        store.repeat = repeat
        for task in selected:
            calls_before = core.LIVE_CALLS
            t0 = time.perf_counter()
            try:
                result = run(task["question"], frames[task["file"]].copy(), MODES[args.mode])
            except ProviderError as exc:
                print(f"STOPPED {args.mode} at {len(rows)}/{total}: {exc}\n"
                      "Nothing was scored as wrong. Run the same command again to continue from here.")
                raise SystemExit(3)
            usage = result["usage"]
            latency = (time.perf_counter() - t0) * 1000 + usage.get("replayed_ms", 0) - usage.get("wait_ms", 0)
            rows.append({"id": task["id"], "split": task["split"], "mode": args.mode, "repeat": repeat,
                         "status": result["status"], "correct": int(is_correct(result, task)), "latency_ms": round(latency, 2),
                         "tokens": usage.get("total_tokens", 0), "tool_calls": sum(t["state"] == "execute" for t in result["trace"]),
                         "llm_calls": sum(t["state"] == "plan" and t.get("provider") in ("groq", "codegen") for t in result["trace"]),
                         "live_calls": core.LIVE_CALLS - calls_before,
                         "repairs": sum(t["state"] == "repair" for t in result["trace"]),
                         "answer": result["answer"], "trace": result["trace"]})
            if core.LIVE_CALLS > calls_before:
                if len(rows) % 20 == 0:
                    print(f"  {args.mode}: {len(rows)}/{total}", flush=True)
                time.sleep(args.request_delay)
    per_repeat = [statistics.mean(r["correct"] for r in rows if r["repeat"] == i) for i in range(args.repeats)]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"manifest": args.manifest, "manifest_sha256": hashlib.sha256(manifest.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "mode": args.mode, "split": args.split, "only": args.only,
        "model": core.os.getenv("GROQ_MODEL", "openai/gpt-oss-20b") if MODES[args.mode].provider != "heuristic" else None,
        "temperature": 0, "rows": rows, "accuracy_mean": statistics.mean(per_repeat),
        "accuracy_std": statistics.stdev(per_repeat) if args.repeats > 1 else None}, indent=2, default=str), encoding="utf-8")
    print(f"Saved {len(rows)} task runs to {output}")


if __name__ == "__main__":
    main()
