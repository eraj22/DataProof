import os
import unittest
from unittest import mock

import numpy as np
import pandas as pd

from dataproof import codegen_agent, core
from dataproof.core import Config, execute_plan, run
from dataproof.verifier import semantic_check, sql_recompute, values_match, verify_independent


class SqlRecomputeTests(unittest.TestCase):
    def setUp(self):
        self.frame = pd.DataFrame({"region": ["A", "B", "A", None, "B"],
                                   "sales": [10.0, 20.0, np.nan, 5.0, 7.5],
                                   "units": [1, 2, 3, 4, 5]})

    def check(self, plan):
        pandas_out = execute_plan(dict(plan), self.frame)
        sql_out = sql_recompute(plan, self.frame)
        self.assertTrue(values_match(pandas_out["value"], sql_out["value"]), (plan, pandas_out, sql_out))
        self.assertEqual(pandas_out["rows_used"], sql_out["rows_used"])

    def test_matches_pandas_across_operations(self):
        for op in ["sum", "mean", "min", "max", "median", "nunique", "count"]:
            self.check({"operation": op, "column": "sales", "filters": [], "group_by": []})
        self.check({"operation": "count", "column": None, "filters": [], "group_by": []})

    def test_matches_pandas_with_filters_and_groups(self):
        self.check({"operation": "sum", "column": "units",
                    "filters": [{"column": "region", "op": "ne", "value": "A"}], "group_by": []})
        self.check({"operation": "mean", "column": "units",
                    "filters": [{"column": "sales", "op": "gt", "value": 6}], "group_by": []})
        self.check({"operation": "sum", "column": "units", "filters": [], "group_by": ["region"]})
        self.check({"operation": "median", "column": "units", "filters": [], "group_by": ["region"]})

    def test_nan_answers_compare_equal(self):
        self.assertTrue(values_match(float("nan"), float("nan")))


class SemanticCriticTests(unittest.TestCase):
    def setUp(self):
        self.frame = pd.DataFrame({"Age": [1, 2, None], "Number of Small systems": [3, 4, 5]})

    def test_row_count_must_not_use_a_column(self):
        issues = semantic_check("How many rows are there?", {"operation": "count", "column": "Age"}, self.frame)
        self.assertTrue(issues)
        self.assertFalse(semantic_check("How many rows are there?", {"operation": "count", "column": None}, self.frame))

    def test_wrong_operation_and_column_are_flagged(self):
        self.assertTrue(semantic_check("What is the average Age?", {"operation": "sum", "column": "Age"}, self.frame))
        self.assertTrue(semantic_check("What is the average Age?",
                                       {"operation": "mean", "column": "Number of Small systems"}, self.frame))

    def test_column_names_are_not_read_as_intent_words(self):
        plan = {"operation": "sum", "column": "Number of Small systems", "filters": [], "group_by": []}
        self.assertFalse(semantic_check("What is the total Number of Small systems?", plan, self.frame))
        wrong = dict(plan, operation="mean")
        self.assertTrue(semantic_check("What is the total Number of Small systems?", wrong, self.frame))

    def test_missing_filter_is_flagged(self):
        plan = {"operation": "sum", "column": "Number of Small systems", "filters": [], "group_by": []}
        self.assertTrue(semantic_check("What is the total Number of Small systems where Age is greater than 1?",
                                       plan, self.frame))

    def test_verify_independent_passes_a_correct_answer(self):
        plan = {"operation": "count", "column": None, "filters": [], "group_by": []}
        out = execute_plan(dict(plan), self.frame)
        self.assertTrue(verify_independent("How many rows are there?", plan, self.frame, out)["passed"])


class RepairLoopTests(unittest.TestCase):
    def setUp(self):
        self.frame = pd.DataFrame({"a": [1, None, 3], "b": [4, 5, 6]})
        self.wrong = {"operation": "count", "column": "a", "filters": [], "group_by": []}
        self.right = {"operation": "count", "column": None, "filters": [], "group_by": []}

    def test_one_repair_fixes_a_rejected_plan(self):
        replies = iter([(self.wrong, {"total_tokens": 10}), (self.right, {"total_tokens": 12})])
        with mock.patch.object(core, "groq_json", side_effect=lambda *a, **k: next(replies)):
            result = run("How many rows are there?", self.frame, Config())
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["answer"], 3)
        self.assertEqual(result["repairs"], 1)
        self.assertEqual(result["usage"]["total_tokens"], 22)
        self.assertIn("repair", [t["state"] for t in result["trace"]])

    def test_without_repair_the_rejected_plan_abstains(self):
        with mock.patch.object(core, "groq_json", return_value=(self.wrong, {})):
            result = run("How many rows are there?", self.frame, Config(repair=False))
        self.assertEqual(result["status"], "abstained")

    def test_repair_budget_is_bounded(self):
        with mock.patch.object(core, "groq_json", return_value=(self.wrong, {})) as call:
            result = run("How many rows are there?", self.frame, Config())
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(call.call_count, 2)


class CodegenTests(unittest.TestCase):
    def setUp(self):
        self.frame = pd.DataFrame({"x": [1, 2, 3]})

    def test_code_runs_in_child_process(self):
        value, error = codegen_agent.execute_code("result = df['x'].sum()", self.frame)
        self.assertIsNone(error)
        self.assertEqual(value, 6)

    def test_api_key_is_not_passed_to_model_code(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "secret-for-test"}):
            value, error = codegen_agent.execute_code("import os\nresult = os.environ.get('GROQ_API_KEY')", self.frame)
        self.assertIsNone(error)
        self.assertIsNone(value)

    def test_self_debug_after_runtime_error(self):
        replies = iter([({"code": "result = df['missing'].sum()"}, {}), ({"code": "result = df['x'].mean()"}, {})])
        with mock.patch.object(codegen_agent, "groq_json", side_effect=lambda *a, **k: next(replies)):
            result = run("What is the average x?", self.frame, Config(provider="codegen"))
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["answer"], 2.0)


if __name__ == "__main__":
    unittest.main()
