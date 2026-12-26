# DataProof

AI4015 Agentic AI semester project DP-01, by Eraj Zaman (22I-1296). Supervisor: Muhammad Owais.

DataProof is a research prototype for auditable tabular question answering. It profiles an uploaded CSV/XLSX file, asks a Groq model for a structured analysis plan, executes only allowlisted operations, independently recomputes the result, and returns an answer, clarification, or abstention with a saved trajectory.

## Results at a glance

Held-out set: 60 questions on 10 tables, three repeats, `openai/gpt-oss-20b` at temperature 0. 40 questions are answerable and 20 are not.

| | DataProof (E3) | Code-writing agent that may ask (E2) |
|---|---:|---:|
| Overall accuracy | 83.3% | 95.0% |
| Wrong answers (answerable runs) | 0% | 0% |
| Refused answerable runs | 23.3% | 0.8% |
| Answered unanswerable runs | 0% | 13.3% |

DataProof gave no wrong or unsafe answers, but it refused more questions it could have answered, mostly because its rule-based critic rejected correct plans. With 60 questions, neither the accuracy difference (p = 0.092) nor the unsafe-answer difference (p = 0.25) is statistically significant. Details are in [Held-out results](#held-out-results-60-tasks--3-10-tables).

Paper: [paper/dataproof_22I1296_Erajzaman.pdf](paper/dataproof_22I1296_Erajzaman.pdf)

## Architecture

```text
CSV/XLSX + question -> profiler -> Groq JSON planner -> plan validator
                                    ^         |                |
                                    |         | clarification  v
                       one repair   |         |           pandas executor
                       (reason fed  |         |                v
                        back)       +---------+-- fail -- independent verifier
                                              |          (SQLite recompute + question/contract critic)
                                              |                v pass
                                              +-------> answer / clarify / abstain
                                                               v
                                                       JSON trace in logs/
```

The planner receives column names, types, missing counts, and three example values per column. The uploaded full dataset stays local. Groq mode requires a configured API key. The local heuristic is a limited offline baseline and is not a substitute for Groq or DSBench.

## Install and run

Use Python 3.12. From the repository root:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:GROQ_API_KEY = "your-key-stored-locally"
python -m dataproof.web
```

Open `http://127.0.0.1:8000`. Do not commit `.env`, API keys, uploads, or private traces. Configure `GROQ_MODEL` to an available Groq model; default is `openai/gpt-oss-20b`, available on the account during the 2026-11-07 development check. Temperature is zero. API availability and model names should be checked before final runs. Local CSV/XLSX is limited to 20 MB upload, 100,000 rows, and 100 columns. The server binds to localhost by default and is meant for local development, not public deployment.

## Architecture and gap components

| Phase 1 gap | Component | Ablation switch | Intended metric |
|---|---|---|---|
| G1: task semantics may be missed despite execution success | JSON analysis contract and plan validation | `Config(contract=False)` changes the planner instruction; safety validation remains | semantic task accuracy and contract compliance |
| G2: claims lack execution evidence | SQLite recomputation (different engine from the pandas executor) plus a question/contract critic (`dataproof/verifier.py`) | `Config(verifier=False)`; `Config(independent=False)` = v1 same-engine check | detection rate on semantic mutations; false-rejection rate |
| G3: ambiguous tasks need clarification or abstention | clarification/abstention controller with one bounded repair turn | `Config(abstention=False)`; `Config(repair=False)` | appropriate ambiguity outcome; accuracy with/without repair |

The critic is rule-based and lexical. It matches the template wording of the first question set well, which is why its detection rates there are high. On the held-out questions, which use freer wording, it is clearly weaker: see "Verifier upgrade" below.

## Reproduction

Deterministic tests (29: executor, SQLite recomputation vs pandas, critic, repair loop with a mocked model, code-writing agent, rate-limit handling, resume, scoring):

```powershell
python -m unittest discover -s tests -v
```

Build the fixed DSBench-derived data from an extracted copy of the processed DSBench workbooks:

```powershell
python data/build_dsbench_derived.py --dsbench-root C:\path\to\dsbench_extracted\data --output data\dsbench_derived --tables 7
```

The builder produces 63 tasks from seven workbook tables: 9 development, 18 validation and 36 reserved final tasks. `table_03.csv` and `table_04.csv` are identical (found on 2026-12-14), so only 54 of the 63 tasks, and 27 of the 36 reserved ones, are distinct. CSV derivatives are ignored by git because DSBench states that its code license does not cover external datasets. The manifest and provenance files are committed. The completed main evaluation predates the later split refinement and contains 54 tasks, three repeats and 162 calls; this is stated explicitly in the evidence pack.

Offline smoke pilot (synthetic data; nine fixed test tasks; three identical deterministic repeats):

```powershell
python experiments/run_eval.py --manifest data/pilot_manifest.json --mode E3_offline_pilot --split test --repeats 3 --output results/offline_pilot.json
```

Groq experiments can use the same manifest and `--mode E3`, `E5_no_contract`, `E5_no_verifier`, or `E5_no_abstention`. The script stores task-level status, correctness, latency, token count, tool calls, and traces. E1 uses `--mode E1`. Run development tasks first, freeze prompts and settings, then run the held-out set. The synthetic pilot is not comparable with the DSBench paper. The DSBench authors provide processed data separately: <https://github.com/LiqiangJing/DSBench/tree/main/data_analysis>. Respect their dataset rights notice.

After the five saved pilot runs, create the compact efficiency table with `python experiments/summarize.py`. It writes `results/pilot_summary.csv` from the task-level JSON files; it does not run the model again.

`experiments/run_phase2.ps1` documents the Phase 2 run sequence.

### Final comparison on held-out tables

`data/dsbench_holdout` holds 60 tasks on 10 distinct tables taken from DSBench workbook sheets that the first set did not use: 40 answerable (simple, filtered, grouped) and 20 that cannot be answered as asked (10 vague, 10 asking for data the table does not contain). Every expected value is computed with pandas and must match an independent SQLite computation. The agent code was frozen before the questions were written; its hashes are in `provenance.json`. The questions were drafted with AI assistance. After the runs, an AI-assisted check recalculated all 40 expected answers from the raw CSV files with separate code and found no mismatches; two of the 20 unanswerable labels (hld011, hld035) are debatable. That check was not blind to the results. The review sheet is `docs/question_review.csv`. Rebuild the CSV files with `pip install pyxlsb` and:

```powershell
python data/build_holdout.py --dsbench-root C:\path\to\dsbench_extracted\data
```

Then run, with `GROQ_API_KEY` set in the same window:

```powershell
powershell -ExecutionPolicy Bypass -File experiments\run_final.ps1
```

The original E2 without a clarification option is optional on this set (add `-IncludeOriginalE2`): it was measured on the first set, and leaving it out saves about a day of free-tier quota. The script waits when Groq's token limit is reached, can be stopped and restarted at any point, and never scores a refused request. E3 and its verifier, repair and abstention ablations share the same saved model replies, so those ablations differ only in the component removed; they are paired, not independent, runs. Scoring rules are in `experiments/scoring.py`. Results go to `results/holdout/`: one JSON per configuration, `summary.csv`, `stats_vs_E3.json` and `text_answers_to_review.csv`. The last file lists text answers that an agent without a clarification option gave to unanswerable questions; a person has to decide which of them were really refusals.

Offline experiments that need no API key:

```powershell
python experiments/run_semantic_verifier_eval.py --split test
python experiments/stats.py results/E1_dsbench_derived.json results/E3_dsbench_derived.json
```

`experiments/analyze_phase2.py` regenerates the summary, category accuracy, failure taxonomy, representative cases and evidence ledger from saved JSON.

## Experiment status

| Required experiment | Status |
|---|---|
| E1 simpler baseline | Held-out (60 × 3): 3.3%. First set (54 tasks × 3): 62.96% |
| E2 base-paper approach | DSBench-style code-writing agent, same model/tasks/metric. First set (36 × 3, cannot ask): 77.8% vs 100% for E3. Held-out (60 × 3, may ask, `E2_codegen_clarify`): 95.0% vs 83.3% for E3. Published 34.12% kept as context only |
| E3 full system | Held-out (60 × 3): 83.3% ± 0.0, no wrong and no unsafe answers, 23.3% of answerable runs refused. First set: 95.68% (54 tasks) |
| E4 gap-wise | G1: contract without verifier vs E2 (may ask); G2: offline mutation test on both sets plus the no-verifier and same-engine ablations; G3: unsafe-answer rate vs E2 (may ask) and the no-abstention ablation. All on the held-out set; see "Held-out results" |
| E5 ablation | Complete on the held-out set (60 × 3): no ambiguity instruction, no verifier, same-engine verifier, no abstention, no repair. See "Held-out results". An earlier 36-task attempt is invalid because of rate limits |
| E6 efficiency and reliability | Held-out E3: median latency 787 ms, 162,216 tokens, 207 model calls, 2 invalid-JSON errors from the model, zero provider errors counted. Earlier first set: 2,375 ms mean, 146,402 tokens |

### First-set results after the December changes (36 tasks × 3)

| Configuration | Accuracy | Answerable tasks | Ambiguous tasks | Tokens |
|---|---:|---:|---:|---:|
| E1 heuristic | 66.7% | 72/84 | 0/24 | 0 |
| E2 code-writing agent, cannot ask | 77.8% | 84/84 | 0/24 | 104,675 |
| E3 full system | 100% | 84/84 | 24/24 | 103,722 |

Read this with three limits. All of E3's advantage over E2 comes from the ambiguous questions (G3): both answer every answerable task, so it shows no accuracy benefit from G1 or G2. E2 had no way to ask a question, which is why the held-out run adds a variant that does. These tasks had also been used in the earlier evaluation and include the duplicate table; on the 27 distinct tasks the accuracies are the same, and E3 vs E2 is +22.2 percentage points, 95% CI [7.4, 37.0], McNemar p = 0.031. Files: `results/final/`.

### Held-out results (60 tasks × 3, 10 tables)

| Configuration | Accuracy (mean ± SD, 3 runs) | Answerable correct | Wrong answers | Refused answerable | Unsafe on unanswerable | Median latency | Tokens |
|---|---:|---:|---:|---:|---:|---:|---:|
| E1 heuristic | 3.3% ± 0.0 | 5.0% | 45.0% | 0% | 5.0% | 1 ms | 0 |
| E2 code-writing agent, may ask | 95.0% ± 0.0 | 99.2% | 0% | 0.8% | 13.3% | 1,514 ms | 122,347 |
| E3 full system | 83.3% ± 0.0 | 75.0% | 0% | 23.3% | 0% | 787 ms | 162,216 |
| E5 no ambiguity instruction (`E5_no_contract`) | 85.0% ± 0.0 | 80.0% | 0% | 20.0% | 5.0% | 807 ms | 158,208 |
| E5 no verifier | 92.8% ± 1.0 | 91.7% | 2.5% | 5.0% | 5.0% | 755 ms | 135,457 |
| E5 same-engine verifier | 92.8% ± 1.0 | 91.7% | 2.5% | 5.0% | 5.0% | 755 ms | 135,457 |
| E5 no abstention | 50.0% ± 0.0 | 75.0% | 0% | 0% | 0% | 785 ms | 162,216 |
| E5 no repair | 83.3% ± 0.0 | 75.0% | 0% | 25.0% | 0% | 755 ms | 132,139 |

Rates are over runs: 120 answerable and 60 unanswerable per configuration. Paired tests (task-level, `results/holdout/stats_vs_E3.json`): E3 minus E2 (may ask) = -11.7 points, 95% CI [-22.8, -1.1], McNemar p = 0.092; E3 minus no verifier = -9.4 points, CI [-18.3, -1.7], p = 0.070; E3 minus no abstention = +33.3 points, p = 1.9e-6. The E5 verifier, abstention and repair ablations reuse E3's model replies, so they differ only in the component removed. The same-engine verifier passed everything the planner produced, so it matches no verifier. Note: `E5_no_contract` removes only the prompt sentence asking for clarification when the question is ambiguous; the JSON contract is still used, so it does not test G1. The nearest G1 test is E3 without its verifier against E2 (may ask): 92.8% vs 95.0%, -2.2 points, CI [-9.4, 4.4], p = 1.0 (chosen after the runs). E3 vs E2 (may ask) on unsafe answers: 3 of 20 tasks, p = 0.25.

What drives the numbers: E3 failed 10 answerable tasks in every repeat. In seven of them the critic rejected a correct first plan (20 runs), as the offline test had predicted before any model run (for example "How many different venues" read as count rather than distinct count, and "over the whole year" read as a greater-than condition). Repair did not help: of 29 repair turns, 8 resubmitted the same plan and most others switched to a clarification question or dropped a needed filter. In hld038 the plan itself was wrong (missing Activity filter) and the verifier stopped it, though for an unrelated reason. Unneeded planner clarifications account for 4 runs (hld046, and hld001 once), and one task needs a "not missing" filter that the contract cannot express. Two runs ended in invalid JSON from the model. Frequencies: critic false rejection 20 of 30 failed runs, unneeded clarification 4, wrong plan stopped 3, condition not expressible 3 (`results/holdout/failure_analysis.json`). Two successes and two failures with full trajectories (plus one extra success) are in `logs/representative_cases_holdout.json`. Temperature 0 makes the repeats almost identical, so the SDs are near zero; the task-level tests are the better measure of uncertainty. E2 (may ask) answered three unanswerable questions (hld024, hld035, hld060). Latency: a few runs include hours of rate-limit waiting while the laptop slept, so medians are reported. The original E2 without a clarification option was not run on this set.

### Main evaluation and failure analysis

The main evaluation uses 54 contract-compatible questions derived from official DSBench workbook tables, not the official DSBench questions. Across three repeats, DataProof achieved 95.68% mean accuracy (SD 1.07 percentage points), compared with 62.96% for the offline heuristic baseline. The difference is descriptive because the task templates and model settings do not support an inferential population claim.

There were seven failed runs: four over-clarifications on semantically unusual identifier sums and three incorrect row counts caused by counting non-null values in a selected column. The saved representative traces are in `logs/representative_cases.json`; all failures are in `results/failure_analysis.json`. After diagnosis, the planner instruction made row-count and explicit-total semantics concrete, nullable plan fields were normalized, and transient network errors received bounded retries. An 18-task validation rerun then completed at 100%; the subsequent 36-task three-repeat run was interrupted by prolonged network failures and is not reported as a completed result.

The verifier experiment accepted all 28 clean outputs and rejected all 28 deterministic value corruptions. This demonstrates detection of the tested corruption type only; it does not prove detection of every semantic error. Category tables and exact inputs are stored under `results/`.

The fixed synthetic test split contains nine tasks and is deliberately easy. Its measured results on 2026-11-07 are below. Each configuration ran three times; the accuracy standard deviation was 0.00 in each case. `openai/gpt-oss-20b` was used through Groq with temperature 0. The no-contract run was repeated after two rate-limit errors in its first attempt; the saved file contains only the paced rerun. These results are software pilot evidence, not evidence of DSBench performance or generalization.

| Pilot configuration | Correct per run | Mean accuracy | Total tokens / 27 runs | Mean task latency |
|---|---:|---:|---:|---:|
| E1 offline heuristic baseline | 6/9 | 0.667 | 0 | 2 ms |
| E3 full Groq system | 9/9 | 1.000 | 12,756 | 1,405 ms |
| E5 without contract instruction | 8/9 | 0.889 | 12,561 | 757 ms |
| E5 without verifier | 9/9 | 1.000 | 12,624 | 2,497 ms |
| E5 without abstention control | 6/9 | 0.667 | 12,709 | 1,939 ms |

The no-verifier score matching the full score means this pilot does not demonstrate a verifier benefit. All selected numeric questions were simple enough for the executor to solve; there were no natural wrong-output cases for it to catch. The three ambiguous questions drive the abstention difference. The pilot's easy task selection and repeated deterministic outputs are major validity limits.

### Verifier upgrade (G2), offline, test split

| Error type (cases) | v1 same-engine verifier | SQLite recompute only | SQLite + critic |
|---|---:|---:|---:|
| Clean outputs accepted (28) | 100% | 100% | 100% |
| Value corruption (28) | 100% | 100% | 100% |
| Wrong column (23) | 0% | 0% | 100% |
| Wrong operation (24) | 0% | 0% | 100%* |
| Dropped filter (4) | 0% | 0% | 100% |
| Row count from one column (2) | 0% | 0% | 100% |

Held-out questions (40 answerable tasks, same experiment, critic not changed afterwards):

| Error type (cases) | v1 same-engine verifier | SQLite recompute only | SQLite + critic |
|---|---:|---:|---:|
| Clean outputs accepted (40) | 100% | 100% | 80% |
| Value corruption (40) | 100% | 100% | 100% |
| Wrong column (19) | 0% | 0% | 52.6% |
| Wrong operation (23) | 0% | 0% | 69.6% |
| Dropped filter (17) | 0% | 0% | 23.5% |
| Row count from one column (5) | 0% | 0% | 0% |

The critic therefore generalizes only partly: with freer wording it misses many planner errors and wrongly rejects 8 of 40 correct plans. Source: `results/holdout/E4_semantic_verifier.json`.

\*75% before a fix made after inspecting test misses; see `docs/devlog.md`. Replaying the critic on the saved E3 plans caught all 3 wrong row-count answers and falsely rejected 5 of 84 correct test-split answers (the repair turn is meant to recover these). Source: `results/E4_semantic_verifier.json`.

E1 vs E3 (54 tasks): +32.7 percentage points, bootstrap 95% CI [19.1, 46.3], exact McNemar p = 4.0e-5 (`results/stats_E1_vs_E3.json`). Without the duplicate table (45 distinct tasks): 62.2% vs 94.8%, +32.6 points, CI [17.8, 48.1], p = 2.7e-4. Report the second version.

## Gap-resolution table

Filled from `results/holdout/summary.csv` and `stats_vs_E3.json` (held-out set, 60 tasks × 3).

| Gap | Method / component | Metric | Base paper result | Our result | Addressed? |
|---|---|---|---|---|---|
| G1 | Contract planner | accuracy, contract vs code | E2 code-writing agent (may ask): 95.0% | Contract without verifier 92.8% (-2.2 points, CI [-9.4, 4.4], p = 1.0); full E3 83.3% | No: no accuracy benefit shown |
| G2 | Independent verifier | wrong answers given; correct answers rejected | E2 (may ask): 0% wrong on answerable tasks | E3 0% wrong vs 2.5% without verifier, but 23.3% of answerable runs refused vs 5.0%; offline 47% of mutations detected | Partially: no wrong answers, at a large cost in refusals |
| G3 | Clarify/abstain + bounded repair | unsafe answers to unanswerable questions | E2 (may ask): 13.3%; first set without the option: 100% (0/24 right) | E3 0%; without abstention control, accuracy drops from 83.3% to 50.0% (p = 1.9e-6); repair changed no outcome (it mostly turned rejections into clarification questions) | Partially: no unsafe answers, but the difference from E2 (may ask) is not significant (p = 0.25) |

The DSBench paper reports aggregate data-analysis task success, but its aggregate number must not be placed into the gap table as if it were measured on our selected subset and metrics.

## Changes since Phase 1

The proposal anticipated a Python executor and separate verifier. This implementation uses a constrained JSON operation plan rather than executing model-generated Python, to make local execution safer and contract checks inspectable. The current tool supports common aggregations and simple filters. After Phase 2 (2026-12-13): added the independent SQLite + critic verifier, the bounded repair turn that the Phase 1 proposal described but Phase 2 lacked, the DSBench-style code-writing agent for E2 (the Phase 1 "B0" baseline), tolerant answer scoring, paired significance tests, and a final run script on the test split. Phase 1 supervisor feedback was not supplied, so no claim is made that it was addressed. On 2026-12-14/15: the reserved split turned out not to be untouched and to contain a duplicate table, so a new held-out set of 60 tasks on 10 unused DSBench tables was built after freezing the agent code (`data/build_holdout.py`); the runner was rebuilt to wait out rate limits, resume, and never score provider refusals; and an E2 variant that may ask for clarification was added for a fair G3 comparison. The model (`openai/gpt-oss-20b` on Groq, temperature 0) did not change. The base paper and three gaps have not been changed.

## Project status

The repository contains the agent pipeline and local web interface, three switchable gap components, 29 deterministic tests, the DSBench-derived data builders, the E1-E6 result files with three repeats, failure categories, representative trajectories, the development log (`docs/devlog.md`) and the reproduction scripts.

Known limits: the held-out set is small, only one model was tested, and the tool handles single-table questions with simple filters (no joins or derived columns). The questions are based on DSBench tables but are not the official DSBench questions. An early 36-task rerun on the first set was stopped by network failures and is not reported as a completed result.

Phase 1 literature review and proposal drafts are held outside this repository.
