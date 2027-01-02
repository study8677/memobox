from __future__ import annotations

import codecs
import json
import subprocess
import sys
from pathlib import Path

import pytest

from evals.record import append_run, main as record_main
from evals.summarize import (
    load_runs,
    load_runs_with_lines,
    load_task_ids,
    main,
    render_text,
    summarize,
    validate_run,
)


ROOT = Path(__file__).resolve().parents[1]


def test_example_dogfood_results_cover_paired_tasks_and_pass() -> None:
    report = summarize(
        load_runs(ROOT / "evals" / "example-results.jsonl"),
        load_task_ids(ROOT / "evals" / "tasks.json"),
    )

    assert report["passes"] is True
    assert report["groups"]["C"]["reuse_rate"] == 1.0


@pytest.mark.parametrize(
    ("baseline", "c_commands", "expected_pct", "expected_text", "passes_commands"),
    [
        (8, 6, 25.0, "25.0% fewer", False),
        (8, 8, 0.0, "0.0% fewer", False),
        (8, 10, -25.0, "25.0% more", False),
        (8, 5, 37.5, "37.5% fewer", True),
        (0, 10, 0.0, "0.0% fewer", False),
    ],
)
def test_command_change_in_cli_reports(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    baseline: int,
    c_commands: int,
    expected_pct: float,
    expected_text: str,
    passes_commands: bool,
) -> None:
    runs = load_runs(ROOT / "evals" / "example-results.jsonl")
    for run in runs:
        run["investigation_commands"] = c_commands if run["group"] == "C" else baseline
    results = tmp_path / "results.jsonl"
    results.write_text("".join(json.dumps(run) + "\n" for run in runs), encoding="utf-8")

    exit_code = 0 if passes_commands else 1
    assert main([str(results), "--json"]) == exit_code
    report = json.loads(capsys.readouterr().out, parse_constant=pytest.fail)
    assert report["comparison"]["investigation_command_reduction_pct"] == expected_pct
    assert report["checks"]["investigation_command_reduction_at_least_30pct"] is passes_commands
    assert report["passes"] is passes_commands

    assert main([str(results)]) == exit_code
    assert f"commands={expected_text}," in capsys.readouterr().out


@pytest.mark.parametrize(
    ("c_seconds", "expected_pct", "expected_text", "exit_code"),
    [(10, None, "N/A", 1), (12, None, "N/A", 1), (5, 10.0, "10.0%", 0)],
)
def test_maintenance_percentage_in_cli_reports(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    c_seconds: int,
    expected_pct: float | None,
    expected_text: str,
    exit_code: int,
) -> None:
    runs = load_runs(ROOT / "evals" / "example-results.jsonl")
    for run in runs:
        run["evidence_seconds"] = {"A": 10, "B": 11, "C": c_seconds}[run["group"]]
        if run["group"] == "C":
            run["maintenance_seconds"] = 0.5
    results = tmp_path / "results.jsonl"
    results.write_text("".join(json.dumps(run) + "\n" for run in runs), encoding="utf-8")

    assert main([str(results), "--json"]) == exit_code
    report = json.loads(capsys.readouterr().out, parse_constant=pytest.fail)
    assert report["comparison"]["maintenance_pct_of_saved_time"] == expected_pct
    assert report["checks"]["maintenance_below_20pct_of_saved_time"] is (exit_code == 0)
    assert report["passes"] is (exit_code == 0)

    assert main([str(results)]) == exit_code
    assert f"maintenance={expected_text} of saved time" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("maintenance_seconds", "expected_ratio", "expected_text", "passes", "exit_code"),
    [
        (499, 19.96, "19.96% (<20%)", True, 0),
        (500, 20.0, "20.00% (>=20%)", False, 1),
        (501, 20.04, "20.04% (>=20%)", False, 1),
    ],
)
def test_maintenance_cutoff_is_unambiguous_in_text_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    maintenance_seconds: int,
    expected_ratio: float,
    expected_text: str,
    passes: bool,
    exit_code: int,
) -> None:
    runs = load_runs(ROOT / "evals" / "example-results.jsonl")
    for run in runs:
        run["evidence_seconds"] = {"A": 5000, "B": 5100, "C": 2500}[run["group"]]
        if run["group"] == "C":
            run["maintenance_seconds"] = maintenance_seconds
    results = tmp_path / "results.jsonl"
    results.write_text("".join(json.dumps(run) + "\n" for run in runs), encoding="utf-8")

    assert main([str(results), "--json"]) == exit_code
    report = json.loads(capsys.readouterr().out, parse_constant=pytest.fail)
    assert report["comparison"]["maintenance_pct_of_saved_time"] == pytest.approx(expected_ratio)
    assert report["checks"]["maintenance_below_20pct_of_saved_time"] is passes
    assert report["passes"] is passes

    assert main([str(results)]) == exit_code
    output = capsys.readouterr().out
    assert f"maintenance={expected_text} of saved time" in output
    status = "PASS" if passes else "FAIL"
    assert f"{status} maintenance_below_20pct_of_saved_time" in output.splitlines()


