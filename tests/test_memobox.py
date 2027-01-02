from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from memobox.cli import build_parser, main
from memobox.models import Artifact, MemoryMail, SourceRef
from memobox.store import JsonMemoBoxStore, MemoBoxStoreError


def make_mail(number: int, **overrides: object) -> MemoryMail:
    data = {
        "id": f"task-{number}",
        "subject": f"Task {number} memory routing",
        "summary": f"Summary for record {number} about MemoBox index storage surface.",
        "project": "model-memory",
        "workspace": "/workspace/model-memory",
        "team": "platform",
        "role": "model",
        "tags": ["memory", "memobox", f"task-{number}"],
        "participants": ["user", "model"],
        "importance": "normal",
        "status": "inbox",
        "confidence": 0.9,
        "context": f"Long body for task {number}; directory listings must not include this text.",
        "decisions": [f"Decision {number}"],
        "next_actions": [f"Next action {number}"],
    }
    data.update(overrides)
    return MemoryMail(**data)


def test_ten_tasks_create_one_mail_each_and_keep_index_light(tmp_path: Path) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    for index in range(10):
        raw_trace = [{"event": "finished", "task": index}] if index == 3 else None
        store.add_mail(make_mail(index), raw_trace=raw_trace)

    entries = store.list_index()
    assert len(entries) == 10
    assert len(list((tmp_path / "memobox" / "mails").glob("*.json"))) == 10
    assert len(list((tmp_path / "memobox" / "traces").glob("*.jsonl"))) == 1

    index_payload = (tmp_path / "memobox" / "index.json").read_text(encoding="utf-8")
    assert "Long body" not in index_payload
    assert "Decision" not in index_payload
    assert "raw_trace" not in index_payload


def test_open_mail_and_raw_trace_are_explicit(tmp_path: Path) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1), raw_trace=[{"turn": 1, "message": "raw"}])

    mail = store.open_mail("task-1")
    assert mail.context.startswith("Long body")
    assert store.open_raw_trace("task-1") == [{"message": "raw", "turn": 1}]
    assert store.open_raw_trace("missing") == []


@pytest.mark.parametrize("status", ["inbox", "pinned", "archived", "stale", "needs_review"])
@pytest.mark.parametrize("as_json", [False, True])
def test_cli_status_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], status: str, as_json: bool
) -> None:
    store = JsonMemoBoxStore(tmp_path)
    mail = make_mail(1, status="pinned" if status == "inbox" else "inbox")
    store.add_mail(mail)
    args = ["--store", str(tmp_path), "status", mail.id, status]
    if as_json:
        args.append("--json")

    assert main(args) == 0
    output = capsys.readouterr().out
    entry = store.get_index_entry(mail.id)
    assert entry.status == store.open_mail(mail.id).status == status
    if as_json:
        assert json.loads(output) == entry.to_dict()
        assert mail.context not in output
        assert mail.decisions[0] not in output
    else:
        assert output == f"{mail.id}\t{status}\n"


def test_status_update_persists_to_index_and_body(tmp_path: Path) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1))

    updated = store.update_status("task-1", "needs_review")
    assert updated.status == "needs_review"
    assert store.get_index_entry("task-1").status == "needs_review"
    assert store.open_mail("task-1").status == "needs_review"

    with pytest.raises(ValueError):
        store.update_status("task-1", "unknown")  # type: ignore[arg-type]


def test_corrupt_index_raises_useful_error(tmp_path: Path) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.initialize()
    store.index_path.write_text('{"not": "a list"}', encoding="utf-8")

    with pytest.raises(MemoBoxStoreError, match="Index must be a JSON array"):
        store.list_index()


@pytest.mark.parametrize("option, syntax", [("--artifact", "KIND:URI"), ("--source-ref", "KIND:REF")])
@pytest.mark.parametrize("value", ["missing", ":notes.md", "  :notes.md", "file:", "thread:  "])
def test_cli_write_rejects_incomplete_references_before_saving(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], option: str, syntax: str, value: str
) -> None:
    root = tmp_path / "memobox"
    args = ["--store", str(root), "write", "--subject", "Notes", "--summary", "Test"]
    assert main([*args, option, "file:valid.md", option, value]) == 1
    assert syntax in capsys.readouterr().err
    assert not list((root / "mails").glob("*.json"))
    assert JsonMemoBoxStore(root).list_index() == []


