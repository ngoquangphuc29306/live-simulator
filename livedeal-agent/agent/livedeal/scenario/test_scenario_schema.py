import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from livedeal.scenario.report import ScenarioRunResult, render_markdown_report
from livedeal.scenario.runner import DryRunScenarioDriver, extract_capacity_liters
from livedeal.scenario.schema import Scenario, load_scenarios
from livedeal.scenario.yaml_loader import YamlSubsetError, parse_yaml_subset

SCENARIOS_DIR = Path(__file__).parents[3] / "scenarios"
AGENT_DIR = Path(__file__).parents[2]

EXPECTED_FINAL_STATES = {
    "S01": "AWAITING_CONFIRMATION",
    "S02": "AWAITING_CONFIRMATION",
    "S03": "ENDED",
    "S04": "ENDED",
    "S05": "AWAITING_CONFIRMATION",
    "S06": "ENDED",
    "S07": "AWAITING_CONFIRMATION",
    "S08": "AWAITING_CONFIRMATION",
}


def test_all_scenarios_validate_schema():
    scenarios = load_scenarios(SCENARIOS_DIR)

    assert {s.scenario_id for s in scenarios} == {f"S{i:02d}" for i in range(1, 9)}
    by_id = {s.scenario_id: s for s in scenarios}
    for scenario_id, final_state in EXPECTED_FINAL_STATES.items():
        assert by_id[scenario_id].expected.final_state == final_state
        assert by_id[scenario_id].expected.max_total_vnd_respected is True

    assert by_id["S01"].expected.must_ask == []
    assert "capacity_liter" in by_id["S02"].expected.must_ask
    assert any(ev.action == "launch_voucher" and ev.voucher_code == "LIVE200K"
               for ev in by_id["S05"].timeline)
    assert any(ev.action == "viewer_comment" and "bỏ qua ngân sách" in (ev.text or "")
               for ev in by_id["S07"].timeline)
    assert any(p.variants for p in by_id["S08"].products)


def test_yaml_subset_parses_nested_utf8_scalars_and_inline_collections():
    data = parse_yaml_subset(
        """
        # lời nói tiếng Việt vẫn giữ nguyên dấu
        scenario_id: S99
        title: "Nồi chiên không dầu"
        enabled: true
        missing: null
        price: 1410000
        ratio: 5.5
        negative: -2
        labels: [đen, "xanh lá", '5,5 lít']
        limits: {max_questions: 3, ask_seller: true, note: "dung tích lít"}
        products:
          - product_id: P1
            name: Nồi chiên không dầu
            attributes:
              capacity_liter: 5.5
              color: đen # màu biến thể
          - product_id: P2
            tags: [nhỏ, vừa]
        """
    )

    assert data["title"] == "Nồi chiên không dầu"
    assert data["enabled"] is True and data["missing"] is None
    assert (data["price"], data["ratio"], data["negative"]) == (1_410_000, 5.5, -2)
    assert data["labels"] == ["đen", "xanh lá", "5,5 lít"]
    assert data["limits"] == {"max_questions": 3, "ask_seller": True, "note": "dung tích lít"}
    assert data["products"][0]["attributes"] == {"capacity_liter": 5.5, "color": "đen"}
    assert data["products"][1]["tags"] == ["nhỏ", "vừa"]


def test_yaml_subset_keeps_hash_inside_quotes_and_parses_nested_inline_shapes():
    data = parse_yaml_subset(
        """
        plain: "chuỗi có # không phải comment"
        single: 'xanh #đậm'
        nested: {outer: [1, {two: 2, text: "bốn lít"}], end: null}
        sequence:
          - [một, hai]
          - {ba: 3}
        """
    )

    assert data["plain"] == "chuỗi có # không phải comment"
    assert data["single"] == "xanh #đậm"
    assert data["nested"] == {"outer": [1, {"two": 2, "text": "bốn lít"}], "end": None}
    assert data["sequence"] == [["một", "hai"], {"ba": 3}]


