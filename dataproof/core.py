"""Constrained agent pipeline. LLMs propose JSON; Python owns all data operations."""
import csv
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import pandas as pd


OPS = {"count", "sum", "mean", "min", "max", "median", "nunique"}
FILTER_OPS = {"eq", "ne", "gt", "ge", "lt", "le"}


class AnalysisError(ValueError):
    pass


class ProviderError(RuntimeError):
    """Groq could not be reached or refused the request. This says nothing about the agent, so it
    is never turned into an answer, an abstention or a wrong result: callers must stop or retry."""


# How long one model call may wait for rate limits or the network before ProviderError.
# The web app keeps this short; experiments/run_eval.py raises it so that long runs wait out quotas.
MAX_WAIT_S = 60
CACHE = None  # experiments set this to a reply store with get(key) / put(key, value)
LIVE_CALLS = 0


def load_table(path):
    path = Path(path)
    if path.suffix.lower() == ".csv":
        frame = pd.read_csv(path)
    elif path.suffix.lower() in {".xlsx", ".xlsm"}:
        frame = pd.read_excel(path)
    else:
        raise AnalysisError("Upload a CSV or XLSX file.")
    if frame.empty or len(frame.columns) > 100 or len(frame) > 100_000:
        raise AnalysisError("Dataset must have 1-100,000 rows and at most 100 columns.")
    if len(set(map(str, frame.columns))) != len(frame.columns):
        raise AnalysisError("Duplicate column names are unsupported.")
    frame.columns = [str(c) for c in frame.columns]
    return frame


def profile(frame):
    return {"rows": len(frame), "columns": [{"name": c, "dtype": str(frame[c].dtype),
            "missing": int(frame[c].isna().sum()), "examples": [str(v)[:60] for v in frame[c].dropna().unique()[:3]]}
            for c in frame.columns]}


def validate_plan(plan, frame):
    if not isinstance(plan, dict):
        raise AnalysisError("Plan must be a JSON object.")
    allowed = {"operation", "column", "filters", "group_by", "assumptions", "clarification"}
    if set(plan) - allowed:
        raise AnalysisError("Unknown plan fields.")
    if plan.get("clarification"):
        return plan
    if plan.get("group_by") is None:
        plan["group_by"] = []
    if plan.get("filters") is None:
        plan["filters"] = []
    if isinstance(plan.get("assumptions"), str):
        plan["assumptions"] = [plan["assumptions"]]
    op = plan.get("operation")
    col = plan.get("column")
    if op not in OPS or (op != "count" and col not in frame.columns):
        raise AnalysisError("Unknown operation or metric column.")
    if op == "count" and col is not None and col not in frame.columns:
        raise AnalysisError("Unknown count column.")
    groups = plan.get("group_by", [])
    if not isinstance(groups, list) or len(groups) > 2 or any(c not in frame.columns for c in groups):
        raise AnalysisError("Invalid grouping.")
    filters = plan.get("filters", [])
    if not isinstance(filters, list) or len(filters) > 4:
        raise AnalysisError("Invalid filters.")
    for f in filters:
        if not isinstance(f, dict) or set(f) != {"column", "op", "value"} or f["column"] not in frame.columns or f["op"] not in FILTER_OPS:
            raise AnalysisError("Invalid filter.")
    return plan


def execute_plan(plan, frame):
    validate_plan(plan, frame)
    if plan.get("clarification"):
        raise AnalysisError("A clarification is required.")
    selected = frame.copy()
    for f in plan.get("filters", []):
        series = selected[f["column"]]
        value = f["value"]
        if pd.api.types.is_numeric_dtype(series):
            try:
                value = float(value)
            except (ValueError, TypeError):
                raise AnalysisError("Numeric filter has a nonnumeric value.")
        else:
            series = series.astype(str)
            value = str(value)
        predicates = {"eq": lambda: series == value, "ne": lambda: series != value,
                      "gt": lambda: series > value, "ge": lambda: series >= value,
                      "lt": lambda: series < value, "le": lambda: series <= value}
        selected = selected[predicates[f["op"]]()]
    groups = plan.get("group_by", [])
    op, col = plan["operation"], plan.get("column")
    if groups:
        grouped = selected.groupby(groups, dropna=False)
        result = grouped.size() if op == "count" and col is None else getattr(grouped[col], op)()
        output = result.reset_index(name="value").to_dict(orient="records")
    else:
        output = len(selected) if op == "count" and col is None else getattr(selected[col], op)()
        if hasattr(output, "item"):
            output = output.item()
    return {"value": output, "rows_used": len(selected), "input_rows": len(frame)}