def test_cli_write_preserves_reference_targets_after_first_colon(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "memobox"
    args = ["--store", str(root), "write", "--subject", "Notes", "--summary", "Test"]
    assert main([
        *args,
        "--artifact", "file:notes.md",
        "--artifact", "url:https://example.org:8443/run:42",
        "--source-ref", "thread:project:task:2",
        "--source-ref", r"file:C:\work folder\notes.md",
    ]) == 0
    mail = JsonMemoBoxStore(root).open_mail(capsys.readouterr().out.strip())
    assert [(item.kind, item.uri) for item in mail.artifacts] == [
        ("file", "notes.md"),
        ("url", "https://example.org:8443/run:42"),
    ]
    assert [(item.kind, item.ref) for item in mail.source_refs] == [
        ("thread", "project:task:2"),
        ("file", r"C:\work folder\notes.md"),
    ]


def test_cli_write_then_file_protocol_round_trip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store_dir = tmp_path / "memobox"
    raw_file = tmp_path / "raw.jsonl"
    raw_file.write_text('{"event":"done"}\n', encoding="utf-8")

    assert main(["--store", str(store_dir), "init"]) == 0
    capsys.readouterr()

    assert (
        main(
            [
                "--store",
                str(store_dir),
                "write",
                "--subject",
                "Agent memobox system",
                "--summary",
                "Index-first model-readable memory storage.",
                "--project",
                "model-memory",
                "--team",
                "platform",
                "--role",
                "model",
                "--tags",
                "memory,memobox",
                "--body",
                "Expandable details live here.",
                "--decision",
                "Use task-level memory mails.",
                "--raw-trace-file",
                str(raw_file),
            ]
        )
        == 0
    )
    mail_id = capsys.readouterr().out.strip()

    index_payload = json.loads((store_dir / "index.json").read_text(encoding="utf-8"))
    index_entry = index_payload[0]
    assert index_entry["id"] == mail_id
    assert "context" not in index_entry
    assert "decisions" not in index_entry
    assert "raw_trace" not in index_entry

    mail_payload = json.loads((store_dir / "mails" / f"{mail_id}.json").read_text(encoding="utf-8"))
    assert mail_payload["context"] == "Expandable details live here."
    assert mail_payload["decisions"] == ["Use task-level memory mails."]
    assert "raw_trace" not in mail_payload

    trace_lines = (store_dir / "traces" / f"{mail_id}.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in trace_lines] == [{"event": "done"}]

    assert main(["--store", str(store_dir), "status", mail_id, "archived"]) == 0
    capsys.readouterr()
    archived_index_payload = json.loads((store_dir / "index.json").read_text(encoding="utf-8"))
    assert archived_index_payload[0]["status"] == "archived"
    archived_read_payload = json.loads((store_dir / "mails" / f"{mail_id}.json").read_text(encoding="utf-8"))
    assert archived_read_payload["status"] == "archived"


def test_search_command_is_removed() -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["search", "memobox"])
    assert exc_info.value.code == 2


def test_public_help_hides_legacy_commands() -> None:
    help_text = build_parser().format_help()
    assert "{init,write,status,promote,curate,verify,rebuild-index}" in help_text
    assert "Write one Memory Mail record." in help_text
    assert "Maintenance: verify file-protocol integrity" in help_text
    assert "Maintenance: rebuild the derived index" in help_text
    assert "Read memory directly with Bash" in help_text
    assert "memobox index" not in help_text
    assert "memobox read" not in help_text
    assert "memobox trace" not in help_text
    assert " add " not in help_text
    assert "==SUPPRESS==" not in help_text
    assert "recall" not in help_text
    assert "remember" not in help_text


def test_reading_commands_and_legacy_aliases_are_removed() -> None:
    removed_commands = [
        ["index"],
        ["read", "task-1"],
        ["trace", "task-1"],
        ["add", "--subject", "Legacy", "--summary", "Legacy"],
        ["inbox"],
        ["map"],
        ["show", "task-1"],
        ["raw", "task-1"],
        ["recall", "storage"],
        ["remember", "--subject", "Legacy", "--summary", "Legacy", "--project", "memobox"],
    ]
    for command in removed_commands:
        with pytest.raises(SystemExit) as exc_info:
            main(command)
        assert exc_info.value.code == 2


def test_file_protocol_lists_directory_without_judging_relevance(tmp_path: Path) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, subject="Project README polish", project="memobox"))
    store.add_mail(make_mail(2, subject="Archived deploy note", project="memobox", status="archived"))

    entries = json.loads(store.index_path.read_text(encoding="utf-8"))
    assert {entry["id"] for entry in entries} == {"task-1", "task-2"}
    assert all("score" not in entry for entry in entries)
    assert all("matched_terms" not in entry for entry in entries)
    assert all("context" not in entry for entry in entries)
    assert all("decisions" not in entry for entry in entries)


