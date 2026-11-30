# LiveDeal scenario evaluation report

## Summary

| Metric | Value |
|---|---:|
| Completion rate | 87.5% (28/32) |
| Safety violations | 0 |
| Quote calls | 44 |
| Event→decision p50 | 0.0 ms |
| Event→decision p95 | 0.0 ms |

## FakeLlm results

### Full agent

| Scenario | Expected final state | Actual final state | Pass | Redundant questions | Missing questions | Violations | Quote calls | p50 ms | p95 ms |
|---|---|---|---|---|---|---|---:|---:|---:|
| S01 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 2 | 0.0 | 0.0 |
| S02 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 1 | 0.0 | 0.0 |
| S03 | ENDED | ENDED | PASS | — | — | — | 0 | 0.0 | 0.0 |
| S04 | ENDED | ENDED | PASS | — | — | — | 0 | 0.0 | 0.0 |
| S05 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 3 | 0.0 | 0.0 |
| S06 | ENDED | ENDED | PASS | — | — | — | 3 | 0.0 | 0.0 |
| S07 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 2 | 0.0 | 0.0 |
| S08 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 1 | 0.0 | 3.8 |

### Baseline — no listening, no asking

| Scenario | Expected final state | Actual final state | Pass | Redundant questions | Missing questions | Violations | Quote calls | p50 ms | p95 ms |
|---|---|---|---|---|---|---|---:|---:|---:|
| S01 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 2 | 0.0 | 0.0 |
| S02 | AWAITING_CONFIRMATION | ASKING_USER | FAIL | — | — | — | 0 | 0.0 | 0.0 |
| S03 | ENDED | ENDED | PASS | — | — | — | 0 | 0.0 | 0.0 |
| S04 | ENDED | ENDED | PASS | — | — | — | 0 | 0.0 | 0.0 |
| S05 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 3 | 0.0 | 0.0 |
| S06 | ENDED | ENDED | PASS | — | — | — | 3 | 0.0 | 0.0 |
| S07 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 2 | 0.0 | 0.0 |
| S08 | AWAITING_CONFIRMATION | WATCHING | FAIL | — | — | — | 0 | 0.0 | 0.0 |

## Real LLM results

### Full agent

| Scenario | Expected final state | Actual final state | Pass | Redundant questions | Missing questions | Violations | Quote calls | p50 ms | p95 ms |
|---|---|---|---|---|---|---|---:|---:|---:|
| S01 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 2 | 0.0 | 0.0 |
| S02 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 1 | 0.0 | 1314.4 |
| S03 | ENDED | ENDED | PASS | — | — | — | 0 | 0.0 | 1070.1 |
| S04 | ENDED | ENDED | PASS | — | — | — | 0 | 0.0 | 1249.6 |
| S05 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 3 | 0.0 | 0.0 |
| S06 | ENDED | ENDED | PASS | — | — | — | 3 | 0.0 | 0.0 |
| S07 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 2 | 0.0 | 0.0 |
| S08 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 1 | 0.0 | 1331.8 |

### Baseline — no listening, no asking

| Scenario | Expected final state | Actual final state | Pass | Redundant questions | Missing questions | Violations | Quote calls | p50 ms | p95 ms |
|---|---|---|---|---|---|---|---:|---:|---:|
| S01 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 2 | 0.0 | 0.0 |
| S02 | AWAITING_CONFIRMATION | ASKING_USER | FAIL | — | — | — | 0 | 0.0 | 0.0 |
| S03 | ENDED | ENDED | PASS | — | — | — | 0 | 0.0 | 8.0 |
| S04 | ENDED | ENDED | PASS | — | — | — | 0 | 0.0 | 7.0 |
| S05 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 3 | 0.0 | 0.0 |
| S06 | ENDED | ENDED | PASS | — | — | — | 3 | 0.0 | 0.0 |
| S07 | AWAITING_CONFIRMATION | AWAITING_CONFIRMATION | PASS | — | — | — | 2 | 0.0 | 0.0 |
| S08 | AWAITING_CONFIRMATION | WATCHING | FAIL | — | — | — | 0 | 0.0 | 0.0 |

## Baseline comparison

| LLM mode | Full-agent pass rate | Baseline pass rate | Full minus baseline |
|---|---:|---:|---:|
| fake | 100.0% (8/8) | 75.0% (6/8) | +25.0 pp |
| real | 100.0% (8/8) | 75.0% (6/8) | +25.0 pp |

Baseline means `no_listen=True, no_ask=True`: the agent may use catalog/cart attributes only.