def verify(plan, frame, output):
    """Independent recomputation and basic provenance checks."""
    try:
        validate_plan(plan, frame)
        expected = execute_plan(plan, frame)
        from .verifier import values_match  # NaN-safe; plain == rejected every correct NaN answer
        passed = values_match(expected["value"], output.get("value")) and expected["rows_used"] == output.get("rows_used")
        return {"passed": bool(passed), "checks": {"plan_valid": True, "recomputed_value": bool(passed),
                "rows_used": expected["rows_used"], "source_columns": sorted(set(([plan.get("column")] if plan.get("column") else []) +
                plan.get("group_by", []) + [f["column"] for f in plan.get("filters", [])]))}}
    except (AnalysisError, KeyError, TypeError, ValueError) as exc:
        return {"passed": False, "checks": {"plan_valid": False}, "reason": str(exc)}


def groq_json(messages, model=None):
    """Return (parsed JSON reply, usage). Model mistakes raise AnalysisError, outages ProviderError."""
    global LIVE_CALLS
    model = model or os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
    cache_key = [model, messages]
    entry = CACHE.get(cache_key) if CACHE is not None else None
    if entry is None:
        started = time.perf_counter()
        entry, waited = _groq_call(model, messages)
        entry["call_ms"] = round((time.perf_counter() - started - waited) * 1000, 2)
        LIVE_CALLS += 1
        if CACHE is not None:
            CACHE.put(cache_key, entry)
        replayed = 0
    else:
        replayed = entry["call_ms"]
    if "error" in entry:
        raise AnalysisError(entry["error"])
    usage = dict(entry["usage"], replayed_ms=replayed, wait_ms=entry.get("wait_ms", 0) if not replayed else 0)
    try:
        return json.loads(entry["content"]), usage
    except (TypeError, json.JSONDecodeError) as exc:
        raise AnalysisError("Groq response could not be parsed: " + str(exc)) from exc