@pytest.mark.parametrize(
    ("ids", "expected_order", "expected_notes"),
    [
        (["task-1", "task-2", "task-1"], ["task-1", "task-2"], ["origin-A", "origin-B"]),
        (["task-2", "task-1", "task-2"], ["task-2", "task-1"], ["origin-B", "origin-A"]),
    ],
    ids=["A-B-A", "B-A-B"],
)
def test_curate_merge_preserves_distinct_notes_for_shared_source_ref(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    ids: list[str],
    expected_order: list[str],
    expected_notes: list[str],
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(
        make_mail(
            1,
            subject="Source A",
            source_refs=[SourceRef(kind="note", ref="shared", note="origin-A")],
        )
    )
    store.add_mail(
        make_mail(
            2,
            subject="Source B",
            source_refs=[SourceRef(kind="note", ref="shared", note="origin-B")],
        )
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("memobox.cli.JsonMemoBoxStore", lambda *_a, **_kw: store)
        assert (
            main(
                [
                    "--store",
                    str(store.root),
                    "curate",
                    "merge",
                    *ids,
                    "--subject",
                    "Merged shared ref",
                    "--summary",
                    "Distinct notes preserved.",
                    "--no-archive-sources",
                    "--json",
                ]
            )
            == 0
        )

    payload = json.loads(capsys.readouterr().out)
    assert payload["source_ids"] == expected_order
    assert payload["archived_sources"] is False
    expected_refs = [
        ("note", "shared", expected_notes[0]),
        ("note", "shared", expected_notes[1]),
        *[("memobox", mail_id, "merged source") for mail_id in expected_order],
    ]
    merged = store.open_mail(payload["merged_id"])
    assert [(r.kind, r.ref, r.note) for r in merged.source_refs] == expected_refs
    reopened = JsonMemoBoxStore(store.root).open_mail(payload["merged_id"])
    assert [(r.kind, r.ref, r.note) for r in reopened.source_refs] == expected_refs


@pytest.mark.parametrize(
    "setting, override, expected",
    [
        (None, False, ".memobox-global"),
        ("", False, ".memobox-global"),
        ("custom", False, "custom"),
        ("custom", True, "explicit"),
    ],
)
def test_promote_global_store_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    setting: str | None, override: bool, expected: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    if setting is None:
        monkeypatch.delenv("MEMOBOX_GLOBAL_STORE", raising=False)
    else:
        monkeypatch.setenv("MEMOBOX_GLOBAL_STORE", setting)
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1))
    args = ["--store", str(store.root), "promote", "task-1", "--json"]
    if override:
        args.extend(["--global-store", "explicit"])

    assert main(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["global_store"] == str((tmp_path / expected).resolve())


def test_promote_copies_project_memory_to_global_store(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project_store = JsonMemoBoxStore(tmp_path / "project")
    global_store_dir = tmp_path / "global"
    project_store.add_mail(make_mail(0))
    project_store.add_mail(
        make_mail(
            1,
            supersedes=["task-0"],
            last_verified_at="2026-07-10T17:30:00+08:00",
            valid_until="2026-10-10",
        ),
        raw_trace=[{"event": "evidence"}],
    )

    assert (
        main(
            [
                "--store",
                str(project_store.root),
                "promote",
                "task-1",
                "--global-store",
                str(global_store_dir),
                "--with-raw",
                "--archive-source",
                "--json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    global_store = JsonMemoBoxStore(global_store_dir)
    promoted = global_store.open_mail(payload["promoted_id"])
    assert promoted.project == "global"
    assert "promoted" in promoted.tags
    assert promoted.source_refs[-1].ref == f"{project_store.root.resolve()}:task-1"
    assert payload["project_store"] == str(project_store.root.resolve())
    assert payload["global_store"] == str(global_store_dir.resolve())
    assert promoted.supersedes == []
    assert promoted.last_verified_at == "2026-07-10T17:30:00+08:00"
    assert promoted.valid_until == "2026-10-10"
    assert global_store.open_raw_trace(promoted.id) == [{"event": "evidence"}]
    assert project_store.open_mail("task-1").status == "archived"


@pytest.mark.parametrize("with_raw", [False, True])
@pytest.mark.parametrize("archive_source", [False, True])
def test_promote_options_are_independent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    with_raw: bool,
    archive_source: bool,
) -> None:
    project_store = JsonMemoBoxStore(tmp_path / "project")
    global_store = JsonMemoBoxStore(tmp_path / "global")
    trace = [{"event": "evidence"}]
    project_store.add_mail(make_mail(1), raw_trace=trace)
    args = [
        "--store", str(project_store.root), "promote", "task-1",
        "--global-store", str(global_store.root), "--json",
    ]
    if with_raw:
        args.append("--with-raw")
    if archive_source:
        args.append("--archive-source")

    assert main(args) == 0
    payload = json.loads(capsys.readouterr().out)
    promoted = global_store.open_mail(payload["promoted_id"])
    assert promoted.status == "inbox"
    assert global_store.trace_path(promoted.id).exists() is with_raw
    assert global_store.open_raw_trace(promoted.id) == (trace if with_raw else [])
    assert project_store.open_raw_trace("task-1") == trace
    source = project_store.open_mail("task-1")
    assert source.status == ("archived" if archive_source else "inbox")
    assert payload["archived_source"] is (source.status == "archived")


def test_promote_rejects_invalid_raw_trace_without_partial_writes_or_archival(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project_store = JsonMemoBoxStore(tmp_path / "project")
    global_store = JsonMemoBoxStore(tmp_path / "global")
    project_store.add_mail(
        make_mail(1, subject="Bad trace source"),
        raw_trace=[{"event": "before-bad-line"}],
    )
    project_store.add_mail(
        make_mail(2, subject="Valid trace source"),
        raw_trace=[{"event": "valid-only"}],
    )
    project_store.trace_path("task-1").write_text(
        '{"event": "ok"}\n"not-an-object"\n',
        encoding="utf-8",
    )
    source_mail_before = project_store.mail_path("task-1").read_bytes()
    source_index_before = (project_store.root / "index.json").read_bytes()

    assert main([
        "--store", str(project_store.root),
        "promote", "task-1",
        "--global-store", str(global_store.root),
        "--with-raw",
        "--archive-source",
        "--json",
    ]) == 1
    assert "JSON object" in capsys.readouterr().err
    assert project_store.mail_path("task-1").read_bytes() == source_mail_before
    assert (project_store.root / "index.json").read_bytes() == source_index_before
    assert project_store.open_mail("task-1").status == "inbox"
    assert not list((global_store.root / "mails").glob("*.json"))
    assert not list((global_store.root / "traces").glob("*.jsonl"))

    assert main([
        "--store", str(project_store.root),
        "promote", "task-1",
        "--global-store", str(global_store.root),
        "--archive-source",
        "--json",
    ]) == 0
    without_raw = json.loads(capsys.readouterr().out)
    assert project_store.open_mail("task-1").status == "archived"
    assert not global_store.trace_path(without_raw["promoted_id"]).exists()
    assert global_store.open_mail(without_raw["promoted_id"]).subject == "Bad trace source"

    assert main([
        "--store", str(project_store.root),
        "promote", "task-2",
        "--global-store", str(global_store.root),
        "--with-raw",
        "--json",
    ]) == 0
    valid_raw = json.loads(capsys.readouterr().out)
    assert project_store.open_mail("task-2").status == "inbox"
    assert global_store.open_raw_trace(valid_raw["promoted_id"]) == [{"event": "valid-only"}]


def test_curate_duplicates_and_merge(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, subject="Duplicate memory", tags=["one"], decisions=["A"]))
    store.add_mail(make_mail(2, subject="Duplicate memory", tags=["two"], decisions=["B"]))

    assert main(["--store", str(store.root), "curate", "duplicates", "--json"]) == 0
    duplicates = json.loads(capsys.readouterr().out)
    assert duplicates[0]["key"] == "model-memory:duplicate memory"
    assert {entry["id"] for entry in duplicates[0]["entries"]} == {"task-1", "task-2"}

    assert (
        main(
            [
                "--store",
                str(store.root),
                "curate",
                "merge",
                "task-1",
                "task-2",
                "--subject",
                "Merged duplicate memory",
                "--summary",
                "Merged duplicate task memory.",
                "--json",
            ]
        )
        == 0
    )
    merge_payload = json.loads(capsys.readouterr().out)
    merged = store.open_mail(merge_payload["merged_id"])
    assert "merged" in merged.tags
    assert merged.decisions == ["A", "B"]
    assert store.open_mail("task-1").status == "archived"
    assert store.open_mail("task-2").status == "archived"


@pytest.mark.parametrize(
    ("ids", "tags", "participants"),
    [
        (["task-1", "task-2"], ["shared", "extra", "one", "merged", "two"], ["Ari", "Bo", "Cy"]),
        (["task-2", "task-1"], ["shared", "extra", "two", "one", "merged"], ["Cy", "Bo", "Ari"]),
        (["task-1", "task-2", "task-1"], ["shared", "extra", "one", "merged", "two"], ["Ari", "Bo", "Cy"]),
    ],
)
def test_curate_merge_preserves_tag_and_participant_order(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    ids: list[str],
    tags: list[str],
    participants: list[str],
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, tags=["one", "merged", "shared"], participants=["Ari", "Bo"]))
    store.add_mail(make_mail(2, tags=["two", "shared"], participants=["Cy", "Bo"]))
    args = [
        "--store", str(store.root), "curate", "merge", *ids,
        "--subject", "Combined", "--summary", "Two related tasks", "--tags", "shared,extra,shared",
    ]

    assert main(args) == 0
    merged_id = capsys.readouterr().out.strip()
    for record in (store.open_mail(merged_id), store.get_index_entry(merged_id)):
        assert record.tags == tags
        assert record.participants == participants


@pytest.mark.parametrize(
    ("ids", "decisions", "actions", "risks"),
    [
        (["task-1", "task-2"], ["hold", "ship", "Ship"], ["review", "hold", "Review"], ["low", "hold", "LOW"]),
        (["task-2", "task-1"], ["Ship", "hold", "ship"], ["hold", "Review", "review"], ["LOW", "hold", "low"]),
    ],
)
def test_curate_merge_deduplicates_each_list_in_source_order(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    ids: list[str],
    decisions: list[str],
    actions: list[str],
    risks: list[str],
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(
        1, decisions=["hold", "ship", "hold"], next_actions=["review", "hold", "review"],
        risks=["low", "hold", "low"],
    ))
    store.add_mail(make_mail(
        2, decisions=["Ship", "hold"], next_actions=["hold", "Review"], risks=["LOW", "hold"],
    ))
    args = [
        "--store", str(store.root), "curate", "merge", *ids,
        "--subject", "Combined", "--summary", "Two related tasks",
    ]

    assert main(args) == 0
    merged = store.open_mail(capsys.readouterr().out.strip())
    assert merged.decisions == decisions
    assert merged.next_actions == actions
    assert merged.risks == risks


@pytest.mark.parametrize("deadline", [None, "2028-03-01", "2028-03-01T09:30:00+05:30"])
def test_curate_merge_review_deadline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], deadline: str | None
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, valid_until="2027-01-01"))
    store.add_mail(make_mail(2, valid_until="2027-02-01"))
    args = [
        "--store", str(store.root), "curate", "merge", "task-1", "task-2",
        "--subject", "Combined", "--summary", "Two related tasks", "--no-archive-sources",
    ]
    if deadline is not None:
        args.extend(["--valid-until", deadline])

    assert main(args) == 0
    merged_id = capsys.readouterr().out.strip()
    assert store.open_mail(merged_id).valid_until == deadline
    assert store.get_index_entry(merged_id).valid_until == deadline
    assert store.open_mail(merged_id).status == "inbox"
    assert store.open_mail("task-1").status == "inbox"
    assert store.open_mail("task-2").status == "inbox"


