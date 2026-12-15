# DataProof architecture

```mermaid
flowchart LR
  U[CSV/XLSX and question] --> P[Profiler]
  P --> C[Contract planner via Groq]
  C -->|missing intent| D{Decision controller}
  C --> V[Schema and contract validator]
  V --> X[Allowlisted pandas executor]
  X --> I[Independent verifier: SQLite recomputation + question/contract critic]
  I -->|pass| D
  I -->|fail, first time| R[Repair turn: reason sent back to planner]
  R --> C
  I -->|fail after repair| D
  D --> A[Answer]
  D --> Q[Clarification]
  D --> S[Abstention/error]
  P --> L[JSON trajectory]
  C --> L
  V --> L
  X --> L
  I --> L
  D --> L
  R --> L
```

Base-paper comparison (E2) runs a separate DSBench-style agent (`dataproof/codegen_agent.py`): the same model writes pandas code from the same schema profile, the code runs in a child process, and a runtime error gets one self-debug turn. It has no contract, verifier or clarification step. The variant `E2_codegen_clarify` gets the same clarification instruction as the DataProof planner.

The model proposes structured JSON and never executes arbitrary code. The executor allows only count, sum, mean, median, minimum, maximum and distinct-count operations, up to four filters, and at most two grouping columns. The verifier recomputes the result with SQLite (a different engine from the pandas executor), compares value and row count, and runs a rule-based critic that flags contradictions between the question and the contract (row count vs. one column's non-null count, a stated operation, a mentioned column, a stated condition). A rejected plan gets one repair turn in which the rejection reason is sent back to the planner; a second rejection becomes an abstention. Each state transition is timestamped.

## Gap mapping

| Gap | Component | Switch |
|---|---|---|
| Semantic compliance | JSON contract plus validator | `Config(contract=False)` changes planner instruction |
| Evidence-backed acceptance | SQLite recomputation + question/contract critic | `Config(verifier=False)`; `Config(independent=False)` restores the v1 same-engine check |
| Unsafe action under ambiguity | clarification/abstention controller with one bounded repair | `Config(abstention=False)`; `Config(repair=False)` |

The switches are exposed through the experiment runner. Safety validation remains enabled when the contract prompt is ablated so an ablation cannot make the local executor run arbitrary operations.
