"""E2: a DSBench-style code-writing agent run on the same tasks and metric as DataProof.

DSBench evaluates agents that read the task and the data, write code, run it, and report the
answer. This module reimplements that approach with the same Groq model and the same schema
profile DataProof receives: the model writes pandas code, the code runs in a separate Python
process, and a runtime error gets one self-debug turn (as in the Phase 1 B0 baseline). It has
no contract, no verifier and no clarification option.

This is a reimplementation of the base paper's *approach*, not the official DSBench agent code.

Safety: the model's code runs in a child process with a timeout, an empty working directory and
no API key in its environment. That limits accidents; it is not a security sandbox. Run it only
on your own machine with data you are allowed to process.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .core import AnalysisError, groq_json, profile

SYSTEM = """You are a data science agent. A pandas DataFrame named df has been loaded from the user's table, and pandas is imported as pd and numpy as np. Write Python code that answers the question and stores the final answer in a variable named result (a number, string, list or dict). Return only a JSON object {"code": "..."}. Do not read or write files and do not use the network."""

# Fairer E2 variant: same agent, but its prompt allows a question instead of an answer, in the
# same words DataProof's planner gets. It separates "was allowed to ask" from DataProof's design.
CLARIFY = """ If the user's metric, time range, grouping, or filter is materially ambiguous, return {"clarification": "a concise question"} instead and do not guess."""

RUNNER = r"""
import json, sys
import numpy as np
import pandas as pd
df = pd.read_pickle(sys.argv[1])
code = open(sys.argv[2], encoding="utf-8").read()
scope = {"df": df, "pd": pd, "np": np}
exec(code, scope)
result = scope.get("result")
def plain(v):
    if isinstance(v, pd.DataFrame):
        return v.reset_index().to_dict(orient="records")
    if isinstance(v, pd.Series):
        return v.item() if len(v) == 1 else v.to_dict()
    if hasattr(v, "item") and getattr(v, "ndim", 0) == 0:
        return v.item()
    return v
print("__RESULT__" + json.dumps(plain(result), default=str))
"""

TIMEOUT_S = 30


def execute_code(code, frame):
    """Run model-written code against the frame in a child process. Returns (value, error)."""
    with tempfile.TemporaryDirectory(prefix="dataproof_codegen_") as tmp:
        tmp = Path(tmp)
        frame.to_pickle(tmp / "df.pkl")
        (tmp / "code.py").write_text(code, encoding="utf-8")
        (tmp / "runner.py").write_text(RUNNER, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if "KEY" not in k.upper() and "TOKEN" not in k.upper()}
        try:
            proc = subprocess.run([sys.executable, "-I", str(tmp / "runner.py"), str(tmp / "df.pkl"), str(tmp / "code.py")],
                                  cwd=tmp, env=env, capture_output=True, text=True, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return None, f"Execution exceeded {TIMEOUT_S} s."
        marker = [line for line in proc.stdout.splitlines() if line.startswith("__RESULT__")]
        if proc.returncode != 0 or not marker:
            return None, (proc.stderr or proc.stdout)[-1500:] or "No result produced."
        return json.loads(marker[-1][len("__RESULT__"):]), None


def run_codegen(question, frame, max_debug=1, may_clarify=False):
    trace, usage = [], {}
    started = time.perf_counter()
    def event(state, **fields):
        trace.append({"state": state, "elapsed_ms": round((time.perf_counter() - started) * 1000, 2), **fields})
    card = profile(frame)
    event("profile", rows=card["rows"], columns=[c["name"] for c in card["columns"]])
    messages = [{"role": "system", "content": SYSTEM + (CLARIFY if may_clarify else "")},
                {"role": "user", "content": json.dumps({"question": question, "data_profile": card})}]
    try:
        for attempt in range(max_debug + 1):
            reply, call_usage = groq_json(messages)
            for k, v in (call_usage or {}).items():
                if isinstance(v, (int, float)):
                    usage[k] = usage.get(k, 0) + v
            asked = reply.get("clarification") if may_clarify and isinstance(reply, dict) else None
            if asked:
                event("plan", plan={"clarification": asked}, provider="codegen", attempt=attempt)
                event("clarify", question=asked)
                return {"status": "clarify", "answer": asked, "trace": trace, "usage": usage}
            code = str(reply.get("code") or "") if isinstance(reply, dict) else ""
            event("plan", code=code, provider="codegen", attempt=attempt)
            value, error = execute_code(code, frame)
            event("execute", output={"value": value}, error=error)
            if error is None:
                event("answer", value=value)
                return {"status": "answered", "answer": value, "trace": trace, "usage": usage}
            messages = messages + [{"role": "assistant", "content": json.dumps(reply)},
                                   {"role": "user", "content": "The code failed with this error:\n" + error +
                                    "\nReturn corrected code in the same JSON format."}]
        raise AnalysisError("Code failed after self-debugging: " + error)
    except AnalysisError as exc:
        event("error", reason=str(exc))
        return {"status": "error", "answer": str(exc), "trace": trace, "usage": usage}