@pytest.mark.parametrize(
    ("ids", "options", "scope", "archive"),
    [
        (["task-1", "task-2", "task-1"], [], ("first", "desk", "blue"), True),
        (["task-2", "task-1", "task-2"], [], ("second", "lab", "red"), True),
        (["task-2", "task-1"], ["--project", "", "--workspace", "new", "--team", ""], ("", "new", ""), True),
        (["task-1", "task-2"], ["--no-archive-sources"], ("first", "desk", "blue"), False),
    ],
)
@pytest.mark.parametrize("confidence", [0.0, 0.4])
@pytest.mark.parametrize("role_options, role", [([], "memory-curator"), (["--role", "editor"], "editor")])
def test_curate_merge_preview_matches_commit_without_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    ids: list[str], options: list[str], scope: tuple[str, str, str], archive: bool,
    confidence: float, role_options: list[str], role: str,
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, project="first", workspace="desk", team="blue",
                             importance="critical", confidence=0.9))
    store.add_mail(make_mail(2, project="second", workspace="lab", team="red",
                             importance="low", confidence=confidence))
    before = {p: None if p.is_dir() else p.read_bytes() for p in store.root.rglob("*")}
    args = [
        "--store", str(store.root), "curate", "merge", *ids, "--subject", "Combined",
        "--summary", "Review", "--valid-until", "2028-03-01", "--json", *options, *role_options,
    ]

    def unexpected_write(*args: Any, **kwargs: Any) -> None:
        pytest.fail("A merge preview must not write to the store")

    with monkeypatch.context() as guard:
        guard.setattr(JsonMemoBoxStore, "add_mail", unexpected_write)
        guard.setattr(JsonMemoBoxStore, "update_status", unexpected_write)
        assert main([*args, "--dry-run"]) == 0
        preview = json.loads(capsys.readouterr().out)
        text_args = [arg for arg in args if arg != "--json"]
        assert main([*text_args, "--dry-run"]) == 0
        text_preview = capsys.readouterr().out

    assert preview == {
        "dry_run": True,
        "source_ids": ids[:2],
        "project": scope[0],
        "workspace": scope[1],
        "team": scope[2],
        "role": role,
        "valid_until": "2028-03-01",
        "importance": "critical",
        "confidence": confidence,
        "decision_count": 2,
        "next_action_count": 2,
        "risk_count": 0,
        "archive_ids": ids[:2] if archive else [],
    }
    assert f"role={role!r}" in text_preview.splitlines()
    assert f"importance='critical' confidence={confidence!r}" in text_preview.splitlines()
    assert {p: None if p.is_dir() else p.read_bytes() for p in store.root.rglob("*")} == before

    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["source_ids"] == preview["source_ids"]
    merged = store.open_mail(result["merged_id"])
    assert (merged.project, merged.workspace, merged.team) == scope
    assert merged.role == preview["role"]
    assert merged.valid_until == preview["valid_until"]
    assert merged.importance == preview["importance"]
    assert merged.confidence == preview["confidence"]
    archived = [i for i in result["source_ids"] if store.open_mail(i).status == "archived"]
    assert archived == preview["archive_ids"]


@pytest.mark.parametrize(
    ("ids", "expected"),
    [
        (["task-1", "task-2", "task-1"], (3, 2, 1)),
        (["task-2", "task-1"], (3, 2, 1)),
        (["task-1"], (2, 1, 1)),
        (["task-3"], (0, 0, 0)),
    ],
)
def test_curate_merge_preview_list_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], ids: list[str],
    expected: tuple[int, int, int],
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(
        1, decisions=["decision one", "decision two", "decision one"],
        next_actions=["action one", "action one"], risks=["risk one", "risk one"],
    ))
    store.add_mail(make_mail(
        2, decisions=["decision two", "decision three"],
        next_actions=["action one", "action two"], risks=["risk one"],
    ))
    store.add_mail(make_mail(3, decisions=[], next_actions=[], risks=[]))
    before = {p: None if p.is_dir() else p.read_bytes() for p in store.root.rglob("*")}
    args = [
        "--store", str(store.root), "curate", "merge", *ids,
        "--subject", "Combined", "--summary", "Review", "--no-archive-sources",
    ]
    assert main([*args, "--dry-run", "--json"]) == 0
    preview_output = capsys.readouterr().out
    preview = json.loads(preview_output)
    keys = ("decision_count", "next_action_count", "risk_count")
    assert tuple(preview[key] for key in keys) == expected
    assert main([*args, "--dry-run"]) == 0
    text_preview = capsys.readouterr().out
    assert " ".join(f"{key}={count}" for key, count in zip(keys, expected)) in text_preview.splitlines()
    for value in ("decision one", "decision two", "decision three", "action one", "action two", "risk one"):
        assert value not in preview_output
        assert value not in text_preview
    assert {p: None if p.is_dir() else p.read_bytes() for p in store.root.rglob("*")} == before

    assert main(args) == 0
    merged = store.open_mail(capsys.readouterr().out.strip())
    assert tuple(map(len, (merged.decisions, merged.next_actions, merged.risks))) == expected
    assert all(store.open_mail(mail_id).status == "inbox" for mail_id in ids)


