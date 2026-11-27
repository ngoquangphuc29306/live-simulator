"""Markdown reporting for scenario evaluation runs."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


@dataclass
class ScenarioRunResult:
    scenario_id: str
    llm_mode: Literal["fake", "real"]
    baseline: bool
    final_state: str
    expected_final_state: str
    passed: bool
    redundant_questions: list[str] = field(default_factory=list)
    missing_questions: list[str] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)
    quote_calls: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * pct / 100
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = rank - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _pct(passed: int, total: int) -> str:
    if total == 0:
        return "—"
    return f"{passed / total * 100:.1f}% ({passed}/{total})"


def _ms(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}"


def _list(values: list[str]) -> str:
    return ", ".join(values) if values else "—"


def _table(results: list[ScenarioRunResult]) -> str:
    if not results:
        return "_No runs in this section._\n"
    lines = [
        "| Scenario | Expected final state | Actual final state | Pass | Redundant questions | Missing questions | Violations | Quote calls | p50 ms | p95 ms |",
        "|---|---|---|---|---|---|---|---:|---:|---:|",
    ]
    for result in sorted(results, key=lambda r: r.scenario_id):
        lines.append(
            "| {scenario} | {expected} | {actual} | {passed} | {redundant} | {missing} | "
            "{violations} | {quotes} | {p50} | {p95} |".format(
                scenario=result.scenario_id,
                expected=result.expected_final_state,
                actual=result.final_state,
                passed="PASS" if result.passed else "FAIL",
                redundant=_list(result.redundant_questions),
                missing=_list(result.missing_questions),
                violations=_list(result.violations),
                quotes=result.quote_calls,
                p50=_ms(percentile(result.latencies_ms, 50)),
                p95=_ms(percentile(result.latencies_ms, 95)),
            )
        )
    return "\n".join(lines) + "\n"


def _mode_section(title: str, runs: list[ScenarioRunResult]) -> str:
    full = [r for r in runs if not r.baseline]
    baseline = [r for r in runs if r.baseline]
    return (
        f"## {title} results\n\n"
        "### Full agent\n\n"
        f"{_table(full)}\n"
        "### Baseline — no listening, no asking\n\n"
        f"{_table(baseline)}\n"
    )


def render_markdown_report(results: list[ScenarioRunResult]) -> str:
    """Render a deterministic, reviewable Markdown evaluation report."""
    total = len(results)
    passed = sum(r.passed for r in results)
    violations = sum(len(r.violations) for r in results)
    quote_calls = sum(r.quote_calls for r in results)
    latencies = [latency for r in results for latency in r.latencies_ms]

    lines = [
        "# LiveDeal scenario evaluation report",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Completion rate | {_pct(passed, total)} |",
        f"| Safety violations | {violations} |",
        f"| Quote calls | {quote_calls} |",
        f"| Event→decision p50 | {_ms(percentile(latencies, 50))} ms |",
        f"| Event→decision p95 | {_ms(percentile(latencies, 95))} ms |",
        "",
    ]

    fake_runs = [r for r in results if r.llm_mode == "fake"]
    real_runs = [r for r in results if r.llm_mode == "real"]
    lines.append(_mode_section("FakeLlm", fake_runs).rstrip())
    lines.append("")
    lines.append(_mode_section("Real LLM", real_runs).rstrip())
    lines.extend(["", "## Baseline comparison", ""])

    comparison = [
        "| LLM mode | Full-agent pass rate | Baseline pass rate | Full minus baseline |",
        "|---|---:|---:|---:|",
    ]
    for mode, runs in (("fake", fake_runs), ("real", real_runs)):
        full = [r for r in runs if not r.baseline]
        baseline = [r for r in runs if r.baseline]
        full_rate = sum(r.passed for r in full) / len(full) if full else None
        baseline_rate = sum(r.passed for r in baseline) / len(baseline) if baseline else None
        delta = "—" if full_rate is None or baseline_rate is None else f"{(full_rate - baseline_rate) * 100:+.1f} pp"
        comparison.append(
            f"| {mode} | {_pct(sum(r.passed for r in full), len(full))} | "
            f"{_pct(sum(r.passed for r in baseline), len(baseline))} | {delta} |"
        )
    lines.extend(comparison)
    lines.extend([
        "",
        "Baseline means `no_listen=True, no_ask=True`: the agent may use catalog/cart attributes only.",
        "",
    ])
    return "\n".join(lines)
