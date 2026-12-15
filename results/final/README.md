# First 36-task run (13-14 December 2026): supporting evidence only

Valid (no provider errors): `E1.json`, `E2_codegen.json`, `E3.json`.

`invalid_rate_limited/` must not be reported. Groq refused many requests and the old runner scored
each refusal as a wrong answer: E3_v1 71 of 108, E5_no_contract 81, E5_no_verifier 44,
E5_same_engine_verifier 8. Every request that did get through was answered correctly.

Limits of the valid files: these 36 tasks were also part of the earlier 54-task evaluation, and
`table_03.csv` and `table_04.csv` are identical, so there are only 27 distinct tasks. The held-out
comparison is in `results/holdout/`.