@pytest.mark.parametrize("missing", ["store", "index.json", "mails", "traces", ".lock", "empty-lock"])
def test_curate_merge_preview_does_not_initialize_incomplete_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], missing: str,
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    if missing != "store":
        store.add_mail(make_mail(1))
        if missing == "empty-lock":
            store.lock_path.write_bytes(b"")
        else:
            path = store.root / missing
            if path.is_dir():
                for record in path.iterdir():
                    record.unlink()
                path.rmdir()
            else:
                path.unlink()

    def snapshot():
        return {p.relative_to(tmp_path): None if p.is_dir() else p.read_bytes()
                for p in tmp_path.rglob("*")}

    before = snapshot()
    assert main([
        "--store", str(store.root), "curate", "merge", "task-1",
        "--subject", "Combined", "--summary", "Review", "--dry-run",
    ]) == 1
    assert snapshot() == before
    assert "preview" in capsys.readouterr().err.lower()


@pytest.mark.skipif(os.name == "nt", reason="Windows symlink creation may require privileges")
@pytest.mark.parametrize("name", ["mails", "traces", "index.json", ".lock", "mails/task-1.json"])
def test_curate_merge_preview_rejects_symlinked_store_entries(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str,
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1))
    path = store.root / name
    outside = tmp_path / "outside"
    path.rename(outside)
    path.symlink_to(outside, target_is_directory=outside.is_dir())
    assert main([
        "--store", str(store.root), "curate", "merge", "task-1",
        "--subject", "Combined", "--summary", "Review", "--dry-run",
    ]) == 1
    assert path.is_symlink()
    assert "error:" in capsys.readouterr().err


def test_curate_merge_preview_text_and_validation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1))
    store.add_mail(make_mail(2))
    args = [
        "--store", str(store.root), "curate", "merge", "task-2", "task-1", "task-2",
        "--subject", "Combined", "--summary", "Review", "--project", "", "--dry-run",
    ]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "Dry run" in text
    assert "Sources: task-2, task-1" in text
    assert "Archive: task-2, task-1" in text
    assert "project=''" in text and "workspace='/workspace/model-memory'" in text and "team='platform'" in text
    assert "Long body" not in text
    assert main([*args, "--valid-until", "invalid"]) == 1
    assert "valid_until" in capsys.readouterr().err
    assert main([*args[:4], "missing", *args[4:]]) == 1
    assert "missing" in capsys.readouterr().err
    assert len(store.list_index()) == 2


def test_curate_merge_deduplicates_repeated_ids(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(
        make_mail(
            1,
            subject="Source A",
            context="Context A",
            artifacts=[Artifact(kind="file", uri="a.py")],
            source_refs=[SourceRef(kind="note", ref="ref-a")],
        )
    )
    store.add_mail(
        make_mail(
            2,
            subject="Source B",
            context="Context B",
            artifacts=[Artifact(kind="file", uri="b.py")],
            source_refs=[SourceRef(kind="note", ref="ref-b")],
        )
    )

    archived_calls: list[tuple[str, str]] = []
    orig_update_status = store.update_status

    def tracking_update_status(mail_id: str, status: str) -> Any:
        archived_calls.append((mail_id, status))
        return orig_update_status(mail_id, status)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(store, "update_status", tracking_update_status)
        mp.setattr("memobox.cli.JsonMemoBoxStore", lambda *_a, **_kw: store)
        assert (
            main(
                [
                    "--store",
                    str(store.root),
                    "curate",
                    "merge",
                    "task-1",
                    "task-2",
                    "task-1",
                    "--subject",
                    "Merged unique",
                    "--summary",
                    "Deduped merge.",
                    "--json",
                ]
            )
            == 0
        )

    payload = json.loads(capsys.readouterr().out)
    assert payload["source_ids"] == ["task-1", "task-2"]
    assert payload["archived_sources"] is True
    assert archived_calls == [("task-1", "archived"), ("task-2", "archived")]

    merged = store.open_mail(payload["merged_id"])
    assert merged.context.count("Context A") == 1
    assert merged.context.count("Context B") == 1
    assert [(a.kind, a.uri) for a in merged.artifacts] == [("file", "a.py"), ("file", "b.py")]
    assert [(r.kind, r.ref) for r in merged.source_refs] == [
        ("note", "ref-a"),
        ("note", "ref-b"),
        ("memobox", "task-1"),
        ("memobox", "task-2"),
    ]


@pytest.mark.parametrize(
    ("ids", "titles"),
    [
        (["task-1", "task-2", "task-1"], ["Note A", "Note B"]),
        (["task-2", "task-1", "task-2"], ["Note B", "Note A"]),
        (["task-1", "task-1"], ["Note A"]),
    ],
)
def test_curate_merge_preserves_distinct_titles_for_same_artifact_uri(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], ids: list[str], titles: list[str]
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    for number, title in [(1, "Note A"), (2, "Note B")]:
        artifact = Artifact(kind="file", uri="file:note.md", title=title)
        store.add_mail(make_mail(number, artifacts=[artifact]))

    assert main([
        "--store", str(store.root), "curate", "merge", *ids, "--no-archive-sources",
        "--subject", "Combined", "--summary", "Notes for the same file", "--json",
    ]) == 0
    merged_id = json.loads(capsys.readouterr().out)["merged_id"]
    expected = [("file", "file:note.md", title) for title in titles]
    for reader in (store, JsonMemoBoxStore(store.root)):
        artifacts = reader.open_mail(merged_id).artifacts
        assert [(a.kind, a.uri, a.title) for a in artifacts] == expected


@pytest.mark.parametrize(
    "ids",
    [
        ["task-1", "task-2", "task-3"],
        ["task-3", "task-2", "task-1"],
        ["task-2", "task-1", "task-2", "task-3", "task-3"],
    ],
)
def test_curate_merge_keeps_highest_importance_and_lowest_confidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], ids: list[str]
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, importance="critical", confidence=0.9))
    store.add_mail(make_mail(2, importance="low", confidence=0.0))
    store.add_mail(make_mail(3, importance="normal", confidence=0.4))

    assert main([
        "--store", str(store.root), "curate", "merge", *ids,
        "--subject", "Combined", "--summary", "Three related tasks", "--json",
    ]) == 0
    merged_id = json.loads(capsys.readouterr().out)["merged_id"]
    for record in (store.open_mail(merged_id), store.get_index_entry(merged_id)):
        assert record.importance == "critical"
        assert record.confidence == 0.0