def _groq_call(model, messages):
    """One live request. Returns (entry, seconds spent waiting); waits are excluded from latency."""
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        raise ProviderError("Set GROQ_API_KEY in the local environment.")
    body = json.dumps({"model": model, "messages": messages, "temperature": 0,
                       "response_format": {"type": "json_object"}}).encode()
    waited, attempt = 0.0, 0
    while True:
        req = urllib.request.Request("https://api.groq.com/openai/v1/chat/completions", body,
            {"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "DataProof/0.1"})
        tried = time.perf_counter()
        pause = min(2 ** (attempt + 1), 60)
        try:
            with urllib.request.urlopen(req, timeout=45) as res:
                data = json.load(res)
            return {"content": data["choices"][0]["message"]["content"], "usage": {
                        k: v for k, v in data.get("usage", {}).items() if isinstance(v, (int, float))},
                    "wait_ms": round(waited * 1000, 2)}, waited
        except urllib.error.HTTPError as exc:
            detail = exc.read(2000).decode("utf-8", "replace")
            if exc.code == 400 and "json_validate_failed" in detail:
                # The model itself failed to write JSON: a genuine agent failure, so it is scored.
                return {"error": "Groq HTTP error 400: model did not produce valid JSON", "usage": {}}, waited
            if exc.code not in {429, 500, 502, 503, 504}:
                raise ProviderError(f"Groq HTTP error {exc.code}. " + (
                    "Check that GROQ_API_KEY is valid." if exc.code in {401, 403} else detail[:300])) from exc
            try:
                pause = max(pause, float(exc.headers.get("retry-after") or 0) + 1)
            except ValueError:
                pass
            limit = re.search(r"on ([\w ]+\(\w+\): Limit \d+, Used \d+)", detail)
            reason = "rate limit, " + limit.group(1) if limit else f"HTTP {exc.code}"
        except (OSError, KeyError, json.JSONDecodeError) as exc:  # network down, timeout, truncated reply
            reason = "connection problem (" + type(exc).__name__ + ")"
        waited += time.perf_counter() - tried
        if waited + pause > MAX_WAIT_S:
            raise ProviderError(f"Groq unavailable: {reason}. Gave up after {waited:.0f} s.")
        if pause > 60:
            print(f"  Groq {reason}; waiting {pause / 60:.0f} min, then continuing", flush=True)
        time.sleep(pause)
        waited += pause
        attempt += 1


SYSTEM = """You are a careful data analyst. Return only a JSON object with keys operation, column, filters, group_by, assumptions, clarification. Operations: count,sum,mean,min,max,median,nunique. Filters are objects with column,op,value; op is eq,ne,gt,ge,lt,le. Use exact column names. In these benchmark questions, 'total COLUMN' explicitly means sum COLUMN. 'How many rows' explicitly means count with column null, so missing values in a column do not change the row count. If the user's metric, time range, grouping, or filter is materially ambiguous, set clarification to a concise question and do not guess. Never invent columns. No Python code."""


def heuristic_plan(question, frame):
    """Offline development baseline, deliberately limited and never labelled Groq."""
    q = question.lower()
    matches = [c for c in frame.columns if re.search(r"\b" + re.escape(c.lower()) + r"\b", q)]
    op = next((name for name, terms in {"mean": ["average", "mean"], "sum": ["total", "sum"],
          "min": ["minimum", "lowest"], "max": ["maximum", "highest"], "median": ["median"],
          "count": ["count", "how many"], "nunique": ["unique", "distinct"]}.items()
          if any(t in q for t in terms)), None)
    if not op or (op != "count" and len(matches) != 1):
        return {"clarification": "Which exact metric and column should I use?"}
    return {"operation": op, "column": matches[0] if matches else None,
            "filters": [], "group_by": [], "assumptions": []}


@dataclass
class Config:
    contract: bool = True      # G1: contract instruction in the planner prompt
    verifier: bool = True      # G2: verify before answering
    independent: bool = True   # G2: SQL recomputation + question/contract critic (False = v1 same-engine recompute)
    abstention: bool = True    # G3: clarification / abstention controller
    repair: bool = True        # G3: one bounded repair turn fed with the verifier's reason
    provider: str = "groq"     # groq | heuristic | codegen (DSBench-style code-writing agent, E2)
    max_repairs: int = 1
    codegen_may_clarify: bool = False  # E2 only: allow the code-writing agent to ask a question


REPAIR = ("Your previous plan was rejected for this reason: {reason}\n"
          "Return a corrected JSON object with the same keys. If the question is genuinely ambiguous, "
          "set clarification instead of guessing.")


def _add_usage(total, extra):
    for key, value in (extra or {}).items():
        if isinstance(value, (int, float)):
            total[key] = total.get(key, 0) + value
    return total


def run(question, frame, config=None):
    config = config or Config()
    if config.provider == "codegen":
        from .codegen_agent import run_codegen
        return run_codegen(question, frame, may_clarify=config.codegen_may_clarify)
    trace = []
    started = time.perf_counter()
    usage = {}
    def event(state, **fields):
        trace.append({"state": state, "elapsed_ms": round((time.perf_counter()-started)*1000, 2), **fields})
    card = profile(frame)
    event("profile", rows=card["rows"], columns=[c["name"] for c in card["columns"]])
    try:
        if config.provider == "heuristic":
            plan = heuristic_plan(question, frame)
            messages = None
        elif config.provider == "groq":
            messages = [{"role": "system", "content": SYSTEM if config.contract else SYSTEM.replace("If the user's metric, time range, grouping, or filter is materially ambiguous, set clarification to a concise question and do not guess.", "")},
                {"role": "user", "content": json.dumps({"question": question, "data_profile": card})}]
            plan, call_usage = groq_json(messages)
            _add_usage(usage, call_usage)
        else:
            raise AnalysisError("Unknown provider.")
        event("plan", plan=plan, provider=config.provider)
        repairs = 0
        while True:
            if not isinstance(plan, dict):
                raise AnalysisError("Plan must be a JSON object.")
            if plan.get("clarification"):
                if config.abstention:
                    event("clarify", question=plan["clarification"])
                    return {"status": "clarify", "answer": plan["clarification"], "trace": trace, "usage": usage,
                            "repairs": repairs}
                raise AnalysisError("Planner did not produce a complete plan.")
            try:
                validate_plan(plan, frame)
                event("contract", valid=True, enabled=config.contract)
                output = execute_plan(plan, frame)
                event("execute", output=output)
                if not config.verifier:
                    verdict = {"passed": True, "checks": {"disabled": True}}
                elif config.independent:
                    from .verifier import verify_independent
                    verdict = verify_independent(question, plan, frame, output)
                else:
                    verdict = verify(plan, frame, output)
                event("verify", verdict=verdict)
                if not verdict["passed"]:
                    raise AnalysisError("Independent verification failed: " + verdict.get("reason", ""))
                break
            except AnalysisError as exc:
                can_repair = (config.repair and messages is not None and repairs < config.max_repairs
                              and not str(exc).startswith("Groq "))
                if not can_repair:
                    raise
                repairs += 1
                event("repair", attempt=repairs, reason=str(exc))
                messages = messages + [{"role": "assistant", "content": json.dumps(plan)},
                                       {"role": "user", "content": REPAIR.format(reason=str(exc))}]
                plan, call_usage = groq_json(messages)
                _add_usage(usage, call_usage)
                event("plan", plan=plan, provider=config.provider, repair=repairs)
        event("answer", value=output["value"])
        return {"status": "answered", "answer": output["value"], "evidence": verdict,
                "plan": plan, "rows_used": output["rows_used"], "trace": trace, "usage": usage, "repairs": repairs}
    except (AnalysisError, KeyError, TypeError, ValueError) as exc:
        provider_error = str(exc).startswith("Groq ")  # malformed model reply; outages raise ProviderError
        state = "error" if provider_error or not config.abstention else "abstain"
        event(state, reason=str(exc))
        return {"status": "error" if state == "error" else "abstained", "answer": str(exc), "trace": trace, "usage": usage}
