from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any


GROUPS = ("A", "B", "C")
REQUIRED = {
    "run_id",
    "task_id",
    "group",
    "correctness",
    "evidence_seconds",
    "investigation_commands",
    "context_units",
    "context_unit",
    "stale_memory_misuses",
    "maintenance_seconds",
}
OPTIONAL = {
    "notes",
    # `used_memory_ids` is the v0.1 fixture field. New runs distinguish bodies
    # opened from memories that materially changed the outcome.
    "used_memory_ids",
    "opened_memory_ids",
    "reused_memory_ids",
}
ALLOWED = REQUIRED | OPTIONAL


def _require_non_empty_string(value: Any, field: str, location: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{location}: {field} must be a non-empty string")


def _finite_float(value: int | float, field: str, location: str) -> float:
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{location}: {field} must be finite") from exc
    if not math.isfinite(number):
        raise ValueError(f"{location}: {field} must be finite")
    return number


def _require_number(
    value: Any,
    field: str,
    location: str,
    *,
    minimum: float,
    maximum: float | None = None,
) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{location}: {field} must be a number")
    number = _finite_float(value, field, location)
    if number < minimum or (maximum is not None and number > maximum):
        bounds = (
            f"between {minimum:g} and {maximum:g}"
            if maximum is not None
            else f">= {minimum:g}"
        )
        raise ValueError(f"{location}: {field} must be {bounds}")


def _require_non_negative_integer(value: Any, field: str, location: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{location}: {field} must be a non-negative integer")


def _memory_ids(value: Any, field: str, location: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{location}: {field} must be an array")
    for item in value:
        _require_non_empty_string(item, f"{field} item", location)
    if len(set(value)) != len(value):
        raise ValueError(f"{location}: {field} must not contain duplicates")
    return list(value)


def validate_run(value: Any, *, location: str = "run") -> dict[str, Any]:
    """Strictly validate and normalize one run without third-party packages."""

    if not isinstance(value, dict):
        raise ValueError(f"{location}: run must be a JSON object")
    missing = REQUIRED - value.keys()
    if missing:
        raise ValueError(f"{location}: missing {', '.join(sorted(missing))}")
    unknown = value.keys() - ALLOWED
    if unknown:
        raise ValueError(f"{location}: unknown {', '.join(sorted(unknown))}")

    normalized = dict(value)
    for field in ("run_id", "task_id", "context_unit"):
        _require_non_empty_string(normalized[field], field, location)
    if normalized["group"] not in GROUPS:
        raise ValueError(f"{location}: group must be A, B, or C")
    _require_number(
        normalized["correctness"],
        "correctness",
        location,
        minimum=0,
        maximum=1,
    )
    for field in ("evidence_seconds", "maintenance_seconds"):
        _require_number(normalized[field], field, location, minimum=0)
    for field in ("investigation_commands", "context_units"):
        _require_non_negative_integer(normalized[field], field, location)
        _finite_float(normalized[field], field, location)
    _require_non_negative_integer(
        normalized["stale_memory_misuses"], "stale_memory_misuses", location
    )
    if "notes" in normalized and not isinstance(normalized["notes"], str):
        raise ValueError(f"{location}: notes must be a string")

    has_new_memory_fields = bool(
        {"opened_memory_ids", "reused_memory_ids"} & normalized.keys()
    )
    if has_new_memory_fields:
        missing_memory_fields = {
            "opened_memory_ids",
            "reused_memory_ids",
        } - normalized.keys()
        if missing_memory_fields:
            raise ValueError(
                f"{location}: missing {', '.join(sorted(missing_memory_fields))}"
            )
        opened = _memory_ids(
            normalized["opened_memory_ids"], "opened_memory_ids", location
        )
        reused = _memory_ids(
            normalized["reused_memory_ids"], "reused_memory_ids", location
        )
    elif "used_memory_ids" in normalized:
        # Preserve v0.1 example/results compatibility. Those runs did not
        # distinguish opening from material reuse, so the old field means both.
        reused = _memory_ids(
            normalized["used_memory_ids"], "used_memory_ids", location
        )
        opened = list(reused)
    else:
        raise ValueError(f"{location}: missing opened_memory_ids, reused_memory_ids")
    if "used_memory_ids" in normalized:
        used = _memory_ids(normalized["used_memory_ids"], "used_memory_ids", location)
        if has_new_memory_fields and used != reused:
            raise ValueError(f"{location}: used_memory_ids must equal reused_memory_ids")
    if not set(reused).issubset(opened):
        raise ValueError(
            f"{location}: reused_memory_ids must be a subset of opened_memory_ids"
        )
    normalized["opened_memory_ids"] = opened
    normalized["reused_memory_ids"] = reused

    if normalized["group"] in ("A", "B"):
        if opened or reused:
            raise ValueError(
                f"{location}: group {normalized['group']} cannot use MemoBox ids"
            )
        if normalized["maintenance_seconds"] != 0:
            raise ValueError(
                f"{location}: group {normalized['group']} maintenance_seconds must be 0"
            )
        if normalized["stale_memory_misuses"] != 0:
            raise ValueError(
                f"{location}: group {normalized['group']} stale_memory_misuses must be 0"
            )
    return normalized


def _read_input(path: Path, *, encoding: str) -> str:
    try:
        return path.read_text(encoding=encoding)
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def load_runs_with_lines(path: Path) -> tuple[list[dict[str, Any]], list[int]]:
    """The runs, and the physical JSONL line each one was read from. Blank lines count."""

    runs: list[dict[str, Any]] = []
    lines: list[int] = []
    for line_number, line in enumerate(_read_input(path, encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        value = json.loads(line)
        runs.append(validate_run(value, location=f"line {line_number}"))
        lines.append(line_number)
    if not runs:
        raise ValueError("results file contains no runs")
    return runs, lines


def load_runs(path: Path) -> list[dict[str, Any]]:
    return load_runs_with_lines(path)[0]


def median(rows: list[dict[str, Any]], key: str) -> float:
    return float(statistics.median(float(row[key]) for row in rows))


def _median_seconds(rows: list[dict[str, Any]], key: str) -> Decimal:
    # Keep decimal durations through averaging and subtraction at the 25% and 20% cutoffs.
    return statistics.median(Decimal(str(row[key])) for row in rows)


def load_task_ids(path: Path) -> set[str]:
    try:
        values = json.loads(_read_input(path, encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise json.JSONDecodeError(f"{path}: {exc.msg}", exc.doc, exc.pos) from exc
    if not isinstance(values, list):
        raise ValueError(f"{path}: tasks file must contain a JSON array")
    if not values:
        raise ValueError(f"{path}: tasks file contains an empty list")
    positions: dict[str, int] = {}
    for index, value in enumerate(values, 1):
        if not isinstance(value, dict):
            raise ValueError(f"{path}: task {index} must be a JSON object")
        task_id = value.get("id")
        _require_non_empty_string(task_id, "id", f"{path}: task {index}")
        if task_id in positions:
            raise ValueError(
                f"{path}: duplicate task id: {task_id} "
                f"(positions {positions[task_id]} and {index})"
            )
        positions[task_id] = index
    return set(positions)


def _format_task_ids(task_ids: set[str]) -> str:
    def display(task_id: str) -> str:
        if (
            task_id != task_id.strip()
            or not task_id.isprintable()
            or any(char in task_id for char in ",\"'\\")
        ):
            return repr(task_id)
        return task_id

    return ", ".join(display(task_id) for task_id in sorted(task_ids))


def summarize(
    runs: list[dict[str, Any]],
    expected_task_ids: set[str],
    lines: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Summarize valid runs. ``lines`` are the physical JSONL lines they came from."""
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_task: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    # Each run id with the physical line it came from, or its record position when the
    # caller has no lines to give.
    run_ids: dict[str, int] = {}
    # The first run of each unit, by its position among the valid records.
    context_units: dict[str, int] = {}
    for index, raw_run in enumerate(runs, 1):
        run = validate_run(raw_run, location=f"run {index}")
        line = lines[index - 1] if lines is not None else index
        if run["run_id"] in run_ids:
            first = run_ids[run["run_id"]]
            raise ValueError(f"duplicate run_id: {run['run_id']} (lines {first} and {line})")
        run_ids[run["run_id"]] = line
        context_units.setdefault(str(run["context_unit"]), index)
        by_group[run["group"]].append(run)
        by_task[run["task_id"]][run["group"]].append(run)

    observed_task_ids = set(by_task)
    unknown_tasks = observed_task_ids - expected_task_ids
    missing_tasks = expected_task_ids - observed_task_ids
    if unknown_tasks:
        raise ValueError(f"unknown task ids: {_format_task_ids(unknown_tasks)}")
    if missing_tasks:
        raise ValueError(f"missing task ids: {_format_task_ids(missing_tasks)}")
    if len(context_units) != 1:
        units = ", ".join(
            f"{unit} at position {position}"
            for unit, position in context_units.items()
        )
        raise ValueError(f"all runs must use the same context_unit: {units}")
    for task_id, task_groups in sorted(by_task.items()):
        counts = {group: len(task_groups[group]) for group in GROUPS}
        if not all(counts.values()) or len(set(counts.values())) != 1:
            raise ValueError(
                f"task {task_id!r} must have equal paired A/B/C runs; got {counts}"
            )

    missing_groups = [group for group in GROUPS if not by_group[group]]
    if missing_groups:
        raise ValueError(f"missing groups: {', '.join(missing_groups)}")

    evidence = {g: _median_seconds(by_group[g], "evidence_seconds") for g in GROUPS}
    maintenance = {g: _median_seconds(by_group[g], "maintenance_seconds") for g in GROUPS}
    # Compare decimal scores exactly, converting to floats only for the report.
    correctness = {
        g: statistics.mean(Fraction(str(row["correctness"])) for row in by_group[g])
        for g in GROUPS
    }
    metrics: dict[str, dict[str, Any]] = {}
    for group in GROUPS:
        rows = by_group[group]
        metrics[group] = {
            "runs": len(rows),
            "mean_correctness": float(correctness[group]),
            "median_evidence_seconds": float(evidence[group]),
            "median_investigation_commands": median(rows, "investigation_commands"),
            "median_context_units": median(rows, "context_units"),
            "stale_memory_misuses": sum(int(row["stale_memory_misuses"]) for row in rows),
            "median_maintenance_seconds": float(maintenance[group]),
            "opened_rate": sum(bool(row["opened_memory_ids"]) for row in rows) / len(rows),
            "reuse_rate": sum(bool(row["reused_memory_ids"]) for row in rows) / len(rows),
        }

    best_time = min(evidence["A"], evidence["B"])
    best_commands = min(
        metrics["A"]["median_investigation_commands"],
        metrics["B"]["median_investigation_commands"],
    )
    correctness_delta = correctness["C"] - max(correctness["A"], correctness["B"])
    c_metrics = metrics["C"]
    saved_seconds = max(Decimal(0), best_time - evidence["C"])
    time_reduction = saved_seconds / best_time * 100 if best_time else Decimal(0)
    command_reduction = (
        (best_commands - c_metrics["median_investigation_commands"]) / best_commands * 100
        if best_commands
        else 0.0
    )
    maintenance_ratio = maintenance["C"] / saved_seconds * 100 if saved_seconds else None
    checks = {
        "evidence_time_reduction_at_least_25pct": time_reduction >= 25,
        "investigation_command_reduction_at_least_30pct": command_reduction >= 30,
        "correctness_no_regression": correctness_delta >= 0,
        "zero_stale_memory_misuse": c_metrics["stale_memory_misuses"] == 0,
        "maintenance_below_20pct_of_saved_time": maintenance_ratio is not None and maintenance_ratio < 20,
    }
    return {
        "groups": metrics,
        "comparison": {
            "evidence_time_reduction_pct": float(time_reduction),
            "investigation_command_reduction_pct": command_reduction,
            "correctness_delta": float(correctness_delta),
            "maintenance_pct_of_saved_time": (
                float(maintenance_ratio) if maintenance_ratio is not None else None
            ),
        },
        "checks": checks,
        "passes": all(checks.values()),
    }


def _format_usage_rate(rate: float) -> str:
    rounded = f"{rate:.0%}"
    if 0 < rate < 1:
        if rounded == "0%":
            return "<1%"
        if rounded == "100%":
            return ">99%"
    return rounded


def render_text(report: dict[str, Any], context_unit: str | None = None) -> str:
    lines = []
    for group in GROUPS:
        item = report["groups"][group]
        context_part = (
            f"context={item['median_context_units']:.1f} {context_unit} "
            if context_unit is not None
            else ""
        )
        lines.append(
            f"{group}: runs={item['runs']} correctness={item['mean_correctness']:.2f} "
            f"evidence={item['median_evidence_seconds']:.1f}s "
            f"commands={item['median_investigation_commands']:.1f} "
            f"{context_part}"
            f"opened={_format_usage_rate(item['opened_rate'])} "
            f"reuse={_format_usage_rate(item['reuse_rate'])}"
        )
    comparison = report["comparison"]
    # Report floats can round onto a cutoff from either side.
    checks = report["checks"]
    ratio = comparison["maintenance_pct_of_saved_time"]
    if ratio is None:
        maintenance = "N/A"
    else:
        maintenance = f"{ratio:.1f}%"
        if maintenance == "20.0%":
            relation = "<20%" if checks["maintenance_below_20pct_of_saved_time"] else ">=20%"
            maintenance = f"{ratio:.2f}% ({relation})"
    evidence_reduction = comparison["evidence_time_reduction_pct"]
    evidence = f"{evidence_reduction:.1f}%"
    if evidence == "25.0%":
        relation = ">=25%" if checks["evidence_time_reduction_at_least_25pct"] else "<25%"
        evidence = f"{evidence_reduction:.2f}% ({relation})"
    command_reduction = comparison["investigation_command_reduction_pct"]
    command_direction = "more" if command_reduction < 0 else "fewer"
    command_share = f"{abs(command_reduction):.1f}%"
    # The check compares the raw value with 30%, so a reduction that prints as
    # 30.0% has to say which side of the threshold it is on.
    if command_direction == "fewer" and command_share == "30.0%":
        relation = ">=30%" if command_reduction >= 30 else "<30%"
        command_share = f"{abs(command_reduction):.2f}% ({relation})"
    lines.append(
        "C vs best A/B: "
        f"evidence={evidence} faster, "
        f"commands={command_share} {command_direction}, "
        f"correctness_delta={comparison['correctness_delta']:+.2f}, "
        f"maintenance={maintenance} of saved time"
    )
    for name, passed in checks.items():
        detail = (
            f" (group C stale_memory_misuses={report['groups']['C']['stale_memory_misuses']})"
            if name == "zero_stale_memory_misuse"
            else ""
        )
        lines.append(f"{'PASS' if passed else 'FAIL'} {name}{detail}")
    lines.append(f"OVERALL {'PASS' if report['passes'] else 'FAIL'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarize MemoBox A/B/C dogfood results.")
    parser.add_argument("results", type=Path)
    parser.add_argument(
        "--tasks",
        type=Path,
        default=Path(__file__).with_name("tasks.json"),
        help="Task fixture file; every task must have equal paired A/B/C runs.",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        runs, lines = load_runs_with_lines(args.results)
        report = summarize(runs, load_task_ids(args.tasks), lines=lines)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        context_unit = runs[0]["context_unit"]
        print(render_text(report, context_unit=context_unit))
    return 0 if report["passes"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
