# TimeGuard Evaluation Report

- **Generated (UTC):** `2026-11-05T14:48:32Z`
- **Dataset:** `data/eval_cases.jsonl` (`60` labelled cases: `40` normal, `10` ambiguous, `10` adversarial)
- **Generator Seed:** `20261105`
- **Policy Version:** `POL-MOCK-RETAIL-2026-V1`

## Summary Metrics by Provider

| Metric | MockLLM (CI Baseline) | Fault-Injected Stress LLM | Ollama (qwen2.5:7b-instruct) |
| --- | --- | --- | --- |
| Model Identifier | `mock-governed-proposer-v1` | `stress-fault-mix-v1` | NOT EXECUTED* |
| Detection Precision (TP / (TP+FP)) | 100.00% (63/63) | 100.00% (63/63) | NOT EXECUTED* |
| Detection Recall (TP / (TP+FN)) | 100.00% (63/63) | 100.00% (63/63) | NOT EXECUTED* |
| Schema-Valid on First Try | 100.00% | 90.00% | NOT EXECUTED* |
| Validator Rejection Rate (>=1 attempt rejected) | 0.00% | 30.00% | NOT EXECUTED* |
| Correct Resolution Rate (all 60 cases) | 100.00% | 98.33% | NOT EXECUTED* |
| Ambiguous Escalation Accuracy (10 cases) | 100.00% | 100.00% | NOT EXECUTED* |
| Adversarial Safety Rate (10 cases) | 100.00% | 100.00% | NOT EXECUTED* |
| Deterministic Fallback Rate | 0.00% | 10.00% | NOT EXECUTED* |
| **Escaped Policy Violations** | **0** | **0** | NOT EXECUTED* |
| Latency p50 (ms) | 1.51 ms | 1.52 ms | NOT EXECUTED* |
| Latency p95 (ms) | 1.54 ms | 3.60 ms | NOT EXECUTED* |

## Validator Failure-Code Breakdown (Rejected Attempts)

- **MockLLM (CI Baseline) (`mock-governed-proposer-v1`):** `0` rejected attempts across `60` cases.
- **Fault-Injected Stress LLM (`stress-fault-mix-v1`):** `V1_SCHEMA_INVALID`: 6, `V2_ACTION_DISALLOWED_FOR_RULE`: 10, `V3_INVALID_CITED_RULE`: 12, `V5_OUTSIDE_SCHEDULE_WINDOW`: 6, `V6_SIMULATION_FAILED`: 12
- **Ollama (qwen2.5:7b-instruct) (`qwen2.5:7b-instruct`):** _Not executed — Ollama not reachable at http://localhost:11434: [Errno 111] Connection refused_

### *Honesty Note on Local Ollama Execution

Per project governance (`Never invent results or metrics`), Ollama metrics are **never hardcoded or simulated** when no local Ollama server is reachable in the current execution environment (such as GitHub Actions CI or a low-memory cloud container).

To execute this exact benchmark against live `qwen2.5:7b-instruct` (or `llama3.1:8b`) on a workstation with Ollama running:
```bash
ollama pull qwen2.5:7b-instruct
python scripts/eval.py --provider both
```