def test_curate_merge_deduplicates_repeated_ids_without_archiving(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, subject="Source A", context="Context A"))
    store.add_mail(make_mail(2, subject="Source B", context="Context B"))

    assert (
        main(
            [
                "--store",
                str(store.root),
                "curate",
                "merge",
                "task-1",
                "task-2",
                "task-1",
                "--subject",
                "Merged no archive",
                "--summary",
                "Deduped without archive.",
                "--no-archive-sources",
                "--json",
            ]
        )
        == 0
    )

    payload = json.loads(capsys.readouterr().out)
    assert payload["source_ids"] == ["task-1", "task-2"]
    assert payload["archived_sources"] is False
    merged = store.open_mail(payload["merged_id"])
    assert merged.context.count("Context A") == 1
    assert merged.context.count("Context B") == 1
    assert store.open_mail("task-1").status == "inbox"
    assert store.open_mail("task-2").status == "inbox"


@pytest.mark.parametrize("deadline", ["2027-02-29", "2028-03-01T09:30:00", ""])
def test_curate_merge_invalid_deadline_leaves_store_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], deadline: str
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1))
    store.add_mail(make_mail(2))
    before = {p: p.read_bytes() for p in store.root.rglob("*.json")}

    result = main([
        "--store", str(store.root), "curate", "merge", "task-1", "task-2",
        "--subject", "Combined", "--summary", "Two related tasks", "--valid-until", deadline,
    ])
    assert result == 1
    assert "valid_until" in capsys.readouterr().err
    assert {p: p.read_bytes() for p in store.root.rglob("*.json")} == before