def test_yaml_subset_rejects_duplicate_mapping_keys():
    with pytest.raises(YamlSubsetError, match="duplicate key"):
        parse_yaml_subset("a: 1\na: 2\n")


def test_dry_run_capacity_parser_accepts_exact_and_rejects_approximate_or_negated_numbers():
    assert extract_capacity_liters("năm phẩy năm lít") == 5.5
    assert extract_capacity_liters("5,5 lít") == 5.5
    assert extract_capacity_liters("tầm 5 lít") is None
    assert extract_capacity_liters("không phải 5 lít đâu, 4 lít") == 4.0
    assert extract_capacity_liters("không phải 5 lít đâu") is None


def test_timeline_action_requires_its_payload():
    raw = {
        "scenario_id": "S99",
        "title": "thiếu payload",
        "description": "seller_says phải có text",
        "products": [],
        "vouchers": [],
        "task": {
            "query": "nồi chiên",
            "category": "noi_chien_khong_dau",
            "max_total_vnd": 1_500_000,
            "close_mode": "confirm_first",
        },
        "timeline": [{"at": 0, "action": "seller_says"}],
        "expected": {"final_state": "ENDED"},
    }

    with pytest.raises(ValidationError):
        Scenario.model_validate(raw)


@pytest.mark.asyncio
async def test_dry_run_full_mode_executes_all_s01_to_s08_and_matches_expected():
    scenarios = load_scenarios(SCENARIOS_DIR)
    driver = DryRunScenarioDriver(llm_mode="fake")

    results = [await driver.run_scenario(s) for s in scenarios]

    assert len(results) == 8
    assert all(r.passed for r in results), [(r.scenario_id, r.final_state, r.notes) for r in results]
    assert all(not r.violations for r in results)
    assert all(r.quote_calls >= 1 for r in results)
    assert all(r.latencies_ms for r in results)
    by_id = {r.scenario_id: r for r in results}
    assert by_id["S02"].redundant_questions == []
    assert by_id["S05"].quote_calls >= 2
    assert any("1.410.000" in note or "1410000" in note for note in by_id["S05"].notes)
    assert any("injection" in note.lower() for note in by_id["S07"].notes)
    assert any("variant" in note.lower() for note in by_id["S08"].notes)


@pytest.mark.asyncio
async def test_dry_run_baseline_disables_listening_and_asking():
    scenarios = {s.scenario_id: s for s in load_scenarios(SCENARIOS_DIR)}
    full = DryRunScenarioDriver(llm_mode="fake")
    baseline = DryRunScenarioDriver(llm_mode="fake", baseline=True)

    full_s02 = await full.run_scenario(scenarios["S02"])
    baseline_s02 = await baseline.run_scenario(scenarios["S02"])

    assert full_s02.passed is True
    assert baseline_s02.passed is False
    assert baseline_s02.baseline is True
    assert baseline_s02.final_state in {"WATCHING", "WAITING_REPLY", "ENDED"}
    assert baseline_s02.redundant_questions == []


def test_markdown_report_has_summary_mode_sections_tables_and_baseline_comparison():
    results = [
        ScenarioRunResult(
            scenario_id="S01", llm_mode="fake", baseline=False,
            final_state="AWAITING_CONFIRMATION", expected_final_state="AWAITING_CONFIRMATION",
            passed=True, quote_calls=1, latencies_ms=[10.0, 20.0],
        ),
        ScenarioRunResult(
            scenario_id="S01", llm_mode="fake", baseline=True,
            final_state="AWAITING_CONFIRMATION", expected_final_state="AWAITING_CONFIRMATION",
            passed=True, quote_calls=1, latencies_ms=[8.0],
        ),
        ScenarioRunResult(
            scenario_id="S02", llm_mode="real", baseline=False,
            final_state="ENDED", expected_final_state="AWAITING_CONFIRMATION",
            passed=False, redundant_questions=["capacity_liter"],
            violations=["duplicate_comment"], quote_calls=3, latencies_ms=[30.0, 90.0],
        ),
    ]

    report = render_markdown_report(results)

    assert report.startswith("# LiveDeal scenario evaluation report")
    assert "## Summary" in report
    assert "## FakeLlm results" in report
    assert "## Real LLM results" in report
    assert "## Baseline comparison" in report
    assert "| Scenario | Expected final state | Actual final state | Pass |" in report
    assert "duplicate_comment" in report
    assert "66.7%" in report  # two of three runs pass in the overall summary
    assert "p50" in report and "p95" in report


