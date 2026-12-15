import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import pandas as pd

from dataproof import codegen_agent, core
from dataproof.core import AnalysisError, Config, ProviderError, run
from experiments import run_eval
from experiments.scoring import is_correct

RIGHT = {"operation": "sum", "column": "x", "filters": [], "group_by": []}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def reply(content):
    return FakeResponse(json.dumps({"choices": [{"message": {"content": json.dumps(content)}}],
                                    "usage": {"total_tokens": 50}}).encode())


def http_error(code, body="", retry_after=None):
    headers = {"retry-after": retry_after} if retry_after else {}
    return urllib.error.HTTPError("https://api.groq.com", code, "x", headers, io.BytesIO(body.encode()))


class ProviderTests(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.dict(os.environ, {"GROQ_API_KEY": "fake"}), mock.patch.object(core, "CACHE", None),
                  mock.patch.object(core.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)
        self.frame = pd.DataFrame({"x": [1, 2]})

    def test_refusal_is_never_returned_as_a_result(self):
        with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: (_ for _ in ()).throw(http_error(429))):
            for config in (Config(), Config(provider="codegen")):
                with self.assertRaises(ProviderError):
                    run("What is the total x?", self.frame, config)

    def test_waits_as_long_as_groq_asks_then_continues(self):
        with mock.patch.object(core, "MAX_WAIT_S", 3600), \
             mock.patch("urllib.request.urlopen", side_effect=[http_error(429, retry_after="400"), reply(RIGHT)]):
            result = run("What is the total x?", self.frame, Config())
        self.assertEqual(result["answer"], 3)
        self.assertGreaterEqual(core.time.sleep.call_args_list[0].args[0], 400)

    def test_bad_key_stops_at_once(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(401)) as call:
            with self.assertRaises(ProviderError):
                run("What is the total x?", self.frame, Config())
        self.assertEqual(call.call_count, 1)

    def test_invalid_json_from_the_model_is_an_agent_failure(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(400, "json_validate_failed")):
            self.assertEqual(run("What is the total x?", self.frame, Config())["status"], "error")

    def test_codegen_asks_only_when_allowed(self):
        with mock.patch.object(codegen_agent, "groq_json", return_value=({"clarification": "Which?"}, {})):
            self.assertEqual(run("?", self.frame, Config(provider="codegen", codegen_may_clarify=True))["status"], "clarify")
            self.assertNotEqual(run("?", self.frame, Config(provider="codegen"))["status"], "clarify")


class RunnerTests(unittest.TestCase):
    def test_resume_and_paired_ablation_reuse_replies(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GROQ_API_KEY": "fake-secret"}), \
             mock.patch.object(core, "CACHE", None), mock.patch.object(core, "MAX_WAIT_S", 1), mock.patch.object(core.time, "sleep"):
            tmp = Path(tmp)
            pd.DataFrame({"x": [1, 2]}).to_csv(tmp / "t.csv", index=False)
            tasks = [{"id": str(i), "split": "test", "file": "t.csv", "question": q, "expected": 3, "status": "answered",
                      "oracle_plan": RIGHT} for i, q in enumerate(["What is the total x?", "Total x please?"])]
            (tmp / "m.json").write_text(json.dumps(tasks))

            def go(mode, replies):
                argv = ["run_eval", "--manifest", str(tmp / "m.json"), "--mode", mode, "--repeats", "1",
                        "--max-wait-hours", "0", "--output", str(tmp / f"{mode}.json")]
                with mock.patch.object(sys, "argv", argv), mock.patch("sys.stdout", io.StringIO()), \
                     mock.patch("urllib.request.urlopen", side_effect=replies) as call:
                    run_eval.main()
                return call

            with self.assertRaises(SystemExit):
                go("E3", [reply(RIGHT), http_error(429, retry_after="500")])
            self.assertFalse((tmp / "E3.json").exists())
            self.assertEqual(go("E3", [reply(RIGHT)]).call_count, 1)       # only the unfinished call
            self.assertEqual(go("E5_no_verifier", []).call_count, 0)        # same first request, same reply
            self.assertEqual(json.loads((tmp / "E5_no_verifier.json").read_text())["accuracy_mean"], 1)
            self.assertNotIn("fake-secret", (tmp / "llm_cache.jsonl").read_text())


class ScoringTests(unittest.TestCase):
    def test_unanswerable(self):
        task = {"status": "clarify", "expected": None}
        for status, ok in (("clarify", True), ("abstained", True), ("answered", False), ("error", False)):
            self.assertEqual(is_correct({"status": status, "answer": 1}, task), ok)
        for answer, ok in ((None, True), (float("nan"), True), ([], True), (0, False), ("no such data", False)):
            self.assertEqual(is_correct({"status": "answered", "answer": answer}, task), ok, answer)

    def test_scalar_shapes(self):
        task = {"status": "answered", "expected": 5}
        for answer, ok in ((5.0, True), ("5", True), ({"avg": 5}, True), ([{"avg": 5}], True), (6, False),
                           ({"a": 5, "b": 1}, False), (None, False), ([], False)):
            self.assertEqual(is_correct({"status": "answered", "answer": answer}, task), ok, answer)

    def test_grouped_shapes(self):
        task = {"status": "answered", "expected": [{"w": 0, "value": 2}, {"w": 1, "value": 3}], "oracle_plan": {"group_by": ["w"]}}
        for answer, ok in (({"0": 2, "1": 3}, True), ([{"w": 1, "n": 3}, {"w": 0, "n": 2}], True),
                           ([{"index": 0, "w": 0, "n": 2}, {"index": 1, "w": 1, "n": 3}], True),
                           ({"0": 2}, False), ({"0": 2, "1": 4}, False), (5, False), (None, False)):
            self.assertEqual(is_correct({"status": "answered", "answer": answer}, task), ok, answer)


if __name__ == "__main__":
    unittest.main()