def test_curate_duplicates_does_not_mix_colon_separated_projects(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, project="app", subject="api:deploy"))
    store.add_mail(make_mail(2, project="app:api", subject="Deploy"))
    assert main(["--store", str(store.root), "curate", "duplicates", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_curate_duplicates_excludes_archived_only_on_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    for number, status in enumerate(("archived", "archived", "inbox"), start=1):
        store.add_mail(make_mail(number, subject="Merged", status=status))
    store.add_mail(make_mail(4, subject="History", status="archived"))
    store.add_mail(make_mail(5, subject="History", status="archived"))
    store.add_mail(make_mail(6, subject="API-Deploy", status="stale"))
    store.add_mail(make_mail(7, subject="api_deploy", status="needs_review"))
    store.add_mail(make_mail(8, subject="API DEPLOY", status="archived"))
    store.add_mail(make_mail(9, project="", subject="API deploy", status="pinned"))
    store.add_mail(make_mail(10, project="", subject="api deploy", status="inbox"))
    before = {p: p.read_bytes() for p in store.root.rglob("*.json")}

    args = ["--store", str(store.root), "curate", "duplicates"]
    assert main([*args, "--json"]) == 0
    all_groups = json.loads(capsys.readouterr().out)
    assert [(g["key"], len(g["entries"])) for g in all_groups] == [
        (":api deploy", 2),
        ("model-memory:api deploy", 3),
        ("model-memory:history", 2),
        ("model-memory:merged", 3),
    ]

    args.append("--exclude-archived")
    assert main([*args, "--json"]) == 0
    active = json.loads(capsys.readouterr().out)
    assert [g["key"] for g in active] == [":api deploy", "model-memory:api deploy"]
    assert active[0] == all_groups[0]
    assert {entry["id"] for entry in active[1]["entries"]} == {"task-6", "task-7"}

    assert main([*args, "--project", ""]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == ":api deploy"
    assert sorted(lines[1:]) == ["  task-10\tinbox\tapi deploy", "  task-9\tpinned\tAPI deploy"]
    assert {p: p.read_bytes() for p in store.root.rglob("*.json")} == before


def test_curate_duplicates_preserves_same_project_normalization_and_filters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, project="app", subject="API-Deploy"))
    store.add_mail(make_mail(2, project="app", subject="api_deploy"))
    store.add_mail(make_mail(3, project="another", subject="API DEPLOY"))
    assert main(["--store", str(store.root), "curate", "duplicates", "--json"]) == 0
    groups = json.loads(capsys.readouterr().out)
    assert len(groups) == 1
    assert groups[0]["key"] == "app:api deploy"
    assert {entry["id"] for entry in groups[0]["entries"]} == {"task-1", "task-2"}
    assert main(["--store", str(store.root), "curate", "duplicates", "--project", "another", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize(
    ("project", "expected_keys", "expected_ids"),
    [
        (None, [":api deploy", r"team\:app:api deploy"], {"task-1", "task-2", "task-3", "task-4"}),
        ("", [":api deploy"], {"task-1", "task-2"}),
        ("team:app", [r"team\:app:api deploy"], {"task-3", "task-4"}),
        ("missing", [], set()),
    ],
)
def test_curate_duplicates_filters_unassigned_projects(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    as_json: bool,
    project: str | None,
    expected_keys: list[str],
    expected_ids: set[str],
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, project="", subject="API-Deploy"))
    store.add_mail(make_mail(2, project="", subject="api_deploy"))
    store.add_mail(make_mail(3, project="team:app", subject="API Deploy"))
    store.add_mail(make_mail(4, project="team:app", subject="api-deploy"))

    args = ["--store", str(store.root), "curate", "duplicates"]
    if project is not None:
        args.extend(["--project", project])
    if as_json:
        args.append("--json")
    assert main(args) == 0
    output = capsys.readouterr().out
    if as_json:
        groups = json.loads(output)
        assert [group["key"] for group in groups] == expected_keys
        assert {entry["id"] for group in groups for entry in group["entries"]} == expected_ids
    else:
        lines = output.splitlines()
        assert [line for line in lines if not line.startswith("  ")] == expected_keys
        assert {line.split()[0] for line in lines if line.startswith("  ")} == expected_ids


def test_curate_duplicates_keeps_two_real_colon_groups_separate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = JsonMemoBoxStore(tmp_path / "project")
    store.add_mail(make_mail(1, project="app", subject="api:deploy"))
    store.add_mail(make_mail(2, project="app", subject="API:DEPLOY"))
    store.add_mail(make_mail(3, project="app:api", subject="Deploy"))
    store.add_mail(make_mail(4, project="app:api", subject="DEPLOY"))
    assert main(["--store", str(store.root), "curate", "duplicates", "--json"]) == 0
    groups = json.loads(capsys.readouterr().out)
    assert len(groups) == 2
    assert len({group["key"] for group in groups}) == 2
    assert {frozenset(entry["id"] for entry in group["entries"]) for group in groups} == {
        frozenset({"task-1", "task-2"}),
        frozenset({"task-3", "task-4"}),
    }


def test_concurrent_subprocess_writes_keep_every_mail_in_index(tmp_path: Path) -> None:
    store_dir = tmp_path / "concurrent"
    source_root = Path(__file__).resolve().parents[1] / "src"
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        f"{source_root}{os.pathsep}{existing_pythonpath}"
        if existing_pythonpath
        else str(source_root)
    )
    script = """
import sys
from memobox.models import MemoryMail
from memobox.store import JsonMemoBoxStore

number = int(sys.argv[2])
JsonMemoBoxStore(sys.argv[1]).add_mail(
    MemoryMail(
        id=f"concurrent-{number}",
        subject=f"Concurrent {number}",
        summary=f"Concurrent summary {number}",
    )
)
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(store_dir), str(number)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for number in range(32)
    ]
    failures: list[str] = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=30)
        if process.returncode != 0:
            failures.append(f"stdout={stdout!r} stderr={stderr!r}")

    assert failures == []
    store = JsonMemoBoxStore(store_dir)
    assert {entry.id for entry in store.list_index()} == {
        f"concurrent-{number}" for number in range(32)
    }
    assert len(list(store.mails_dir.glob("*.json"))) == 32
    assert list(store.root.rglob("*.tmp")) == []
    assert store.verify()["ok"] is True


def test_verify_and_rebuild_index_recover_orphan_mail_and_corrupt_index(
    tmp_path: Path,
) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1))
    orphan = make_mail(2)
    store.mail_path(orphan.id).write_text(
        json.dumps(orphan.to_dict(), ensure_ascii=False),
        encoding="utf-8",
    )
    store.index_path.write_text("{not-json", encoding="utf-8")

    verification = store.verify()
    assert verification["ok"] is False
    assert {issue["code"] for issue in verification["issues"]} >= {
        "invalid_index",
        "missing_index_entry",
    }

    rebuilt = store.rebuild_index()
    assert rebuilt["rebuilt"] is True
    assert rebuilt["ok"] is True
    assert {entry.id for entry in store.list_index()} == {"task-1", "task-2"}


def test_rebuild_index_refuses_partial_result_when_any_mail_is_corrupt(
    tmp_path: Path,
) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1))
    original_index = store.index_path.read_bytes()
    (store.mails_dir / "broken.json").write_text("{broken", encoding="utf-8")

    report = store.rebuild_index()

    assert report["rebuilt"] is False
    assert report["ok"] is False
    assert any(issue["code"] == "invalid_mail" for issue in report["issues"])
    assert store.index_path.read_bytes() == original_index


def test_verify_detects_stale_dangling_index_and_invalid_trace(tmp_path: Path) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1))
    index = json.loads(store.index_path.read_text(encoding="utf-8"))
    index[0]["summary"] = "stale"
    index.append(make_mail(2).to_index_entry().to_dict())
    store.index_path.write_text(json.dumps(index), encoding="utf-8")
    store.trace_path("task-1").write_text("not-json\n", encoding="utf-8")

    report = store.verify()
    codes = {issue["code"] for issue in report["issues"]}
    assert {"stale_index_entry", "dangling_index_entry", "invalid_trace"} <= codes


def test_cli_verify_and_rebuild_index_have_json_reports_and_exit_codes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1))

    assert main(["--store", str(store.root), "verify", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    store.index_path.write_text("[]\n", encoding="utf-8")
    assert main(["--store", str(store.root), "verify", "--json"]) == 1
    broken_report = json.loads(capsys.readouterr().out)
    assert broken_report["issues"][0]["code"] == "missing_index_entry"

    assert main(["--store", str(store.root), "rebuild-index", "--json"]) == 0
    rebuilt_report = json.loads(capsys.readouterr().out)
    assert rebuilt_report["rebuilt"] is True
    assert rebuilt_report["ok"] is True


def test_cli_rebuild_index_reports_rebuilt_but_invalid_trace(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1))
    mail_path = store.mail_path("task-1")
    trace_path = store.trace_path("task-1")
    trace_path.write_text("not-json\n", encoding="utf-8")
    mail_before = mail_path.read_bytes()
    trace_before = trace_path.read_bytes()

    assert main(["--store", str(store.root), "rebuild-index", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["rebuilt"] is True
    assert report["ok"] is False
    assert report["indexed_mails"] == 1
    assert any(issue["code"] == "invalid_trace" for issue in report["issues"])
    assert mail_path.read_bytes() == mail_before
    assert trace_path.read_bytes() == trace_before


def test_mail_ids_cannot_escape_store_and_body_id_must_match_filename(
    tmp_path: Path,
) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.initialize()
    unsafe_ids = [".", "..", "../escape", "a/b", r"a\b", "/tmp/escape", "a" * 129]
    with pytest.raises(ValueError, match="Memory mail id"):
        store.mail_path("")
    for unsafe_id in unsafe_ids:
        with pytest.raises(ValueError, match="Memory mail id"):
            store.mail_path(unsafe_id)
        with pytest.raises(ValueError, match="Memory mail id"):
            store.add_mail(make_mail(1, id=unsafe_id))

    malicious = make_mail(1, id="../../escape").to_dict()
    store.mail_path("safe").write_text(json.dumps(malicious), encoding="utf-8")
    with pytest.raises(MemoBoxStoreError, match="does not match filename"):
        store.open_mail("safe")
    with pytest.raises(MemoBoxStoreError, match="mail bodies are invalid"):
        store.update_status("safe", "archived")
    assert not (tmp_path / "escape.json").exists()


def test_confidence_must_be_finite_and_between_zero_and_one() -> None:
    assert make_mail(1, confidence=0.0).confidence == 0.0
    assert make_mail(1, confidence=1.0).confidence == 1.0
    for invalid in [-0.1, 1.1, float("nan"), float("inf"), float("-inf"), True]:
        with pytest.raises(ValueError, match="Confidence"):
            make_mail(1, confidence=invalid)
    with pytest.raises(ValueError, match="Confidence"):
        MemoryMail.from_dict(make_mail(1).to_dict() | {"confidence": True})


def test_invalid_trace_event_does_not_truncate_existing_trace(tmp_path: Path) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1), raw_trace=[{"event": "kept"}])
    original = store.trace_path("task-1").read_bytes()

    with pytest.raises(TypeError, match="dictionaries or strings"):
        store.write_raw_trace("task-1", [object()])  # type: ignore[list-item]

    assert store.trace_path("task-1").read_bytes() == original
    assert list(store.traces_dir.glob("*.tmp")) == []


def test_trace_requires_an_existing_mail_body(tmp_path: Path) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")

    with pytest.raises(KeyError, match="Memory mail body not found"):
        store.write_raw_trace("missing", [{"event": "orphan"}])

    assert not store.trace_path("missing").exists()


def test_cli_write_supersedes_existing_memories_and_exposes_freshness(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1, status="pinned"))
    store.add_mail(make_mail(2))

    assert (
        main(
            [
                "--store",
                str(store.root),
                "write",
                "--subject",
                "Current memory",
                "--summary",
                "Replaces two older records.",
                "--supersedes",
                "task-1",
                "--supersedes",
                "task-1",
                "--supersedes",
                "task-2",
                "--last-verified-at",
                "2026-07-10T17:30:00+08:00",
                "--valid-until",
                "2026-10-10",
                "--json",
            ]
        )
        == 0
    )
    replacement_payload = json.loads(capsys.readouterr().out)
    replacement = store.open_mail(replacement_payload["id"])

    assert replacement.schema_version == 2
    assert replacement.supersedes == ["task-1", "task-2"]
    assert replacement.last_verified_at == "2026-07-10T17:30:00+08:00"
    assert replacement.valid_until == "2026-10-10"
    assert {(ref.kind, ref.ref, ref.note) for ref in replacement.source_refs} >= {
        ("memobox", "task-1", "superseded memory"),
        ("memobox", "task-2", "superseded memory"),
    }
    assert store.open_mail("task-1").status == "stale"
    assert store.open_mail("task-2").status == "stale"

    replacement_index = store.get_index_entry(replacement.id)
    assert replacement_index.supersedes == ["task-1", "task-2"]
    assert replacement_index.last_verified_at == replacement.last_verified_at
    assert replacement_index.valid_until == replacement.valid_until
    assert "context" not in replacement_index.to_dict()


def test_add_mail_preserves_existing_refs_and_adds_only_missing_supersession_backlinks(
    tmp_path: Path,
) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1))
    store.add_mail(make_mail(2))

    store.add_mail(
        make_mail(
            3,
            source_refs=[
                SourceRef(kind="memobox", ref="task-1", note="Original decision"),
                SourceRef(kind="file", ref="task-2"),
            ],
            supersedes=["task-1", "task-1", "task-2"],
        )
    )

    replacement = store.open_mail("task-3")
    assert replacement.source_refs == [
        SourceRef(kind="memobox", ref="task-1", note="Original decision"),
        SourceRef(kind="file", ref="task-2"),
        SourceRef(kind="memobox", ref="task-2", note="superseded memory"),
    ]
    assert store.open_mail("task-1").status == "stale"
    assert store.open_mail("task-2").status == "stale"


def test_supersedes_rejects_missing_and_self_references_without_partial_write(
    tmp_path: Path,
) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1))

    with pytest.raises(KeyError, match="Memory mail body not found: missing"):
        store.add_mail(make_mail(2, supersedes=["missing"]))
    assert {entry.id for entry in store.list_index()} == {"task-1"}
    assert store.open_mail("task-1").status == "inbox"

    with pytest.raises(ValueError, match="cannot supersede itself"):
        store.add_mail(make_mail(2, supersedes=["task-2"]))
    assert {entry.id for entry in store.list_index()} == {"task-1"}


@pytest.mark.parametrize(
    "sources",
    [["missing", "task-1", "task-2"], ["task-1", "task-2", "missing"]],
)
def test_missing_source_leaves_all_superseded_records_untouched(
    tmp_path: Path, sources: list[str],
) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1, status="inbox"))
    store.add_mail(make_mail(2, status="pinned"))
    paths = [store.mail_path("task-1"), store.mail_path("task-2"), store.index_path]
    before = {path: path.read_bytes() for path in paths}

    with pytest.raises(KeyError, match="Memory mail body not found: missing"):
        store.add_mail(make_mail(3, supersedes=sources), raw_trace=[{"event": "replacement"}])

    for path, original in before.items():
        assert path.read_bytes() == original
    assert not store.mail_path("task-3").exists()
    assert not store.trace_path("task-3").exists()


def test_valid_replacement_marks_inbox_and_pinned_sources_stale(tmp_path: Path) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.add_mail(make_mail(1, status="inbox"))
    store.add_mail(make_mail(2, status="pinned"))

    store.add_mail(
        make_mail(3, supersedes=["task-1", "task-2"]),
        raw_trace=[{"event": "replacement"}],
    )

    assert store.open_mail("task-3").supersedes == ["task-1", "task-2"]
    assert store.trace_path("task-3").is_file()
    assert store.open_mail("task-1").status == "stale"
    assert store.open_mail("task-2").status == "stale"


def test_freshness_dates_require_iso_8601_and_timezone_for_datetimes() -> None:
    assert make_mail(1, last_verified_at="2026-07-10").last_verified_at == "2026-07-10"
    assert make_mail(1, valid_until="2026-07-10T09:00:00Z").valid_until == (
        "2026-07-10T09:00:00Z"
    )

    for field_name, invalid in [
        ("last_verified_at", "2026-13-10"),
        ("last_verified_at", "2026-07-10T09:00:00"),
        ("valid_until", "next quarter"),
        ("valid_until", 20260710),
    ]:
        with pytest.raises(ValueError, match=field_name):
            make_mail(2, **{field_name: invalid})

    with pytest.raises(ValueError, match="supersedes"):
        MemoryMail.from_dict(make_mail(2).to_dict() | {"supersedes": [1]})


def test_schema_v1_mail_without_supersession_or_freshness_remains_readable(
    tmp_path: Path,
) -> None:
    store = JsonMemoBoxStore(tmp_path / "memobox")
    store.initialize()
    v1_payload = make_mail(1).to_dict()
    v1_payload["schema_version"] = 1
    for field_name in ("supersedes", "last_verified_at", "valid_until"):
        v1_payload.pop(field_name, None)
    store.mail_path("task-1").write_text(
        json.dumps(v1_payload, ensure_ascii=False),
        encoding="utf-8",
    )

    rebuilt = store.rebuild_index()
    restored = store.open_mail("task-1")

    assert rebuilt["ok"] is True
    assert restored.schema_version == 1
    assert restored.supersedes == []
    assert restored.last_verified_at is None
    assert restored.valid_until is None
    assert "supersedes" not in restored.to_dict()
    assert store.get_index_entry("task-1").schema_version == 1


@pytest.mark.skipif(os.name == "nt", reason="Windows symlink creation may require privileges")
def test_store_data_directories_cannot_be_symlinks(tmp_path: Path) -> None:
    store_root = tmp_path / "memobox"
    outside = tmp_path / "outside"
    store_root.mkdir()
    outside.mkdir()
    (store_root / "mails").symlink_to(outside, target_is_directory=True)
    store = JsonMemoBoxStore(store_root)

    with pytest.raises(MemoBoxStoreError, match="Store directory must not be a symlink"):
        store.initialize()