def test_example_results_follow_current_run_schema_required_fields() -> None:
    schema = json.loads((ROOT / "evals" / "run.schema.json").read_text(encoding="utf-8"))
    required = set(schema["required"])
    raw_runs = [
        json.loads(line)
        for line in (ROOT / "evals" / "example-results.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]

    assert raw_runs
    assert all(required <= run.keys() for run in raw_runs)


def test_dogfood_summary_rejects_unpaired_task_groups() -> None:
    shared = {
        "correctness": 1.0,
        "evidence_seconds": 10,
        "investigation_commands": 1,
        "context_units": 100,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0,
        "used_memory_ids": [],
    }
    runs = [
        shared | {"run_id": "hard-A", "task_id": "hard", "group": "A"},
        shared | {"run_id": "hard-B", "task_id": "hard", "group": "B"},
        shared | {"run_id": "easy-C", "task_id": "easy", "group": "C"},
    ]

    with pytest.raises(ValueError, match="equal paired A/B/C runs"):
        summarize(runs, {"hard", "easy"})


def _paired_a_b_c(
    a: tuple[float, int, float],
    b: tuple[float, int, float],
    c: tuple[float, int, float],
    *,
    c_maintenance: float = 4.0,
) -> list[dict[str, object]]:
    """One task with the same shape in groups A, B and C."""

    rows: list[dict[str, object]] = []
    for group, (seconds, commands, correctness), maintenance in (
        ("A", a, 0.0),
        ("B", b, 0.0),
        ("C", c, c_maintenance),
    ):
        rows.append(
            {
                "run_id": f"task-{group}-1",
                "task_id": "task",
                "group": group,
                "correctness": correctness,
                "evidence_seconds": seconds,
                "investigation_commands": commands,
                "context_units": 100,
                "context_unit": "tokens",
                "stale_memory_misuses": 0,
                "maintenance_seconds": maintenance,
                # a baseline group cannot use MemoBox ids
                "opened_memory_ids": [] if group in ("A", "B") else ["mem-1"],
                "reused_memory_ids": [],
            }
        )
    return rows


@pytest.mark.parametrize(
    ("baseline", "c_seconds", "expected_pct", "expected_text", "passes"),
    [
        (100.0, 75.04, 24.96, "24.96% (<25%)", False),
        (100.0, 75.001, 24.999, "25.00% (<25%)", False),
        (100.0, 75.0, 25.0, "25.00% (>=25%)", True),
        (0.3, 0.225, 25.0, "25.00% (>=25%)", True),
        # The reduction is just below 25% but rounds to 25.0 as a float.
        (0.015000000000000001, 0.011250000000000001, 25.0, "25.00% (<25%)", False),
        (100.0, 74.96, 25.04, "25.04% (>=25%)", True),
        (100.0, 80.0, 20.0, "20.0%", False),
        (0.0, 5.0, 0.0, "0.0%", False),
    ],
)
def test_evidence_time_cutoff_is_unambiguous_in_text_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    baseline: float,
    c_seconds: float,
    expected_pct: float,
    expected_text: str,
    passes: bool,
) -> None:
    runs = _paired_a_b_c(
        (baseline, 10, 1.0), (baseline + 20, 12, 1.0), (c_seconds, 6, 1.0),
        c_maintenance=0.0,
    )
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"task"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    results.write_text("".join(json.dumps(run) + "\n" for run in runs), encoding="utf-8")

    args = [str(results), "--tasks", str(tasks)]
    exit_code = 0 if passes else 1
    assert main([*args, "--json"]) == exit_code
    report = json.loads(capsys.readouterr().out, parse_constant=pytest.fail)
    assert report["groups"]["C"]["median_evidence_seconds"] == c_seconds
    assert report["comparison"]["evidence_time_reduction_pct"] == pytest.approx(expected_pct)
    check = "evidence_time_reduction_at_least_25pct"
    assert report["checks"][check] is passes
    assert report["passes"] is passes

    assert main(args) == exit_code
    output = capsys.readouterr().out
    assert f"evidence={expected_text} faster," in output
    status = "PASS" if passes else "FAIL"
    assert f"{status} {check}" in output.splitlines()
    assert f"OVERALL {status}" in output.splitlines()


def test_maintenance_just_below_limit_passes_when_report_rounds_to_20() -> None:
    from evals.summarize import render_text

    runs = _paired_a_b_c(
        (0.5, 10, 1.0), (0.6, 12, 1.0), (0.19999999999999998, 6, 1.0),
        c_maintenance=0.06,
    )
    report = summarize(runs, {"task"})

    assert report["comparison"]["maintenance_pct_of_saved_time"] == 20.0
    assert report["checks"]["maintenance_below_20pct_of_saved_time"] is True
    assert report["passes"] is True
    assert "maintenance=20.00% (<20%) of saved time" in render_text(report)


def test_exact_decimal_maintenance_limit_fails_even_when_evidence_passes() -> None:
    runs = _paired_a_b_c(
        (0.4, 10, 1.0), (0.5, 12, 1.0), (0.3, 6, 1.0), c_maintenance=0.02
    )
    report = summarize(runs, {"task"})

    assert report["checks"]["evidence_time_reduction_at_least_25pct"] is True
    assert report["checks"]["maintenance_below_20pct_of_saved_time"] is False
    assert report["comparison"]["maintenance_pct_of_saved_time"] == 20.0
    assert report["passes"] is False


def test_even_sample_timing_medians_preserve_decimal_cutoffs() -> None:
    runs = _paired_a_b_c(
        (0.1, 10, 1.0), (0.5, 12, 1.0), (0.3, 6, 1.0), c_maintenance=0.01
    )
    second = _paired_a_b_c(
        (0.7, 10, 1.0), (0.5, 12, 1.0), (0.3, 6, 1.0), c_maintenance=0.03
    )
    for row in second:
        row["run_id"] = f"{row['run_id']}-second"
    report = summarize(runs + second, {"task"})

    assert report["groups"]["A"]["median_evidence_seconds"] == 0.4
    assert report["comparison"]["evidence_time_reduction_pct"] == 25.0
    assert report["comparison"]["maintenance_pct_of_saved_time"] == 20.0


@pytest.mark.parametrize("best_group", ["A", "B"])
@pytest.mark.parametrize(
    ("first_score", "delta"),
    [(0.15, 0.0), (0.14, -0.005), (0.16, 0.005), (0.14999999999999997, -1.5e-17)],
)
def test_decimal_correctness_means(best_group: str, first_score: float, delta: float) -> None:
    runs = []
    for index, (baseline, score) in enumerate([(0.1, first_score), (0.2, 0.15)]):
        a, b = (baseline, 0.0) if best_group == "A" else (0.0, baseline)
        for row in _paired_a_b_c((100, 10, a), (100, 10, b), (75, 7, score)):
            runs.append(row | {"run_id": f"{index}-{row['group']}"})

    for ordered in (runs, runs[::-1]):
        report = json.loads(json.dumps(summarize(ordered, {"task"})))
        assert report["checks"]["correctness_no_regression"] is (delta >= 0)
        assert report["comparison"]["correctness_delta"] == delta
        assert report["groups"][best_group]["mean_correctness"] == 0.15
        assert report["passes"] is (delta >= 0)


def test_each_metric_is_compared_with_its_own_best_baseline() -> None:
    # A is fastest, B uses the fewest commands, B has the best correctness, so
    # every comparison has to pick its own baseline instead of one group.
    report = summarize(
        _paired_a_b_c((100.0, 14, 0.80), (120.0, 10, 0.90), (75.0, 7, 0.90)),
        {"task"},
    )

    comparison = report["comparison"]
    assert comparison["evidence_time_reduction_pct"] == pytest.approx(25.0)
    assert comparison["investigation_command_reduction_pct"] == pytest.approx(30.0)
    assert comparison["correctness_delta"] == pytest.approx(0.0)
    assert comparison["maintenance_pct_of_saved_time"] == pytest.approx(16.0)
    assert report["checks"] == {
        "evidence_time_reduction_at_least_25pct": True,
        "investigation_command_reduction_at_least_30pct": True,
        "correctness_no_regression": True,
        "zero_stale_memory_misuse": True,
        "maintenance_below_20pct_of_saved_time": True,
    }
    assert report["passes"] is True

    # The best of A and B does not depend on which of the two came first.
    swapped = summarize(
        _paired_a_b_c((120.0, 10, 0.90), (100.0, 14, 0.80), (75.0, 7, 0.90)),
        {"task"},
    )
    assert swapped["comparison"] == comparison
    assert swapped["checks"] == report["checks"]
    assert swapped["passes"] is True


def test_a_single_failing_threshold_is_named_alone() -> None:
    slower = summarize(
        _paired_a_b_c((100.0, 14, 0.80), (120.0, 10, 0.90), (75.0, 8, 0.90)),
        {"task"},
    )
    assert [name for name, passed in slower["checks"].items() if not passed] == [
        "investigation_command_reduction_at_least_30pct"
    ]
    assert slower["passes"] is False

    worse = summarize(
        _paired_a_b_c((100.0, 14, 0.80), (120.0, 10, 0.90), (75.0, 7, 0.85)),
        {"task"},
    )
    assert [name for name, passed in worse["checks"].items() if not passed] == [
        "correctness_no_regression"
    ]
    assert worse["passes"] is False


def test_append_run_records_opened_and_reused_ids(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"real-task"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    run = {
        "run_id": "real-task-C-1",
        "task_id": "real-task",
        "group": "C",
        "correctness": 1.0,
        "evidence_seconds": 12.5,
        "investigation_commands": 2,
        "context_units": 300,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 1.5,
        "opened_memory_ids": ["opened", "reused"],
        "reused_memory_ids": ["reused"],
    }

    append_run(results, tasks, run)

    assert load_runs(results) == [run]


def _command_case(baseline_commands: int, c_commands: int) -> dict[str, object]:
    """One paired task whose groups differ only in their command counts."""

    runs: list[dict[str, object]] = []
    for group, commands, seconds, maintenance in (
        ("A", baseline_commands, 100.0, 0.0),
        ("B", baseline_commands, 120.0, 0.0),
        ("C", c_commands, 75.0, 0.0),
    ):
        runs.append(
            {
                "run_id": f"task-{group}-1",
                "task_id": "task",
                "group": group,
                "correctness": 1.0,
                "evidence_seconds": seconds,
                "investigation_commands": commands,
                "context_units": 100,
                "context_unit": "tokens",
                "stale_memory_misuses": 0,
                "maintenance_seconds": maintenance,
                "opened_memory_ids": [] if group in ("A", "B") else ["mem-1"],
                "reused_memory_ids": [],
            }
        )
    return summarize(runs, {"task"})


@pytest.mark.parametrize(
    ("baseline_commands", "c_commands", "shown", "passed", "reduction"),
    [
        # 29.95% rounds to 30.0% in the one-decimal text, and the check fails
        (207, 145, "commands=29.95% (<30%) fewer", False, 29.951690821256042),
        # exactly 30%
        (200, 140, "commands=30.00% (>=30%) fewer", True, 30.0),
        # 30.05% also rounds to 30.0%, and the check passes
        (203, 142, "commands=30.05% (>=30%) fewer", True, 30.049261083743842),
        # away from the boundary the text stays as it was
        (200, 100, "commands=50.0% fewer", True, 50.0),
    ],
)
def test_command_reduction_text_says_which_side_of_the_30pct_cutoff(
    baseline_commands: int,
    c_commands: int,
    shown: str,
    passed: bool,
    reduction: float,
) -> None:
    report = _command_case(baseline_commands, c_commands)
    text = render_text(report, "tokens")

    assert report["comparison"]["investigation_command_reduction_pct"] == pytest.approx(reduction)
    assert shown in text
    assert f"{'PASS' if passed else 'FAIL'} investigation_command_reduction_at_least_30pct" in text
    # the qualifier is text only: the JSON report keeps the raw value
    assert "(<30%)" not in json.dumps(report)
    assert "(>=30%)" not in json.dumps(report)


def test_append_run_rejects_unknown_task_without_writing(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"known"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    run = {
        "run_id": "invented-C-1",
        "task_id": "invented",
        "group": "C",
        "correctness": 1.0,
        "evidence_seconds": 1,
        "investigation_commands": 1,
        "context_units": 1,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }

    with pytest.raises(ValueError, match="unknown task_id"):
        append_run(results, tasks, run)

    assert not results.exists()


@pytest.mark.parametrize("existing_order", [("tokens", "characters"), ("characters", "tokens")])
@pytest.mark.parametrize("incoming_unit", ["tokens", "characters"])
def test_append_run_rejects_existing_file_with_mixed_context_units(
    tmp_path: Path,
    existing_order: tuple[str, str],
    incoming_unit: str,
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"real-task"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    base = {
        "task_id": "real-task",
        "group": "C",
        "correctness": 1.0,
        "evidence_seconds": 1.0,
        "investigation_commands": 1,
        "context_units": 100,
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0.0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    initial_rows = [
        base | {"run_id": f"existing-{idx}", "context_unit": unit}
        for idx, unit in enumerate(existing_order, 1)
    ]
    raw = "".join(json.dumps(row, sort_keys=True) + "\n" for row in initial_rows).encode("utf-8")
    results.write_bytes(raw)

    incoming = base | {"run_id": "new-run", "context_unit": incoming_unit}
    with pytest.raises(ValueError, match="mixed context units"):
        append_run(results, tasks, incoming)

    assert results.read_bytes() == raw


@pytest.mark.parametrize(
    "existing_tasks",
    [
        ["removed-task"],
        ["kept-task", "removed-task"],
        ["removed-task", "kept-task"],
    ],
)
def test_append_run_rejects_existing_unknown_task_ids(
    tmp_path: Path,
    existing_tasks: list[str],
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"kept-task"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    base = {
        "group": "C",
        "correctness": 1.0,
        "evidence_seconds": 1.0,
        "investigation_commands": 1,
        "context_units": 100,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0.0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    initial_rows = [
        base | {"run_id": f"existing-{idx}", "task_id": task_id}
        for idx, task_id in enumerate(existing_tasks, 1)
    ]
    raw = "".join(json.dumps(row, sort_keys=True) + "\n" for row in initial_rows).encode("utf-8")
    results.write_bytes(raw)

    incoming = base | {"run_id": "new-kept-run", "task_id": "kept-task"}
    with pytest.raises(ValueError, match="unknown task ids: removed-task"):
        append_run(results, tasks, incoming)

    assert results.read_bytes() == raw


def test_concurrent_recorders_append_duplicate_run_only_once(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"real-task"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    command = [
        sys.executable,
        str(ROOT / "evals" / "record.py"),
        str(results),
        "--tasks",
        str(tasks),
        "--run-id",
        "same-run",
        "--task-id",
        "real-task",
        "--group",
        "C",
        "--correctness",
        "1",
        "--evidence-seconds",
        "1",
        "--investigation-commands",
        "1",
        "--context-units",
        "1",
        "--context-unit",
        "tokens",
        "--stale-memory-misuses",
        "0",
        "--maintenance-seconds",
        "0",
    ]

    processes = [
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(2)
    ]
    completed = [process.communicate() + (process.returncode,) for process in processes]

    assert sorted(item[2] for item in completed) == [0, 2]
    assert len(load_runs(results)) == 1


def test_validate_run_rejects_reuse_that_was_not_opened() -> None:
    run = {
        "run_id": "task-C-1",
        "task_id": "task",
        "group": "C",
        "correctness": 1.0,
        "evidence_seconds": 1,
        "investigation_commands": 1,
        "context_units": 1,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0,
        "opened_memory_ids": [],
        "reused_memory_ids": ["not-opened"],
    }

    with pytest.raises(ValueError, match="subset"):
        validate_run(run)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("investigation_commands", 1.5, "non-negative integer"),
        ("unexpected", 1, "unknown unexpected"),
    ],
)
def test_validate_run_rejects_malformed_key_fields(
    field: str, value: object, message: str
) -> None:
    run = {
        "run_id": "task-A-1",
        "task_id": "task",
        "group": "A",
        "correctness": 1.0,
        "evidence_seconds": 1,
        "investigation_commands": 1,
        "context_units": 1,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    run[field] = value

    with pytest.raises(ValueError, match=message):
        validate_run(run)


@pytest.mark.parametrize("field", ["run_id", "task_id", "context_unit"])
@pytest.mark.parametrize(
    ("value", "is_valid"),
    [
        ("", False),
        ("   ", False),
        (None, False),
        (123, False),
        ("valid-value", True),
    ],
)
def test_validate_run_required_nonempty_string_fields(
    field: str, value: object, is_valid: bool
) -> None:
    run = {
        "run_id": "task-A-1",
        "task_id": "task",
        "group": "A",
        "correctness": 1.0,
        "evidence_seconds": 1,
        "investigation_commands": 1,
        "context_units": 1,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    run[field] = value

    if is_valid:
        validated = validate_run(run)
        assert validated[field] == value
    else:
        with pytest.raises(ValueError, match=field):
            validate_run(run)


def test_validate_run_rejects_memobox_usage_in_baselines() -> None:
    run = {
        "run_id": "task-B-1",
        "task_id": "task",
        "group": "B",
        "correctness": 1.0,
        "evidence_seconds": 1,
        "investigation_commands": 1,
        "context_units": 1,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0,
        "opened_memory_ids": ["memobox-id"],
        "reused_memory_ids": [],
    }

    with pytest.raises(ValueError, match="group B cannot use MemoBox ids"):
        validate_run(run)


@pytest.mark.parametrize("reversed_rows", [False, True])
@pytest.mark.parametrize(
    ("misuses_by_task", "expected_total", "expected_status", "exit_code"),
    [
        ([0, 0, 0, 0, 0], 0, "PASS", 0),
        ([1, 0, 0, 0, 0], 1, "FAIL", 1),
        ([0, 0, 1, 0, 0], 1, "FAIL", 1),
        ([1, 2, 0, 0, 0], 3, "FAIL", 1),
        ([1, 0, 2, 0, 0], 3, "FAIL", 1),
    ],
)
def test_stale_memory_misuse_count_in_cli_reports(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    misuses_by_task: list[int],
    expected_total: int,
    expected_status: str,
    exit_code: int,
    reversed_rows: bool,
) -> None:
    runs = load_runs(ROOT / "evals" / "example-results.jsonl")
    c_runs = [run for run in runs if run["group"] == "C"]
    for run, count in zip(c_runs, misuses_by_task, strict=True):
        run["stale_memory_misuses"] = count
    if reversed_rows:
        runs = list(reversed(runs))

    results = tmp_path / "results.jsonl"
    results.write_text("".join(json.dumps(run) + "\n" for run in runs), encoding="utf-8")

    assert main([str(results), "--json"]) == exit_code
    report = json.loads(capsys.readouterr().out, parse_constant=pytest.fail)
    assert set(report.keys()) == {"groups", "comparison", "checks", "passes"}
    assert report["groups"]["C"]["stale_memory_misuses"] == expected_total
    assert report["checks"]["zero_stale_memory_misuse"] is (expected_total == 0)
    assert report["passes"] is (exit_code == 0)

    assert main([str(results)]) == exit_code
    text = capsys.readouterr().out
    assert (
        f"{expected_status} zero_stale_memory_misuse "
        f"(group C stale_memory_misuses={expected_total})"
        in text.splitlines()
    )
    assert f"OVERALL {expected_status}" in text.splitlines()


@pytest.mark.parametrize(
    ("context_unit", "group_values", "expected_snippets", "reverse_order"),
    [
        (
            "tokens",
            {"A": [0, 0], "B": [250, 251], "C": [99, 99]},
            ["A: ", "context=0.0 tokens ", "context=250.5 tokens ", "context=99.0 tokens "],
            False,
        ),
        (
            "characters",
            {"A": [0, 0], "B": [251, 250], "C": [99, 99]},
            [
                "A: ",
                "context=0.0 characters ",
                "context=250.5 characters ",
                "context=99.0 characters ",
            ],
            True,
        ),
    ],
)
def test_context_usage_with_unit_in_cli_text_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    context_unit: str,
    group_values: dict[str, list[int]],
    expected_snippets: list[str],
    reverse_order: bool,
) -> None:
    tasks = load_task_ids(ROOT / "evals" / "tasks.json")
    two_tasks = sorted(tasks)[:2]
    tasks_file = tmp_path / "tasks.json"
    tasks_file.write_text(
        json.dumps([{"id": tid} for tid in two_tasks]),
        encoding="utf-8",
    )
    runs = [
        run for run in load_runs(ROOT / "evals" / "example-results.jsonl") if run["task_id"] in two_tasks
    ]
    seen: dict[str, int] = {"A": 0, "B": 0, "C": 0}
    for run in runs:
        group = run["group"]
        idx = seen[group]
        seen[group] += 1
        run["context_unit"] = context_unit
        run["context_units"] = group_values[group][idx]
    if reverse_order:
        runs.reverse()
    results = tmp_path / "results.jsonl"
    results.write_text("".join(json.dumps(run) + "\n" for run in runs), encoding="utf-8")

    # Direct single-argument render_text(report) stays compatible and omits unit.
    report = summarize(runs, set(two_tasks))
    from evals.summarize import render_text

    assert "context=" not in render_text(report)

    expected_exit = 0 if report["passes"] else 1
    assert main([str(results), "--tasks", str(tasks_file), "--json"]) == expected_exit
    json_report = json.loads(capsys.readouterr().out)
    assert "context_unit" not in json_report
    assert json_report["groups"]["B"]["median_context_units"] == 250.5

    assert main([str(results), "--tasks", str(tasks_file)]) == expected_exit
    text_out = capsys.readouterr().out
    for snippet in expected_snippets:
        assert snippet in text_out


@pytest.mark.parametrize("ids", ["aab", "baa", "abac", "caba"])
@pytest.mark.parametrize("ending", [b"", b"\n"])
def test_append_run_rejects_duplicate_history_without_writing(
    tmp_path: Path, ids: str, ending: bytes
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"real-task"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    base = {
        "task_id": "real-task",
        "group": "C",
        "correctness": 1.0,
        "evidence_seconds": 1.0,
        "investigation_commands": 1,
        "context_units": 100,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0.0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    rows = [json.dumps(base | {"run_id": name}).encode() for name in ids]
    raw = b"\n".join(rows) + ending
    results.write_bytes(raw)

    with pytest.raises(ValueError, match="duplicate run_id: a"):
        append_run(results, tasks, base | {"run_id": "new-run"})
    assert results.read_bytes() == raw


def _duplicate_history(tmp_path: Path, rows: list[dict[str, object]]) -> Path:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"real-task"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    results.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return results


@pytest.mark.parametrize(
    ("gap", "expected"),
    [(0, "(lines 1 and 2)"), (1, "(lines 1 and 3)")],
)
def test_append_run_names_the_line_of_the_existing_duplicate(
    tmp_path: Path, gap: int, expected: str
) -> None:
    base = {
        "task_id": "real-task",
        "group": "C",
        "correctness": 1.0,
        "evidence_seconds": 1.0,
        "investigation_commands": 1,
        "context_units": 100,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0.0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"real-task"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    # A blank line still counts as a physical line, so the records sit on 1 and 3.
    lines = [json.dumps(base | {"run_id": "kept"})]
    lines.extend([""] * gap)
    lines.append(json.dumps(base | {"run_id": "kept"}))
    results.write_text("\n".join(lines) + "\n", encoding="utf-8")
    raw = results.read_bytes()

    # The duplicate is in the history already, so only its own line is named.
    with pytest.raises(ValueError) as error:
        append_run(results, tasks, base | {"run_id": "new-run"})

    assert str(error.value) == f"duplicate run_id: kept {expected}"
    assert results.read_bytes() == raw


def test_append_run_names_only_the_existing_line_for_a_proposed_duplicate(
    tmp_path: Path,
) -> None:
    base = {
        "task_id": "real-task",
        "group": "C",
        "correctness": 1.0,
        "evidence_seconds": 1.0,
        "investigation_commands": 1,
        "context_units": 100,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0.0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    rows: list[dict[str, object]] = [base | {"run_id": "other"}, base | {"run_id": "kept"}]
    results = _duplicate_history(tmp_path, rows)
    tasks = tmp_path / "tasks.json"
    raw = results.read_bytes()

    with pytest.raises(ValueError) as error:
        append_run(results, tasks, base | {"run_id": "kept"})

    # A record that was never written has no line, so only the real one is named.
    assert str(error.value) == "duplicate run_id: kept (line 2)"
    assert results.read_bytes() == raw


@pytest.mark.parametrize(
    ("gap", "expected"),
    [(0, "(lines 1 and 2)"), (1, "(lines 1 and 3)")],
)
def test_summarize_names_both_lines_of_a_duplicate_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], gap: int, expected: str
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"real-task"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    base = {
        "task_id": "real-task",
        "correctness": 1.0,
        "evidence_seconds": 1.0,
        "investigation_commands": 1,
        "context_units": 100,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0.0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    lines = [json.dumps(base | {"run_id": "run", "group": "A"})]
    lines.extend([""] * gap)
    lines.append(json.dumps(base | {"run_id": "run", "group": "C"}))
    results.write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert main([str(results), "--tasks", str(tasks)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"error: duplicate run_id: run {expected}\n"

    runs, read_lines = load_runs_with_lines(results)
    assert read_lines == [1, 2 + gap]
    with pytest.raises(ValueError) as error:
        summarize(runs, {"real-task"}, lines=read_lines)
    assert str(error.value) == f"duplicate run_id: run {expected}"


@pytest.mark.parametrize("reverse_order", [False, True])
def test_summarize_rejects_unbalanced_per_task_counts_with_balanced_totals(
    reverse_order: bool,
) -> None:
    base = {
        "correctness": 1.0,
        "evidence_seconds": 10.0,
        "investigation_commands": 1,
        "context_units": 100,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0.0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    rows = []
    # task-1: A/B/C = 2/1/1, task-2: A/B/C = 1/2/2 -> global totals 3/3/3
    for idx, (task, grp) in enumerate(
        [
            ("task-1", "A"), ("task-1", "A"), ("task-1", "B"), ("task-1", "C"),
            ("task-2", "A"), ("task-2", "B"), ("task-2", "B"), ("task-2", "C"), ("task-2", "C"),
        ],
        1,
    ):
        rows.append(base | {"run_id": f"r-{idx}", "task_id": task, "group": grp})
    if reverse_order:
        rows.reverse()

    with pytest.raises(ValueError, match="equal paired A/B/C runs"):
        summarize(rows, {"task-1", "task-2"})


@pytest.mark.parametrize("reverse_order", [False, True])
def test_summarize_accepts_balanced_per_task_counts_with_matching_totals(
    reverse_order: bool,
) -> None:
    base = {
        "correctness": 1.0,
        "evidence_seconds": 10.0,
        "investigation_commands": 1,
        "context_units": 100,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0.0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    rows = []
    # task-1: A/B/C = 1/1/1, task-2: A/B/C = 2/2/2 -> global totals 3/3/3
    for idx, (task, grp) in enumerate(
        [
            ("task-1", "A"), ("task-1", "B"), ("task-1", "C"),
            ("task-2", "A"), ("task-2", "A"), ("task-2", "B"), ("task-2", "B"), ("task-2", "C"), ("task-2", "C"),
        ],
        1,
    ):
        rows.append(base | {"run_id": f"b-{idx}", "task_id": task, "group": grp})
    if reverse_order:
        rows.reverse()

    report = summarize(rows, {"task-1", "task-2"})
    assert {g: report["groups"][g]["runs"] for g in ("A", "B", "C")} == {"A": 3, "B": 3, "C": 3}


def _synthetic_run(run_id: str, task_id: str, group: str, **overrides) -> dict:
    row = {
        "run_id": run_id,
        "task_id": task_id,
        "group": group,
        "correctness": 1.0,
        "evidence_seconds": 10.0,
        "investigation_commands": 1,
        "context_units": 100,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0.0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    row.update(overrides)
    return row


@pytest.mark.parametrize("reason", ["unknown", "missing"])
@pytest.mark.parametrize(
    ("ids", "display"),
    [
        (["alpha, beta"], "'alpha, beta'"),
        (["beta", "alpha"], "alpha, beta"),
        (["alpha", "Alpha"], "Alpha, alpha"),
        ([" leading", "trailing "], "' leading', 'trailing '"),
        (["two\nlines", "one\ttab"], r"'one\ttab', 'two\nlines'"),
        (["'alpha, beta'"], '"\'alpha, beta\'"'),
    ],
)
def test_task_id_diagnostics(reason: str, ids: list[str], display: str) -> None:
    observed = ids if reason == "unknown" else ["known"]
    expected = {"known"} if reason == "unknown" else {"known", *ids}
    rows = [_synthetic_run(str(i), task, "A") for i, task in enumerate(observed)]
    with pytest.raises(ValueError) as error:
        summarize(rows, expected)
    assert str(error.value) == f"{reason} task ids: {display}"


@pytest.mark.parametrize("as_json", [False, True])
def test_task_id_diagnostics_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], as_json: bool
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"known"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    row = _synthetic_run("run", "alpha, beta", "A")
    original = (json.dumps(row) + "\n").encode("utf-8")
    results.write_bytes(original)
    args = [str(results), "--tasks", str(tasks)]
    if as_json:
        args.append("--json")
    assert main(args) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "error: unknown task ids: 'alpha, beta'\n"
    assert results.read_bytes() == original


@pytest.mark.parametrize(
    ("used", "expected"), [(0, "0%"), (1, "<1%"), (125, "50%"), (249, ">99%"), (250, "100%")]
)
def test_text_usage_rates_distinguish_endpoints(used: int, expected: str) -> None:
    from evals.summarize import render_text

    tasks = {f"task-{i}" for i in range(250)}
    rows = [
        _synthetic_run(
            f"{task}-{group}", task, group,
            opened_memory_ids=["memory"] if group == "C" and i < used else [],
            reused_memory_ids=["memory"] if group == "C" and i < used else [],
        )
        for i, task in enumerate(sorted(tasks))
        for group in ("A", "B", "C")
    ]
    report = summarize(rows, tasks)
    assert report["groups"]["C"]["opened_rate"] == used / 250
    assert report["groups"]["C"]["reuse_rate"] == used / 250
    assert f"opened={expected} reuse={expected}" in render_text(report)


@pytest.mark.parametrize("reverse_order", [False, True])
def test_summarize_mixed_legacy_and_modern_memory_rates(reverse_order: bool) -> None:
    tasks = ("legacy", "opened-only", "neither")
    rows = [
        _synthetic_run(f"{task}-{group}", task, group)
        for task in tasks
        for group in ("A", "B")
    ]
    legacy = _synthetic_run("legacy-C", "legacy", "C", used_memory_ids=["mem-1", "mem-2"])
    del legacy["opened_memory_ids"], legacy["reused_memory_ids"]
    rows.extend([
        legacy,
        _synthetic_run("opened-only-C", "opened-only", "C", opened_memory_ids=["mem-3", "mem-4"]),
        _synthetic_run("neither-C", "neither", "C"),
    ])
    if reverse_order:
        rows.reverse()

    group_c = summarize(rows, set(tasks))["groups"]["C"]
    assert group_c["opened_rate"] == 2 / 3
    assert group_c["reuse_rate"] == 1 / 3


def test_mixed_memory_fields_normalize_and_report_matching_lists() -> None:
    rows = [
        _synthetic_run("mixed-A", "task", "A"),
        _synthetic_run("mixed-B", "task", "B"),
        _synthetic_run(
            "mixed-C",
            "task",
            "C",
            used_memory_ids=["mem-1", "mem-2"],
            opened_memory_ids=["mem-1", "mem-2", "mem-3"],
            reused_memory_ids=["mem-1", "mem-2"],
        ),
    ]

    normalized = validate_run(rows[-1], location="run 3")
    assert normalized["opened_memory_ids"] == ["mem-1", "mem-2", "mem-3"]
    assert normalized["reused_memory_ids"] == ["mem-1", "mem-2"]

    group_c = summarize(rows, {"task"})["groups"]["C"]
    assert group_c["opened_rate"] == 1.0
    assert group_c["reuse_rate"] == 1.0


def test_mixed_memory_fields_reject_conflicting_legacy_and_reused_lists() -> None:
    row = _synthetic_run(
        "conflicting-C",
        "task",
        "C",
        used_memory_ids=["mem-1"],
        opened_memory_ids=["mem-1", "mem-2"],
        reused_memory_ids=["mem-2"],
    )

    with pytest.raises(ValueError) as error:
        validate_run(row, location="run 1")

    message = str(error.value)
    assert "used_memory_ids" in message
    assert "reused_memory_ids" in message


@pytest.mark.parametrize(
    ("present_field", "missing_field"),
    [
        ("opened_memory_ids", "reused_memory_ids"),
        ("reused_memory_ids", "opened_memory_ids"),
    ],
)
def test_mixed_memory_fields_name_each_missing_modern_field(
    present_field: str, missing_field: str
) -> None:
    row = _synthetic_run(
        "incomplete-C",
        "task",
        "C",
        used_memory_ids=["mem-1"],
        **{present_field: ["mem-1"]},
    )
    del row[missing_field]

    with pytest.raises(ValueError, match=missing_field):
        validate_run(row, location="run 1")


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize(
    ("kind", "expected_diagnostic"),
    [
        ("missing", "results"),
        ("malformed_json", "Expecting"),
        ("incomplete_groups", "equal paired A/B/C runs"),
    ],
)
def test_summarizer_cli_exit_2_and_stderr_for_invalid_inputs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    as_json: bool,
    kind: str,
    expected_diagnostic: str,
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps([{"id": "task-1"}]), encoding="utf-8")
    results = tmp_path / "results.jsonl"
    if kind == "missing":
        pass  # deliberately absent
    elif kind == "malformed_json":
        results.write_text('{"run_id": "broken"\n', encoding="utf-8")
    else:
        rows = [
            _synthetic_run("incomplete-1", "task-1", "A"),
            _synthetic_run("incomplete-2", "task-1", "B"),
        ]
        results.write_text(
            "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
        )

    argv = [str(results), "--tasks", str(tasks)]
    if as_json:
        argv.append("--json")
    assert main(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert expected_diagnostic in captured.err
    if kind == "missing":
        assert results.name in captured.err
    elif kind == "malformed_json":
        assert "line 1" in captured.err
    else:
        assert "task-1" in captured.err


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_summarizer_cli_distinguishes_valid_and_valid_but_failing_reports(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    as_json: bool,
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps([{"id": "task-1"}]), encoding="utf-8")
    rows = [
        _synthetic_run("ok-A", "task-1", "A", evidence_seconds=40.0, investigation_commands=8),
        _synthetic_run("ok-B", "task-1", "B", evidence_seconds=40.0, investigation_commands=8),
        _synthetic_run("ok-C", "task-1", "C", evidence_seconds=20.0, investigation_commands=4),
    ]
    results = tmp_path / "results.jsonl"
    results.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

    argv = [str(results), "--tasks", str(tasks)]
    if as_json:
        argv.append("--json")
    assert main(argv) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert (json.loads(captured.out)["passes"] is True) if as_json else ("OVERALL PASS" in captured.out)

    failing_rows = [
        _synthetic_run("fail-A", "task-1", "A", evidence_seconds=40.0, investigation_commands=1),
        _synthetic_run("fail-B", "task-1", "B", evidence_seconds=40.0, investigation_commands=1),
        _synthetic_run("fail-C", "task-1", "C", evidence_seconds=40.0, investigation_commands=9),
    ]
    results.write_text(
        "\n".join(json.dumps(row) for row in failing_rows) + "\n", encoding="utf-8"
    )
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    assert (json.loads(captured.out)["passes"] is False) if as_json else ("OVERALL FAIL" in captured.out)


def _group_c_run(**overrides: object) -> dict[str, object]:
    """A valid group C run, so only the field each case names varies."""

    run: dict[str, object] = {
        "run_id": "memory-ids-C-1",
        "task_id": "memory-ids",
        "group": "C",
        "correctness": 1.0,
        "evidence_seconds": 1,
        "investigation_commands": 1,
        "context_units": 1,
        "context_unit": "tokens",
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    run.update(overrides)
    return run


@pytest.mark.parametrize(
    "field", ["correctness", "evidence_seconds", "maintenance_seconds"]
)
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_validate_run_rejects_non_finite_metrics(field: str, value: float) -> None:
    with pytest.raises(ValueError, match=f"{field} must be finite"):
        validate_run(_group_c_run(**{field: value}))


@pytest.mark.parametrize(
    "field",
    [
        "correctness",
        "evidence_seconds",
        "maintenance_seconds",
        "investigation_commands",
        "context_units",
    ],
)
def test_validate_run_rejects_metrics_too_large_for_float(field: str) -> None:
    with pytest.raises(ValueError, match=f"run: {field} must be finite"):
        validate_run(_group_c_run(**{field: 10**400}))


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_summarizer_reports_oversized_integer_as_input_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], as_json: bool
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"memory-ids"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    row = _group_c_run(evidence_seconds=10**400)
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")
    argv = [str(results), "--tasks", str(tasks)]
    if as_json:
        argv.append("--json")
    assert main(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: line 1: evidence_seconds must be finite" in captured.err


@pytest.mark.parametrize(
    ("correctness", "evidence_seconds", "maintenance_seconds"),
    [(0.0, 0, 0), (1.0, 1.5, 0.25)],
)
def test_validate_run_accepts_finite_metric_boundaries(
    correctness: float, evidence_seconds: float, maintenance_seconds: float
) -> None:
    run = _group_c_run(
        correctness=correctness,
        evidence_seconds=evidence_seconds,
        maintenance_seconds=maintenance_seconds,
    )
    assert validate_run(run) == run


@pytest.mark.parametrize(
    ("overrides", "opened", "reused"),
    [
        ({}, [], []),
        (
            {"opened_memory_ids": ["mem-1", "mem-2"], "reused_memory_ids": ["mem-2"]},
            ["mem-1", "mem-2"],
            ["mem-2"],
        ),
        (
            {
                "used_memory_ids": ["mem-1"],
                "opened_memory_ids": ["mem-1"],
                "reused_memory_ids": ["mem-1"],
            },
            ["mem-1"],
            ["mem-1"],
        ),
        (
            {
                "used_memory_ids": [],
                "opened_memory_ids": ["mem-1"],
                "reused_memory_ids": [],
            },
            ["mem-1"],
            [],
        ),
    ],
)
def test_validate_run_accepts_distinct_memory_ids(
    overrides: dict[str, object], opened: list[str], reused: list[str]
) -> None:
    normalized = validate_run(_group_c_run(**overrides))

    assert normalized["opened_memory_ids"] == opened
    assert normalized["reused_memory_ids"] == reused


def test_validate_run_reads_legacy_used_ids_as_opened_and_reused() -> None:
    run = _group_c_run(used_memory_ids=["mem-1", "mem-2"])
    del run["opened_memory_ids"], run["reused_memory_ids"]

    normalized = validate_run(run)

    assert normalized["opened_memory_ids"] == ["mem-1", "mem-2"]
    assert normalized["reused_memory_ids"] == ["mem-1", "mem-2"]


@pytest.mark.parametrize(
    ("overrides", "field", "message"),
    [
        ({"opened_memory_ids": "mem-1"}, "opened_memory_ids", "must be an array"),
        ({"reused_memory_ids": "mem-1"}, "reused_memory_ids", "must be an array"),
        (
            {"used_memory_ids": "mem-1"},
            "used_memory_ids",
            "must be an array",
        ),
        (
            {"opened_memory_ids": ["mem-1", "mem-1"]},
            "opened_memory_ids",
            "must not contain duplicates",
        ),
        (
            {
                "opened_memory_ids": ["mem-1", "mem-2"],
                "reused_memory_ids": ["mem-1", "mem-1"],
            },
            "reused_memory_ids",
            "must not contain duplicates",
        ),
        (
            {
                "used_memory_ids": ["mem-1", "mem-1"],
                "opened_memory_ids": ["mem-1"],
                "reused_memory_ids": ["mem-1"],
            },
            "used_memory_ids",
            "must not contain duplicates",
        ),
        (
            {"opened_memory_ids": ["mem-1", "   "]},
            "opened_memory_ids item",
            "non-empty string",
        ),
        (
            {"opened_memory_ids": ["mem-1"], "reused_memory_ids": ["  "]},
            "reused_memory_ids item",
            "non-empty string",
        ),
        (
            {"opened_memory_ids": ["mem-1", 7]},
            "opened_memory_ids item",
            "non-empty string",
        ),
        (
            {"opened_memory_ids": ["mem-1", "mem-2"], "reused_memory_ids": ["mem-1", 7]},
            "reused_memory_ids item",
            "non-empty string",
        ),
        (
            {"used_memory_ids": ["   "], "opened_memory_ids": [], "reused_memory_ids": []},
            "used_memory_ids item",
            "non-empty string",
        ),
        (
            {"used_memory_ids": [None], "opened_memory_ids": [], "reused_memory_ids": []},
            "used_memory_ids item",
            "non-empty string",
        ),
    ],
)
def test_validate_run_rejects_malformed_memory_ids(
    overrides: dict[str, object], field: str, message: str
) -> None:
    with pytest.raises(ValueError) as error:
        validate_run(_group_c_run(**overrides))

    assert field in str(error.value)
    assert message in str(error.value)


@pytest.mark.parametrize("group", ["A", "B"])
@pytest.mark.parametrize(
    ("field", "invalid", "message"),
    [
        ("maintenance_seconds", 0.5, "maintenance_seconds must be 0"),
        ("stale_memory_misuses", 1, "stale_memory_misuses must be 0"),
    ],
)
def test_validate_run_rejects_nonzero_baseline_maintenance_and_stale_misuses(
    group: str, field: str, invalid: float, message: str
) -> None:
    zero_row = _synthetic_run(f"baseline-{group}", "task-1", group)
    assert validate_run(zero_row)[field] == 0

    invalid_row = _synthetic_run(f"baseline-{group}", "task-1", group, **{field: invalid})
    with pytest.raises(ValueError) as error:
        validate_run(invalid_row)
    assert group in str(error.value)
    assert field in str(error.value)
    assert message in str(error.value)


@pytest.mark.parametrize(
    ("field", "value"),
    [("maintenance_seconds", 4.0), ("stale_memory_misuses", 1)],
)
def test_validate_run_accepts_nonzero_c_group_maintenance_and_stale_misuses(
    field: str, value: float
) -> None:
    row = _synthetic_run("baseline-C", "task-1", "C", **{field: value})
    assert validate_run(row)[field] == value


@pytest.mark.parametrize("ending", ["", "\n", "\r\n"], ids=["no-lf", "lf", "crlf"])
def test_append_run_preserves_prefix_and_adds_one_lf_terminated_record(
    tmp_path: Path, ending: str
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"real-task"}]', encoding="utf-8")
    first = _synthetic_run("append-first", "real-task", "C")
    second = _synthetic_run("append-second", "real-task", "C", correctness=0.5)
    encoded_first = (json.dumps(first, ensure_ascii=False, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    prefix = encoded_first[:-1] + ending.encode("utf-8")

    results = tmp_path / "results.jsonl"
    results.write_bytes(prefix)

    append_run(results, tasks, second)

    raw = results.read_bytes()
    assert raw.startswith(prefix)
    assert raw.endswith(b"\n")
    assert not raw.endswith(b"\n\n")
    assert raw.count(b"\n") == len(raw.splitlines())
    lines = raw.decode("utf-8").splitlines()
    assert len(lines) == 2
    assert all(line.strip() for line in lines)
    assert [json.loads(line)["run_id"] for line in lines] == [
        "append-first",
        "append-second",
    ]
    assert load_runs(results) == [first, second]


@pytest.mark.parametrize("legacy_only", [True, False], ids=["legacy-only", "mixed"])
def test_append_run_persists_only_modern_memory_ids(
    tmp_path: Path, legacy_only: bool
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"memory-ids"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    run = _group_c_run(
        run_id="legacy-C" if legacy_only else "mixed-C",
        used_memory_ids=["a", "b"],
        opened_memory_ids=["a", "b", "opened-only"],
        reused_memory_ids=["a", "b"],
    )
    if legacy_only:
        del run["opened_memory_ids"], run["reused_memory_ids"]

    returned = append_run(results, tasks, run)

    # Read the stored record directly so compatibility handling cannot mask a legacy write.
    stored = json.loads(results.read_bytes())
    assert stored == returned
    assert "used_memory_ids" not in stored
    assert stored["opened_memory_ids"] == (
        ["a", "b"] if legacy_only else ["a", "b", "opened-only"]
    )
    assert stored["reused_memory_ids"] == ["a", "b"]


def test_append_run_rejects_conflicting_memory_ids_without_writing(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"memory-ids"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    append_run(results, tasks, _group_c_run(run_id="existing-C"))
    before = results.read_bytes()
    conflicting = _group_c_run(
        run_id="conflicting-C",
        opened_memory_ids=["a", "b"],
        reused_memory_ids=["a"],
        used_memory_ids=["b"],
    )

    with pytest.raises(ValueError, match="used_memory_ids must equal reused_memory_ids"):
        append_run(results, tasks, conflicting)

    assert results.read_bytes() == before



@pytest.mark.parametrize("contents", ["", "  \n\t\n   \n"], ids=["empty", "whitespace-only"])
def test_load_runs_rejects_empty_results(tmp_path: Path, contents: str) -> None:
    results = tmp_path / "results.jsonl"
    results.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError, match="results file contains no runs"):
        load_runs(results)


def test_load_runs_skips_whitespace_lines_and_keeps_order(tmp_path: Path) -> None:
    first = _synthetic_run("first-run", "task-1", "A", correctness=0.5)
    second = _synthetic_run("second-run", "task-2", "B", correctness=1.0)
    results = tmp_path / "results.jsonl"
    results.write_text(
        "  \n" + json.dumps(first) + "\n\t\n" + json.dumps(second) + "\n   \n",
        encoding="utf-8",
    )
    assert load_runs(results) == [first, second]


def test_load_runs_reports_physical_line_number_after_whitespace(tmp_path: Path) -> None:
    first = _synthetic_run("first-run", "task-1", "A")
    results = tmp_path / "results.jsonl"
    results.write_text(json.dumps(first) + "\n  \n[]\n", encoding="utf-8")
    with pytest.raises(ValueError) as error:
        load_runs(results)
    assert "line 3" in str(error.value)
    assert "run must be a JSON object" in str(error.value)



@pytest.mark.parametrize("group", ["A", "B", "C"])
def test_validate_run_accepts_exact_group_labels(group: str) -> None:
    row = _synthetic_run(f"group-{group}", "task-1", group)
    assert validate_run(row) == row


@pytest.mark.parametrize(
    "group",
    ["a", " C ", "D", "", None, 1, ["A"], {"label": "A"}],
)
def test_validate_run_rejects_non_exact_group_labels(group: object) -> None:
    row = _synthetic_run("group-invalid", "task-1", "A")
    row["group"] = group
    with pytest.raises(ValueError, match="group must be A, B, or C"):
        validate_run(row)


@pytest.mark.parametrize("existing_unit", ["tokens", "characters"])
@pytest.mark.parametrize("incoming_unit", ["tokens", "characters"])
def test_append_run_uniform_existing_context_unit_contract(
    tmp_path: Path,
    existing_unit: str,
    incoming_unit: str,
) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"real-task"}]', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    base = {
        "task_id": "real-task",
        "group": "C",
        "correctness": 1.0,
        "evidence_seconds": 1.0,
        "investigation_commands": 1,
        "context_units": 100,
        "stale_memory_misuses": 0,
        "maintenance_seconds": 0.0,
        "opened_memory_ids": [],
        "reused_memory_ids": [],
    }
    initial = base | {"run_id": "existing-1", "context_unit": existing_unit}
    raw = (json.dumps(initial, sort_keys=True) + "\n").encode("utf-8")
    results.write_bytes(raw)

    incoming = base | {"run_id": "incoming-1", "context_unit": incoming_unit}
    if incoming_unit != existing_unit:
        with pytest.raises(ValueError, match="context_unit must match existing runs"):
            append_run(results, tasks, incoming)
        assert results.read_bytes() == raw
    else:
        append_run(results, tasks, incoming)
        rows = load_runs(results)
        assert [row["run_id"] for row in rows] == ["existing-1", "incoming-1"]
        assert {row["context_unit"] for row in rows} == {existing_unit}


@pytest.mark.parametrize("cli", ["summarize", "record"])
@pytest.mark.parametrize("output_args", [[], ["--json"]])
@pytest.mark.parametrize(
    "case",
    ["task-json", "task-utf8", "results-utf8", "empty-tasks", "empty-bom-tasks",
     "unknown-task", "duplicate-task", "separated-duplicate-task",
     "non-array", "non-object", "missing-id", "blank-id"],
)
def test_evaluation_input_diagnostic(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], cli: str, output_args: list[str], case: str
) -> None:
    tasks = tmp_path / "custom-tasks.json"
    results = tmp_path / "results.jsonl"
    original = (json.dumps(_synthetic_run("existing", "one", "B")) + "\n").encode()
    if case == "task-json":
        tasks.write_text('[\n  {"id": "one"},\n  ?\n]', encoding="utf-8")
    elif case == "task-utf8":
        tasks.write_bytes(b'[{"id": "one\xff"}]')
    elif case == "non-array":
        tasks.write_bytes(b'{"id": "one"}')
    elif case == "non-object":
        tasks.write_bytes(b'[{"id": "one"}, null]')
    elif case == "missing-id":
        tasks.write_bytes(b'[{"id": "one"}, {}]')
    elif case == "blank-id":
        tasks.write_bytes(b'[{"id": "one"}, {"id": "   "}]')
    elif case == "empty-tasks":
        tasks.write_bytes(b"[]")
    elif case == "empty-bom-tasks":
        tasks.write_bytes(codecs.BOM_UTF8 + b"[]")
    elif case == "unknown-task":
        tasks.write_bytes(b'[{"id": "other"}]')
    elif case == "duplicate-task":
        tasks.write_bytes(b'[{"id": "one"}, {"id": "one"}]')
    elif case == "separated-duplicate-task":
        tasks.write_bytes(b'[{"id": "one"}, {"id": "ONE"}, {"id": "one"}]')
    else:
        tasks.write_bytes(b'[{"id": "one"}]')
        original = original.replace(b"existing", b"existing\xff")
    results.write_bytes(original)
    args = [str(results), "--tasks", str(tasks), *output_args]
    if cli == "record":
        status = record_main([
            *args, "--run-id", "new", "--task-id", "one", "--group", "A",
            "--correctness", "1", "--evidence-seconds", "1", "--investigation-commands", "1",
            "--context-units", "1", "--context-unit", "tokens",
            "--stale-memory-misuses", "0", "--maintenance-seconds", "0",
        ])
    else:
        status = main(args)

    captured = capsys.readouterr()
    assert status == 2
    assert captured.out == ""
    assert results.read_bytes() == original
    if case == "unknown-task":
        expected = "unknown task_id: one" if cli == "record" else "unknown task ids: one"
        assert captured.err.strip() == f"error: {expected}"
        return
    failed_input = results if case == "results-utf8" else tasks
    assert failed_input.name in captured.err
    if case in ("duplicate-task", "separated-duplicate-task"):
        second = 2 if case == "duplicate-task" else 3
        assert f"duplicate task id: one (positions 1 and {second})" in captured.err
    elif case == "non-array":
        assert "tasks file must contain a JSON array" in captured.err
    elif case == "non-object":
        assert "task 2 must be a JSON object" in captured.err
    elif case in ("missing-id", "blank-id"):
        assert "task 2: id must be a non-empty string" in captured.err
    elif case in ("empty-tasks", "empty-bom-tasks"):
        assert "tasks file contains an empty list" in captured.err
    elif case == "task-json":
        assert "line 3 column 3" in captured.err
        assert "Expecting value" in captured.err
    else:
        assert "invalid start byte" in captured.err


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_summary_custom_task_encoding(tmp_path: Path, encoding: str) -> None:
    task_id = "task-\ufeffone"
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps([{"id": task_id}], ensure_ascii=False), encoding=encoding)
    rows = [
        _synthetic_run(group, task_id, group, evidence_seconds=40, investigation_commands=8)
        for group in ("A", "B")
    ]
    rows.append(_synthetic_run("C", task_id, "C", evidence_seconds=20, investigation_commands=4))
    results = tmp_path / "results.jsonl"
    results.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    assert main([str(results), "--tasks", str(tasks)]) == 0


@pytest.mark.parametrize(
    ("case", "ok"),
    [
        ("plain", True),
        ("single-bom", True),
        ("double-bom", False),
        ("malformed-json", False),
        ("invalid-utf8", False),
        ("duplicate-id", False),
    ],
)
def test_recorder_custom_task_encoding(tmp_path: Path, case: str, ok: bool) -> None:
    task_id = "task-\ufeffone"
    tasks = tmp_path / "tasks.json"
    entry = {"id": task_id}
    payload = json.dumps([entry], ensure_ascii=False).encode("utf-8")
    contents = {
        "plain": payload,
        "single-bom": codecs.BOM_UTF8 + payload,
        "double-bom": codecs.BOM_UTF8 * 2 + payload,
        "malformed-json": payload[:-1],
        "invalid-utf8": payload.replace(b"task", b"\xff"),
        "duplicate-id": json.dumps([entry, entry]).encode("utf-8"),
    }
    tasks.write_bytes(contents[case])
    results = tmp_path / "results.jsonl"
    original = (json.dumps(_synthetic_run("existing", task_id, "B")) + "\n").encode("utf-8")
    results.write_bytes(original)
    status = record_main([
        str(results), "--tasks", str(tasks), "--run-id", "new", "--task-id", task_id,
        "--group", "A", "--correctness", "1", "--evidence-seconds", "1",
        "--investigation-commands", "1", "--context-units", "1", "--context-unit", "tokens",
        "--stale-memory-misuses", "0", "--maintenance-seconds", "0",
    ])
    if ok:
        assert status == 0
        assert [row["task_id"] for row in load_runs(results)] == [task_id, task_id]
    else:
        assert status == 2
        assert results.read_bytes() == original


@pytest.mark.parametrize(
    ("units", "expected"),
    [
        (("tokens", "tokens", "chars"), "tokens at position 1, chars at position 3"),
        (("chars", "chars", "tokens"), "chars at position 1, tokens at position 3"),
    ],
)
def test_summarize_names_the_conflicting_context_units_and_positions(
    units: tuple[str, str, str], expected: str
) -> None:
    runs = load_runs(ROOT / "evals" / "example-results.jsonl")
    for run, unit in zip(runs, units, strict=False):
        run["context_unit"] = unit

    with pytest.raises(ValueError) as error:
        summarize(runs, load_task_ids(ROOT / "evals" / "tasks.json"))

    assert str(error.value) == f"all runs must use the same context_unit: {expected}"


def test_summarize_accepts_one_context_unit() -> None:
    report = summarize(
        load_runs(ROOT / "evals" / "example-results.jsonl"),
        load_task_ids(ROOT / "evals" / "tasks.json"),
    )

    assert report["passes"] is True


@pytest.mark.parametrize(
    ("units", "expected"),
    [
        (("tokens", "tokens", "chars"), "tokens at position 1, chars at position 3"),
        (("chars", "chars", "tokens"), "chars at position 1, tokens at position 3"),
    ],
)
def test_cli_counts_positions_in_records_not_physical_lines(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    units: tuple[str, str, str],
    expected: str,
) -> None:
    runs = load_runs(ROOT / "evals" / "example-results.jsonl")
    for run, unit in zip(runs, units, strict=False):
        run["context_unit"] = unit
    # A blank line and trailing spaces must not move the positions, which count records.
    lines = [json.dumps(run) + "\n   \n" for run in runs]
    results = tmp_path / "results.jsonl"
    results.write_text("".join(lines), encoding="utf-8")
    tasks = tmp_path / "tasks.json"
    tasks.write_text((ROOT / "evals" / "tasks.json").read_text(encoding="utf-8"), encoding="utf-8")

    assert main([str(results), "--tasks", str(tasks)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"error: all runs must use the same context_unit: {expected}\n"