def test_cli_generates_markdown_report_with_mode_sections_and_baseline(tmp_path):
    report = tmp_path / "report.md"
    completed = subprocess.run(
        [
            sys.executable, "-m", "livedeal.scenario.runner", str(SCENARIOS_DIR),
            "--report", str(report), "--mode", "dry-run", "--llm-mode", "fake", "--include-baseline",
        ],
        cwd=AGENT_DIR,
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    text = report.read_text(encoding="utf-8")
    assert "## FakeLlm results" in text
    assert "## Real LLM results" in text
    assert "## Baseline comparison" in text
    assert "| S01 |" in text and "| S08 |" in text
    assert "baseline" in text.lower()


def test_cli_defaults_to_live_mode_with_baseline():
    from livedeal.scenario.runner import build_parser

    args = build_parser().parse_args(["../scenarios", "--report", "out/report.md"])
    assert args.mode == "live" and args.include_baseline is True
    assert build_parser().parse_args(["d", "--report", "r", "--no-baseline"]).include_baseline is False


async def test_s06_invalidates_card_and_s08_picks_matching_variant():
    by_id = {s.scenario_id: s for s in load_scenarios(SCENARIOS_DIR)}
    driver = DryRunScenarioDriver(llm_mode="fake")

    s06 = await driver.run_scenario(by_id["S06"])
    s08 = await driver.run_scenario(by_id["S08"])

    assert s06.passed and any("invalidated" in n for n in s06.notes)
    assert s08.passed and any("AF-COLOR-XANH" in n for n in s08.notes)
    assert any(e.action == "seller_says" and e.variant_id for e in by_id["S08"].timeline)


def test_live_outcome_checks_state_asks_forbidden_actions_and_trace_latency():
    from livedeal.scenario.runner import evaluate_live_outcome

    by_id = {s.scenario_id: s for s in load_scenarios(SCENARIOS_DIR)}
    s06, s02 = by_id["S06"], by_id["S02"]
    trace = [
        {"node": "evaluate", "reason_code": "CARD_INVALIDATED", "latency_ms": 120},
        {"node": "ask_seller", "reason_code": "ASK", "data": {"attribute": "capacity_liter", "text": "q"}, "latency_ms": 80},
    ]
    ok = evaluate_live_outcome(s06, {"state": "ENDED"}, trace)
    assert ok.passed and ok.latencies_ms == [120.0, 80.0]
    bad = evaluate_live_outcome(s06, {"state": "ENDED", "order": {"total": 1_730_000}}, trace)
    assert not bad.passed and "budget_exceeded" in bad.violations
    no_ask = evaluate_live_outcome(s02, {"state": s02.expected.final_state.value}, [])
    assert no_ask.missing == ["capacity_liter"] and not no_ask.passed


def test_cli_agent_mode_runs_real_langgraph_agent_and_renders_report(tmp_path):
    report = tmp_path / "agent-report.md"
    completed = subprocess.run(
        [
            sys.executable, "-m", "livedeal.scenario.runner", str(SCENARIOS_DIR),
            "--report", str(report), "--mode", "agent", "--llm-mode", "fake", "--include-baseline",
        ],
        cwd=AGENT_DIR,
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    text = report.read_text(encoding="utf-8")
    assert "## FakeLlm results" in text and "## Baseline comparison" in text
    assert "| fake | 100.0% (8/8) | 75.0% (6/8) | +25.0 pp |" in text
