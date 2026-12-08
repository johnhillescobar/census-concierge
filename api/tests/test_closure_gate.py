"""A ticket closes only on a whole AC/TC record: every ID present and PASS, evidence real and
current, new tests mutation-checked, and the post-merge run on a commit that is on the base."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import check_invariants as ci  # noqa: E402
import closure  # noqa: E402
import jira_transition as jt  # noqa: E402


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def make_repo(path: Path) -> Path:
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@example.com")
    git(path, "config", "user.name", "t")
    git(path, "config", "core.autocrlf", "false")  # commits the bytes written, as CI does
    (path / "src").mkdir()
    lf = {"newline": "\n"}  # LF on Windows too: a file with no CR is hashed without git
    (path / "src" / "code.py").write_text("one\n", **lf)
    (path / "gate1.txt").write_text("42 of 42 mutations caught\n", **lf)
    (path / "e2e-post.txt").write_text("demo\n", **lf)
    for name in ("s", "r", "c", "-p"):  # real paths, so only the type and option checks stop them
        (path / name).write_text("x", **lf)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "first")
    return path


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Read-only for its tests: git is slow to start here, so they share one repository."""
    return make_repo(tmp_path_factory.mktemp("shared"))


@pytest.fixture
def fresh(tmp_path: Path) -> Path:
    return make_repo(tmp_path)


FAKE = "a" * 40  # a head for tests that never ask git


def pin(repo: Path, name: str) -> dict[str, str]:
    return {"path": name, "sha256": hashlib.sha256((repo / name).read_bytes()).hexdigest()}


def pinned(repo: Path) -> dict[str, str]:
    digest = hashlib.sha256((repo / "e2e-post.txt").read_bytes()).hexdigest()
    return {"path": "e2e-post.txt", "sha256": digest}


def sha(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


def row(repo: Path, name: str = "AC1", **fields: Any) -> dict[str, Any]:
    made: dict[str, Any] = {
        "id": name,
        "status": "PASS",
        "command": "pytest",
        "expected": "passes",
        "observed": "passed",
        "evidence": [pin(repo, "gate1.txt")],
        "tested_head": FAKE,
        "affects": ["src"],
        "reviewer": "gate2.txt",
    }
    made.update(fields)
    return made


def manifest(repo: Path, *rows: dict[str, Any], **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "required": [str(r["id"]) for r in rows],
        "row": list(rows),
        "post_merge": {"e2e": pinned(repo), "main_head": FAKE},
    }
    body.update(extra)
    return body


class _Quiet:
    returncode = 0
    stdout = ""


def quiet(root: Path, *args: str) -> _Quiet:
    """git answering 'nothing changed, on the base': git starts slowly here, and only the tests
    that are about git itself (staleness, the base, a bad head) run it for real. Evidence hashing
    does not take this git: a pinned file holding a CR asks real git, so the fixtures write LF
    and only the committed-form tests' CRLF files reach it."""
    return _Quiet()


def blocked(repo: Path, body: dict[str, Any], **kwargs: Any) -> list[str]:
    kwargs.setdefault("git", quiet)
    return closure.problems(body, repo, base="main", **kwargs)


def blocked_by_git(repo: Path, body: dict[str, Any], **kwargs: Any) -> list[str]:
    return closure.problems(body, repo, base="main", **kwargs)


def test_a_whole_record_backs_the_closure(repo: Path) -> None:
    assert blocked(repo, manifest(repo, row(repo), row(repo, "TC1")), required=["AC1", "TC1"]) == []


def test_a_required_id_with_no_row_blocks(repo: Path) -> None:
    found = blocked(repo, manifest(repo, row(repo)), required=["AC1", "TC4"])
    assert any(line.startswith("TC4") for line in found)


@pytest.mark.parametrize("status", ["NOT RUN", "FAIL", "UNKNOWN", "pass", ""])
def test_any_status_but_pass_blocks(repo: Path, status: str) -> None:
    assert blocked(repo, manifest(repo, row(repo, status=status)), required=["AC1"])


def test_a_listed_row_is_not_enough_without_its_evidence(repo: Path) -> None:
    missing = row(repo, evidence=["no-such-file.txt"])
    assert blocked(repo, manifest(repo, missing))
    assert blocked(repo, manifest(repo, row(repo, evidence=[])))


def test_evidence_that_changed_since_it_was_recorded_blocks(repo: Path) -> None:
    pinned = {"path": "gate1.txt", "sha256": hashlib.sha256(b"something else").hexdigest()}
    assert blocked(repo, manifest(repo, row(repo, evidence=[pinned])))
    actual = hashlib.sha256((repo / "gate1.txt").read_bytes()).hexdigest()
    good = {"path": "gate1.txt", "sha256": actual}
    assert blocked(repo, manifest(repo, row(repo, evidence=[good]))) == []


def test_evidence_outside_the_repository_is_refused(repo: Path) -> None:
    (repo.parent / "outside.txt").write_text("a real file, but not in the repository\n")
    found = blocked(repo, manifest(repo, row(repo, evidence=["../outside.txt"])))
    assert any("outside the repository" in line for line in found)


def test_a_row_without_a_tested_head_or_reviewer_blocks(repo: Path) -> None:
    assert blocked(repo, manifest(repo, row(repo, tested_head="")))
    assert blocked(repo, manifest(repo, row(repo, reviewer="")))


def test_new_tests_need_a_mutation_check_on_record(repo: Path) -> None:
    assert blocked(repo, manifest(repo, row(repo, new_tests=True)))
    assert blocked(repo, manifest(repo, row(repo, new_tests=True, mutation="no-such.txt")))
    assert blocked(
        repo, manifest(repo, row(repo, new_tests=True, mutation="gate1.txt"))
    )  # unpinned
    pinned_mutation = pin(repo, "gate1.txt")
    assert blocked(repo, manifest(repo, row(repo, new_tests=True, mutation=pinned_mutation))) == []


def test_evidence_goes_stale_when_a_covered_file_changes(fresh: Path) -> None:
    body = manifest(fresh, row(fresh, tested_head=sha(fresh)))
    (fresh / "src" / "code.py").write_text("two\n")
    git(fresh, "commit", "-qam", "change covered code")
    assert any("stale" in line for line in blocked_by_git(fresh, body, done=False))


def test_a_change_outside_the_covered_files_leaves_evidence_current(fresh: Path) -> None:
    body = manifest(fresh, row(fresh, tested_head=sha(fresh)))
    (fresh / "notes.txt").write_text("unrelated\n")
    git(fresh, "add", "-A")
    git(fresh, "commit", "-qm", "docs")
    assert blocked_by_git(fresh, body, done=False) == []


def test_a_row_that_covers_nothing_cannot_show_it_is_current(repo: Path) -> None:
    assert blocked(repo, manifest(repo, row(repo, affects=[])))


def test_closing_needs_the_post_merge_run_on_a_commit_on_the_base(fresh: Path) -> None:
    merged = sha(fresh)
    on_main = {"e2e": pinned(fresh), "main_head": merged}
    rows = row(fresh, tested_head=merged)
    assert blocked_by_git(fresh, manifest(fresh, rows, post_merge=on_main), head=merged) == []
    nothing = manifest(fresh, rows)
    del nothing["post_merge"]
    assert blocked_by_git(fresh, nothing, head=merged)  # no post-merge run recorded
    assert blocked_by_git(fresh, nothing, head=merged, done=False) == []  # before merge: not needed
    git(fresh, "checkout", "-q", "-b", "feature")
    (fresh / "notes.txt").write_text("unmerged\n")
    git(fresh, "add", "-A")
    git(fresh, "commit", "-qm", "unmerged")
    off_main = {"e2e": pinned(fresh), "main_head": sha(fresh)}  # a run on a commit not on main
    found = blocked_by_git(fresh, manifest(fresh, rows, post_merge=off_main), head=merged)
    assert any("not on main" in line for line in found)


def test_an_amended_row_needs_a_dated_owner_amendment(repo: Path) -> None:
    amended = row(repo, status="AMENDED")
    assert blocked(repo, manifest(repo, amended))
    bad_date = {
        "id": "AC1", "date": "yesterday", "owner": "o", "reason": "r", "destination": "CC-9",
    }  # fmt: skip
    assert blocked(repo, manifest(repo, amended, amendment=[bad_date]))
    good = {**bad_date, "date": "2026-11-09"}
    assert blocked(repo, manifest(repo, amended, amendment=[good])) == []
    for missing in ("owner", "reason", "destination"):
        partial = {k: v for k, v in good.items() if k != missing}
        assert blocked(repo, manifest(repo, amended, amendment=[partial])), missing


def test_the_post_merge_evidence_file_must_exist(repo: Path) -> None:
    body = manifest(repo, row(repo), post_merge={"e2e": "no-e2e.txt", "main_head": FAKE})
    assert any("post_merge" in line for line in blocked(repo, body))


def test_the_same_id_twice_is_refused(repo: Path) -> None:
    assert blocked(repo, manifest(repo, row(repo), row(repo)))


def test_a_ticket_in_progress_may_have_rows_not_yet_run(repo: Path) -> None:
    draft = manifest(repo, row(repo, status="NOT RUN"), row(repo, "TC1"))
    assert closure.problems(draft, repo, readiness=False) == []
    assert closure.problems(manifest(repo, row(repo, status="done")), repo, readiness=False)
    assert closure.problems(manifest(repo, row(repo, evidence=["gone.txt"])), repo, readiness=False)


def test_identifiers_are_read_from_the_start_of_each_line_only() -> None:
    description = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "AC1. First"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "AC2. Second (see AC9)"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "TC1. Edge"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "AC1. repeated"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "AC. nope and ACx. nope"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "TC10 no terminator"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "AC3 not dotted"},
                ],
            }
        ],
    }
    assert closure.required_ids(closure.adf_text(description)) == ["AC1", "AC2", "TC1"]


# --- the Jira Done paths ---------------------------------------------------------------------


def move(name: str, category: str) -> dict[str, Any]:
    return {"id": name, "to": {"name": name, "statusCategory": {"key": category}}}


MOVES = [move("Done", "done"), move("Closed", "done"), move("In Progress", "indeterminate")]


def done_calls(monkeypatch: pytest.MonkeyPatch, argv: list[str], gate: Any) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(sys, "argv", ["jira_transition.py", "CC-7", *argv])
    monkeypatch.setattr(jt, "_load_env", lambda: None)
    monkeypatch.setattr(jt, "_closure_gate", gate)
    monkeypatch.setattr(jt, "_add_comment", lambda key, text: calls.append("comment"))
    monkeypatch.setattr(jt, "_transition", lambda key, target: calls.append(f"to {target}"))
    monkeypatch.setattr(jt, "_issue", lambda key, fields="": {"fields": {"status": {"name": "x"}}})
    monkeypatch.setattr(jt, "_transitions", lambda key: MOVES)
    return calls


def refuse(key: str) -> None:
    raise SystemExit(1)


@pytest.mark.parametrize(
    "argv",
    [["--done"], ["--transition", "Done"], ["--transition", "done"], ["--transition", "Closed"]],
)
def test_both_done_paths_stop_at_a_refused_closure_before_any_write(
    monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    calls = done_calls(monkeypatch, [*argv, "--comment", "closing"], refuse)
    with pytest.raises(SystemExit):
        jt.main()
    assert calls == []


def test_a_move_that_is_not_done_does_not_meet_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = done_calls(monkeypatch, ["--transition", "In Progress"], refuse)
    jt.main()
    assert calls == ["to In Progress"]


def doc(text: str) -> dict[str, Any]:
    return {
        "type": "doc",
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
    }


def issue(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str, kind: str) -> None:
    fields = {"description": doc(text), "issuetype": {"name": kind}}
    monkeypatch.setattr(jt, "ROOT", tmp_path)
    monkeypatch.setattr(jt, "_issue", lambda key, f="": {"fields": fields})


def test_a_description_with_ac_ids_needs_a_manifest_to_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    issue(monkeypatch, tmp_path, "AC1. x", "Story")
    with pytest.raises(SystemExit):
        jt._closure_gate("CC-7")


def test_a_story_with_no_recognised_ids_is_refused_not_waved_through(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    issue(monkeypatch, tmp_path, "Acceptance: first thing, second thing", "Story")
    with pytest.raises(SystemExit):
        jt._closure_gate("CC-7")
    issue(monkeypatch, tmp_path, "", "Bug")
    with pytest.raises(SystemExit):
        jt._closure_gate("CC-7")


def test_an_epic_with_no_ids_needs_no_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    issue(monkeypatch, tmp_path, "scope of the slice", "Epic")
    jt._closure_gate("CC-7")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("AC1: x", ["AC1"]),
        ("- AC1. x", ["AC1"]),
        ("**AC1.** x", ["AC1"]),
        ("**AC1**: x", ["AC1"]),
        ("AC 1. x", ["AC1"]),
        ("ac1) x", ["AC1"]),
        ("TC1. x", ["TC1"]),
        ("AC1 - x", ["AC1"]),
        ("AC1", ["AC1"]),
        ("AC007. x", ["AC7"]),
        (chr(0x2013) + " AC1. x", ["AC1"]),
        ("AC" + chr(0xA0) + "1. x", ["AC1"]),
        ("AC1 is the first criterion", []),
        ("ACCESS 1. foo", []),
        ("AC" + "9" * 5000 + ". x", []),
    ],
)
def test_ids_in_ordinary_jira_formatting_are_still_required(text: str, expected: list[str]) -> None:
    assert closure.required_ids(text) == expected


def test_a_manifest_with_no_rows_cannot_back_a_closure(repo: Path) -> None:
    only_post_merge = {"post_merge": {"e2e": pinned(repo), "main_head": FAKE}}
    found = blocked(repo, only_post_merge, required=[])
    assert any("no rows" in line for line in found)


def test_done_is_gated_whatever_category_the_workflow_files_it_under(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for moves in (
        [{"to": {"name": "Done"}}],
        [{"to": {"name": "Done", "statusCategory": {"key": "indeterminate"}}}],
        [{"to": None}],
        [],
    ):
        monkeypatch.setattr(jt, "_transitions", lambda key, moves=moves: moves)
        assert jt._is_done("CC-7", "Done") is True
        assert jt._is_done("CC-7", "done") is True
    monkeypatch.setattr(jt, "_transitions", lambda key: [{"to": None}, {"to": {"name": "Shipped"}}])
    assert jt._is_done("CC-7", "Shipped") is False  # no category says it is a closure
    assert jt._is_done("CC-7", "") is False


def test_a_references_file_that_is_not_an_object_is_a_violation_not_a_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert records(monkeypatch, tmp_path, {REFS: ("[]", "[]")})


def test_a_malformed_manifest_blocks_instead_of_crashing(tmp_path: Path) -> None:
    broken = tmp_path / "CC-7.toml"
    broken.write_text("row = 5\n")  # not a list of tables: iterating it raises
    found = closure.check_file(broken, root=tmp_path)
    assert found and "malformed" in found[0]


# --- the invariants -------------------------------------------------------------------------------


def test_a_manifest_in_the_tree_with_a_bad_status_fails_the_invariants(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "evidence" / "closure").mkdir(parents=True)
    manifest_file = tmp_path / "evidence" / "closure" / "CC-1.toml"
    manifest_file.write_text('[[row]]\nid = "AC1"\nstatus = "mostly"\ncommand = "pytest"\n')
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(ci, "EVIDENCE", tmp_path / "evidence")
    assert ci.check_closure_manifests()
    manifest_file.write_text('[[row]]\nid = "AC1"\nstatus = "NOT RUN"\ncommand = "pytest"\n')
    assert ci.check_closure_manifests() == []


def loosened(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, edit: tuple[str, str]) -> list[Any]:
    text = (ROOT / ci.PROTOCOL).read_text(encoding="utf-8")
    assert edit[0] in text
    (tmp_path / "evals").mkdir(exist_ok=True)
    (tmp_path / ci.PROTOCOL).write_text(text.replace(*edit), encoding="utf-8")
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(ci, "_text_at", lambda ref, rel: text)
    return ci.check_protocol_not_weakened("origin/main")


@pytest.mark.parametrize(
    "edit",
    [
        ("min_families = 30", "min_families = 20"),
        ("confidence = 0.95", "confidence = 0.90"),
        ("repeat = 3", "repeat = 1"),
        ("seed = 20261109", "seed = 7"),
        ('case_rule = "all_repeats"', 'case_rule = "any_repeat"'),
        ("exclusions = []", 'exclusions = ["q05"]'),
        ('exclude_flags = ["holdout"]', 'exclude_flags = ["holdout", "trap"]'),
        ('"fetched_level", ', ""),
        ("resamples = 10000", "resamples = 100"),
        ('stopping = "fixed"', 'stopping = "optional"'),
        ('blocks = "B,P,P,B"', 'blocks = "B,P"'),
    ],
)
def test_loosening_the_frozen_protocol_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, edit: tuple[str, str]
) -> None:
    assert loosened(monkeypatch, tmp_path, edit)


def test_tightening_the_frozen_protocol_is_allowed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert loosened(monkeypatch, tmp_path, ("min_families = 30", "min_families = 40")) == []
    assert loosened(monkeypatch, tmp_path, ("resamples = 10000", "resamples = 20000")) == []


def protocol_text() -> str:
    return (ROOT / ci.PROTOCOL).read_text(encoding="utf-8")


def rule_line(key: str) -> tuple[str, Any]:
    """A [rule] parameter's line in the committed protocol, and its value."""
    line = next(text for text in protocol_text().splitlines() if text.startswith(f"{key} = "))
    return line, tomllib.loads(line)[key]


def guarded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, base: str, now: str) -> list[Any]:
    (tmp_path / "evals").mkdir(exist_ok=True)
    (tmp_path / ci.PROTOCOL).write_text(now, encoding="utf-8")
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(ci, "_text_at", lambda ref, rel: base)
    return ci.check_protocol_not_weakened("origin/main")


def test_every_rule_parameter_in_the_committed_protocol_is_guarded() -> None:
    rule = tomllib.loads(protocol_text())["rule"]
    assert set(rule) == ci.RULE_GUARDED
    assert {key for key, value in rule.items() if isinstance(value, int | float)} - {
        key for key in rule if isinstance(rule[key], bool)
    } == set(ci.RULE_NOT_HIGHER)


@pytest.mark.parametrize("key", ci.RULE_NOT_HIGHER)
def test_raising_a_rule_tolerance_fails_and_lowering_it_is_allowed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str
) -> None:
    line, value = rule_line(key)
    found = loosened(monkeypatch, tmp_path, (line, f"{key} = {value + 1}"))
    assert [v.where for v in found] == [f"{ci.PROTOCOL} [rule] {key}"]
    assert loosened(monkeypatch, tmp_path, (line, f"{key} = {value / 2}")) == []
    assert loosened(monkeypatch, tmp_path, (line, f"{key} = {value}")) == []


@pytest.mark.parametrize("key", ci.RULE_NOT_HIGHER)
def test_a_rule_number_that_is_removed_or_not_a_number_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str
) -> None:
    line, _value = rule_line(key)
    assert loosened(monkeypatch, tmp_path, (line, ""))
    assert loosened(monkeypatch, tmp_path, (line, f'{key} = "none"'))
    assert loosened(monkeypatch, tmp_path, (line, f"{key} = true"))
    for wild in ("nan", "inf"):  # a tolerance nothing can exceed switches its row off
        found = loosened(monkeypatch, tmp_path, (line, f"{key} = {wild}"))
        assert [v.where for v in found] == [f"{ci.PROTOCOL} [rule] {key}"], wild


def test_a_rule_parameter_the_guard_does_not_know_is_a_violation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = protocol_text()
    added = text.replace("[rule]\n", "[rule]\nskip_rows = 2\n")
    assert added != text
    found = guarded(monkeypatch, tmp_path, added, added)  # even when main already carries it
    assert [v.where for v in found] == [f"{ci.PROTOCOL} [rule] skip_rows"]


def test_a_rule_number_main_does_not_have_yet_is_the_owners_to_ratify(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = protocol_text()
    without = text[: text.index("\n[rule]\n")] + "\n[rule]\n"
    found = guarded(monkeypatch, tmp_path, without, text)
    flagged = {v.where.rsplit(" ", 1)[1] for v in found}
    assert flagged == ci.RULE_GUARDED  # every number, the switch and the report-only list
    assert guarded(monkeypatch, tmp_path, text, text) == []  # once main has it: nothing to say


def test_a_reference_may_leave_the_report_only_list_and_never_join_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    line, value = rule_line("report_only")
    assert value == ["A", "A0"]
    assert loosened(monkeypatch, tmp_path, (line, 'report_only = ["A", "A0", "L"]'))
    assert loosened(monkeypatch, tmp_path, (line, 'report_only = ["A"]')) == []


def test_a_tested_head_that_is_not_a_commit_blocks(repo: Path) -> None:
    found = blocked_by_git(repo, manifest(repo, row(repo, tested_head="0" * 40)), done=False)
    assert any("not a commit" in line for line in found)


# --- protocol and records the owner holds ---------------------------------------------------


def records(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, files: dict[str, tuple[str | None, str]]
) -> list[Any]:
    """Each file is (text at the base, text now)."""
    for rel, (_old, new) in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(new.encode())
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(ci, "_text_at", lambda ref, rel: files.get(rel, (None, ""))[0])
    return ci.check_metric_records_not_rewritten("origin/main")


REFS = "evidence/metrics/references.json"
LEDGER = "evidence/metrics/ledger.jsonl"


def reference_l(run: str, head: str = "h2", sha: str = "s2") -> dict[str, str]:
    return {"run": run, "head": head, "run_sha256": sha}


def refs_json(**entries: Any) -> str:
    return json.dumps(entries)


def test_a_registered_reference_cannot_be_edited_and_a_new_one_may_be_added(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    before = refs_json(A={"head": "1"}, L=reference_l("r2.json"))
    added = refs_json(A={"head": "1"}, L=reference_l("r2.json"), B={"head": "4"})
    assert records(monkeypatch, tmp_path, {REFS: (before, added)}) == []
    edited = refs_json(A={"head": "9"}, L=reference_l("r2.json"))
    assert records(monkeypatch, tmp_path, {REFS: (before, edited)})
    assert records(monkeypatch, tmp_path, {REFS: (before, refs_json(L=reference_l("r2.json")))})


def promoted(run: str, verdict: str = "PASS", refs: tuple[str, ...] = ("L",)) -> str:
    """A ledger line as `promote` appends it."""
    files = [{"run": run, "run_sha256": "s3", "run_head": "h3"}]
    return json.dumps({"runs": files, "verdict": verdict, "refs": list(refs)}) + chr(10)


def test_a_change_to_l_outside_the_owners_own_commit_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    before = refs_json(A={"head": "1"}, L=reference_l("r2.json"))
    moved = refs_json(A={"head": "1"}, L=reference_l("r3.json", "h3", "s3"))
    old_ledger = promoted("r2.json")

    def change(refs_now: str, ledger_now: str = "") -> list[Any]:
        files = {REFS: (before, refs_now), LEDGER: (old_ledger, old_ledger + ledger_now)}
        return records(monkeypatch, tmp_path, files)

    assert change(before) == []
    assert change(before, promoted("r3.json")) == []  # a recorded compare alone moves nothing
    assert change(moved)  # a hand edit
    assert change(moved, promoted("r3.json"))  # and what `promote` wrote after a recorded pass
    assert change(refs_json(A={"head": "1"}))  # removed
    for bad in ("null", "5", "[]", '{"run": "r2.json"}'):
        assert change('{"A": {"head": "1"}, "L": ' + bad + "}"), bad
    found = change(moved)
    assert [v.where for v in found] == [REFS] and "owner" in found[0].message


def test_seeding_l_is_the_owners_own_commit_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    anchors = refs_json(A={"head": "1"})
    seeded = refs_json(A={"head": "1"}, L=reference_l("r.json"))
    assert records(monkeypatch, tmp_path, {REFS: (anchors, seeded)})
    assert records(monkeypatch, tmp_path, {REFS: (None, seeded)})  # a store new at the base
    assert records(monkeypatch, tmp_path, {REFS: (None, anchors)}) == []
    assert records(monkeypatch, tmp_path, {REFS: (seeded, seeded)}) == []  # landed: no change


def test_a_base_ledger_with_windows_line_endings_still_prefixes_the_current_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    crlf = '{"n": 1}' + chr(13) + chr(10)
    now_text = '{"n": 1}' + chr(10) + '{"n": 2}' + chr(10)
    assert records(monkeypatch, tmp_path, {LEDGER: (crlf, now_text)}) == []


def test_a_ledger_with_bytes_that_are_not_utf8_is_a_violation_not_a_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / LEDGER).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / LEDGER).write_bytes(b'{"n": 1}' + bytes([10, 255, 254]))
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(
        ci, "_text_at", lambda ref, rel: '{"n": 2}' + chr(10) if rel == LEDGER else None
    )
    assert ci.check_metric_records_not_rewritten("origin/main")


def test_a_bridge_is_owner_only_whether_added_changed_or_removed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bridges = "evidence/metrics/bridges.json"
    one = '[{"ref": "A", "note": "x"}]'
    assert records(monkeypatch, tmp_path, {bridges: (one, one)}) == []
    assert records(monkeypatch, tmp_path, {bridges: (None, one)})  # a first bridge is an addition
    assert records(monkeypatch, tmp_path, {bridges: (one, '[{"ref": "A", "note": "y"}]')})
    assert records(monkeypatch, tmp_path, {bridges: (one, "[]")})
    assert records(monkeypatch, tmp_path, {bridges: (one, "not json")})
    assert records(monkeypatch, tmp_path, {bridges: (None, "not json")})  # nothing to remove
    assert records(monkeypatch, tmp_path, {bridges: ("not json", "other junk")})  # both bad
    assert records(monkeypatch, tmp_path, {bridges: ("{}", '{"a": 1}')})  # both not lists


def test_the_ledger_only_grows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    first, second = '{"n": 1}' + chr(10), '{"n": 2}' + chr(10)
    assert records(monkeypatch, tmp_path, {LEDGER: (first, first + second)}) == []
    assert records(monkeypatch, tmp_path, {LEDGER: (first + second, first)})
    assert records(monkeypatch, tmp_path, {LEDGER: (first, second)})


@pytest.mark.parametrize(
    "edit",
    [
        ('source = "scripts/run_demo.py"', 'source = "scripts/other.py"'),
        ("version = 1", "version = 2"),
        ('tier = "long_tail"', 'tier = "core"'),
        ('source = "evals/golden_questions.toml"', 'source = "evals/other.toml"'),
    ],
)
def test_repointing_the_scorer_or_a_cohort_fails_the_protocol_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, edit: tuple[str, str]
) -> None:
    assert loosened(monkeypatch, tmp_path, edit)


def test_a_deleted_protocol_file_is_a_violation_not_a_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(ci, "_text_at", lambda ref, rel: "version = 1")
    assert ci.check_protocol_not_weakened("origin/main")


def test_dropping_a_cohort_fails_the_protocol_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = (ROOT / ci.PROTOCOL).read_text(encoding="utf-8")
    kept = text[: text.index("[cohorts.core]")]
    (tmp_path / "evals").mkdir()
    (tmp_path / ci.PROTOCOL).write_text(kept, encoding="utf-8")
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(ci, "_text_at", lambda ref, rel: text)
    assert any("cohort dropped" in v.message for v in ci.check_protocol_not_weakened("origin/main"))


@pytest.mark.parametrize("key", ["not a key", "CC-", "-7", "CC-7; rm -rf", "../CC-7"])
def test_an_issue_key_that_is_not_a_key_is_refused_before_any_request(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    calls = done_calls(monkeypatch, ["--done"], refuse)
    monkeypatch.setattr(sys, "argv", ["jira_transition.py", key, "--done"])
    with pytest.raises(SystemExit) as stop:
        jt.main()
    assert stop.value.code == 2 and calls == []


# --- type strictness: a mistyped field must block, never skip a check ----------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"affects": "src"},  # a string iterates as pathspecs s, r, c
        {"affects": ["nonexistent"]},
        {"affects": [":(exclude)src"]},
        {"affects": ["-p"]},
        {"affects": []},
        {"affects": None},
        {"tested_head": "HEAD"},
        {"tested_head": "main"},
        {"tested_head": "--stat"},
        {"tested_head": "zzzzzzz"},
        {"tested_head": "abc"},  # hex, but too short to name a commit
        {"tested_head": "a" * 41},
        {"command": "   "},
        {"expected": "   "},
        {"observed": "   "},
        {"reviewer": True},
        {"reviewer": "   "},
        {"evidence": "gate1.txt"},  # a string iterates as characters
        {"evidence": []},
        {"evidence": [5]},
    ],
)
def test_a_mistyped_or_blank_field_blocks_instead_of_skipping_its_check(
    repo: Path, bad: dict[str, Any]
) -> None:
    assert blocked(repo, manifest(repo, row(repo, **bad)))


def test_a_stale_row_with_a_mistyped_affects_is_still_blocked_by_git(fresh: Path) -> None:
    body = manifest(fresh, row(fresh, tested_head=sha(fresh), affects="src"))
    (fresh / "src" / "code.py").write_text("two\n")
    git(fresh, "commit", "-qam", "change covered code")
    assert blocked_by_git(fresh, body, done=False)


def test_the_post_merge_run_must_be_pinned_a_hash_and_contain_the_tested_work(
    fresh: Path,
) -> None:
    tested = sha(fresh)
    git(fresh, "commit", "-q", "--allow-empty", "-m", "later work")
    later = sha(fresh)
    rows = row(fresh, tested_head=tested)
    good = {"e2e": pinned(fresh), "main_head": later}
    assert blocked_by_git(fresh, manifest(fresh, rows, post_merge=good), head=tested) == []
    unpinned = {"e2e": "e2e-post.txt", "main_head": later}
    assert blocked_by_git(fresh, manifest(fresh, rows, post_merge=unpinned), head=tested)
    not_a_hash = {"e2e": pinned(fresh), "main_head": "main"}
    assert blocked_by_git(fresh, manifest(fresh, rows, post_merge=not_a_hash), head=tested)
    # a commit on main that is older than the tested work does not contain it
    git(fresh, "branch", "old", tested)
    git(fresh, "checkout", "-q", "-b", "newer")
    (fresh / "src" / "code.py").write_text("newer\n")
    git(fresh, "commit", "-qam", "newer work")
    work = sha(fresh)
    git(fresh, "checkout", "-q", "main")
    early = {"e2e": pinned(fresh), "main_head": tested}
    body = manifest(fresh, row(fresh, tested_head=work), post_merge=early)
    found = blocked_by_git(fresh, body, head=work)
    assert any("does not contain" in line for line in found)


def test_adf_lists_and_code_blocks_keep_their_ids_on_separate_lines() -> None:
    def item(kind: str, text: str) -> dict[str, Any]:
        return {"type": kind, "content": [{"type": "text", "text": text}]}

    doc_ = {
        "type": "doc",
        "content": [
            {
                "type": "taskList",
                "content": [item("taskItem", "AC1. a"), item("taskItem", "AC2. b")],
            },
            item("codeBlock", "some code"),
            item("paragraph", "TC1. c"),
            item("paragraph", "(AC3) d"),
        ],
    }
    assert closure.required_ids(closure.adf_text(doc_)) == ["AC1", "AC2", "TC1", "AC3"]


def test_only_known_chore_types_skip_the_ac_requirement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for kind in ("Epic", "Task", "Sub-task", "Spike"):
        issue(monkeypatch, tmp_path, "no criteria here", kind)
        jt._closure_gate("CC-7")
    for kind in ("Story", "Bug", "Feature", ""):
        issue(monkeypatch, tmp_path, "no criteria here", kind)
        with pytest.raises(SystemExit):
            jt._closure_gate("CC-7")


def test_a_status_that_is_not_in_the_workflow_is_not_a_closure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(jt, "_transitions", lambda key: MOVES)
    assert jt._is_done("CC-7", "No Such Status") is False
    assert jt._is_done("CC-7", "In Progress") is False
    assert jt._is_done("CC-7", "Closed") is True


# --- findings of the /code-review pass -----------------------------------------------------------


def test_a_pass_cannot_rest_on_evidence_that_is_not_pinned(repo: Path) -> None:
    unpinned = blocked(repo, manifest(repo, row(repo, evidence=["gate1.txt"])))
    assert any("pinned" in line for line in unpinned)
    assert blocked(repo, manifest(repo, row(repo, evidence=[pin(repo, "gate1.txt")]))) == []
    # a row still being worked may cite a plain path: only a PASS is a claim
    open_row = row(repo, status="UNKNOWN", evidence=["gate1.txt"])
    assert blocked(repo, manifest(repo, open_row), readiness=False) == []


@pytest.mark.parametrize("status", ["PASS", "NOT RUN", "FAIL", "UNKNOWN"])
@pytest.mark.parametrize("readiness", [True, False])
def test_a_row_that_names_no_command_is_rejected(repo: Path, status: str, readiness: bool) -> None:
    for unnamed in ("", "   ", None):
        body = manifest(repo, row(repo, status=status, command=unnamed))
        found = blocked(repo, body, readiness=readiness)
        assert found.count("AC1: missing command") == 1
    named = blocked(repo, manifest(repo, row(repo, status=status)), readiness=readiness)
    assert not any("missing command" in line for line in named)


def test_a_row_the_owner_removed_from_scope_needs_no_command(repo: Path) -> None:
    amendment = {"id": "AC1", "date": "2026-11-25", "owner": "o", "reason": "r", "destination": "d"}
    removed = {"id": "AC1", "status": "AMENDED"}
    assert blocked(repo, manifest(repo, removed, amendment=[amendment])) == []


def test_a_manifest_must_declare_which_ids_it_covers(repo: Path) -> None:
    body = manifest(repo, row(repo), row(repo, "TC1"))
    del body["required"]
    assert any("declare `required`" in line for line in blocked(repo, body))
    body["required"] = []
    assert blocked(repo, body)
    body["required"] = ["AC1", "TC1", "TC2"]  # claims a row it does not have
    assert any("TC2: absent" in line for line in blocked(repo, body))


def test_dotted_and_ranged_ids_are_each_required() -> None:
    text = "AC 6.1: a\nAC 6.2: b\nAC6.2: again\nTC3-5\nAC9. plain\nAC1-2 are first"
    assert closure.required_ids(text) == [
        "AC6.1",
        "AC6.2",
        "TC3",
        "TC4",
        "TC5",
        "AC9",
        "AC1",
        "AC2",
    ]
    assert closure.required_ids("AC1-9999") == ["AC1"]  # not a range: far too wide
    assert closure.required_ids("AC5-3") == ["AC5"]  # backwards is not a range


@pytest.mark.parametrize("target", ["Won't Do", "Cancelled", "Duplicate"])
def test_a_cancellation_needs_a_reason_and_no_manifest(
    monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    gated: list[str] = []
    monkeypatch.setattr(jt, "_closure_gate", lambda key: gated.append(key))
    sent: list[str] = []
    monkeypatch.setattr(jt, "_add_comment", lambda key, text: sent.append(text))
    monkeypatch.setattr(jt, "_transition", lambda key, to: sent.append(f"-> {to}"))
    monkeypatch.setattr(jt, "_issue", lambda key, fields="": {"fields": {"status": {"name": "x"}}})
    argv = ["jira_transition.py", "CC-9", "--transition", target]
    monkeypatch.setattr(sys, "argv", argv)
    assert jt.main() == 1 and sent == []  # no reason, nothing sent
    monkeypatch.setattr(sys, "argv", [*argv, "--comment", "duplicate of CC-7"])
    assert jt.main() == 0 and gated == [] and sent[-1] == f"-> {target}"


def test_done_is_still_gated_whatever_the_comment(monkeypatch: pytest.MonkeyPatch) -> None:
    gated: list[str] = []
    monkeypatch.setattr(jt, "_closure_gate", lambda key: gated.append(key))
    monkeypatch.setattr(jt, "_add_comment", lambda key, text: None)
    monkeypatch.setattr(jt, "_transition", lambda key, to: None)
    monkeypatch.setattr(jt, "_issue", lambda key, fields="": {"fields": {"status": {"name": "x"}}})
    monkeypatch.setattr(sys, "argv", ["jira_transition.py", "CC-9", "--done", "--comment", "x"])
    assert jt.main() == 0 and gated == ["CC-9"]


# --- a post-merge run is owed by what was merged, read from the diff ----------------------------

# what a merged change may touch, and whether it then owes a post-merge run
OWES = {
    "api/src/geo.py": True,
    "evals/golden_questions.toml": True,
    "evals/metric_protocol.toml": True,
    "scripts/run_demo.py": True,
    "scripts/run_grid.py": True,
    "scripts/metric_compare.py": True,
    "scripts/budget_log.py": True,  # metric_compare imports it, and run_demo imports that
    "scripts/build_index.py": True,
    "data/synthetic_questions.json": True,
    "Makefile": True,
    "uv.lock": True,
    "api/pyproject.toml": True,
    "web/index.html": True,  # `make demo` builds it and run_demo checks the served page
    "web/src/App.tsx": True,
    "api/tests/test_geo.py": False,
    "scripts/jira_fetch.py": False,
    "scripts/closure.py": False,
    "docs/ARCHITECTURE.md": False,
    "evidence/slice-6/notes.txt": False,
    "api/src_notes.md": False,  # beside api/src, not in it
    "Makefile.bak": False,
    "database/notes.md": False,  # beside data/, not in it
}


def ticket(number: int) -> str:
    return f"evidence/closure/CC-{number}.toml"


def merge(
    repo: Path, branch: str, files: dict[str, str], moves: dict[str, str] | None = None
) -> str:
    """Commit `files` (and `moves`, old path to new) on a branch and merge it into main with a
    merge commit, as a pull request lands. Returns the branch tip: the head a row was tested at."""
    git(repo, "checkout", "-q", "-b", branch)
    for old, new in (moves or {}).items():
        (repo / new).parent.mkdir(parents=True, exist_ok=True)
        git(repo, "mv", old, new)
    tip = commit(repo, branch, files)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", f"Merge {branch}", branch)
    return tip


def commit(repo: Path, message: str, files: dict[str, str]) -> str:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, newline="\n")  # LF: hashed without asking git
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return sha(repo)


@pytest.fixture(scope="module")
def landed(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """One history, built once and only read by its tests (git is slow to start here). Each key is
    the head a row would have been tested at: the tip of a merged branch, or a commit on main."""
    repo = make_repo(tmp_path_factory.mktemp("landed"))
    heads: dict[str, Any] = {"repo": repo}
    heads["docs"] = merge(repo, "docs", {"docs/playbook.md": "rule\n", ticket(1): "m\n"})
    both = {"docs/more.md": "x\n", "api/src/ask.py": "code\n", ticket(2): "m\n"}
    heads["feature"] = merge(repo, "feature", both)
    heads["paths"] = merge(repo, "paths", {**dict.fromkeys(OWES, "x\n"), ticket(3): "m\n"})
    heads["code"] = merge(repo, "code", {"api/src/other.py": "code\n"})  # no manifest in it
    heads["evidence"] = merge(repo, "evidence", {ticket(4): "m\n", "evidence/gate1.txt": "ok\n"})
    moved = {"api/src/other.py": "api/lib/other.py"}  # a module leaves the product tree
    heads["moved"] = merge(repo, "moved", {ticket(5): "m\n"}, moved)
    heads["straight"] = commit(repo, "straight onto main", {"evals/golden.toml": "q\n"})
    heads["on top"] = commit(repo, "an unrelated commit on top", {"notes.txt": "later\n"})
    heads["later"] = merge(repo, "later", {"docs/later.md": "x\n"})
    # a branch of two commits that lands as a fast-forward: no merge commit marks where it began
    git(repo, "checkout", "-q", "-b", "series")
    commit(repo, "the product change", {"api/src/series.py": "code\n"})
    heads["series"] = commit(repo, "its evidence", {"evidence/series.txt": "ok\n"})
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--ff-only", "series")
    heads["last"] = merge(repo, "last", {"docs/last.md": "x\n"})
    heads["note"] = commit(repo, "a note straight onto main", {"docs/note.md": "x\n"})
    git(repo, "checkout", "-q", "-b", "unmerged")
    heads["unmerged"] = commit(repo, "unmerged docs", {"docs/unmerged.md": "x\n"})
    git(repo, "checkout", "-q", "main")
    return heads


def closing(
    landed: dict[str, Any], tested: str, manifest_path: str | None, **kwargs: Any
) -> list[str]:
    """What blocks a closure that records no post-merge run. `tested` is a key of `landed`, or a
    hash spelled some other way."""
    repo = landed["repo"]
    head = landed.get(tested, tested)
    body = manifest(repo, row(repo, tested_head=head, affects=["gate1.txt"]))
    del body["post_merge"]
    kwargs.setdefault("base", "main")
    return closure.problems(body, repo, path=manifest_path, **kwargs)


def test_a_ticket_that_merged_no_product_eval_or_harness_file_closes_without_a_post_merge_run(
    landed: dict[str, Any],
) -> None:
    assert closing(landed, "docs", ticket(1)) == []
    assert closing(landed, "note", None) == []  # and one committed straight onto main


def test_a_ticket_whose_merge_touched_api_src_still_owes_its_post_merge_run(
    landed: dict[str, Any],
) -> None:
    found = closing(landed, "feature", ticket(2))  # its row covers gate1.txt: the diff decides
    assert len(found) == 1 and "post_merge" in found[0] and "api/src/ask.py" in found[0]
    assert closing(landed, "feature", None) == found  # the tested head alone finds the merge
    assert closing(landed, "feature", ticket(2), done=False) == []  # before the merge: not yet


def test_what_owes_a_post_merge_run_is_the_product_the_evals_and_the_run_harness(
    landed: dict[str, Any],
) -> None:
    repo = landed["repo"]
    owed = closure.merged_e2e_paths(repo, ticket(3), [landed["paths"]], "main", closure._git)
    assert owed == sorted(rel for rel, owes in OWES.items() if owes)
    assert closure.merged_e2e_paths(repo, ticket(1), [landed["docs"]], "main", closure._git) == []


def test_code_merged_in_one_pull_request_is_seen_when_the_manifest_lands_in_another(
    landed: dict[str, Any],
) -> None:
    assert any("api/src/other.py" in line for line in closing(landed, "code", ticket(4)))
    # a row tested later, on the evidence branch, names only the evidence merge: a pull request
    # with neither the manifest nor a tested head is not seen, which the docstring owns up to
    assert closing(landed, "evidence", ticket(4)) == []


def test_a_file_moved_out_of_the_product_tree_owes_the_run(landed: dict[str, Any]) -> None:
    found = closing(landed, "moved", ticket(5))
    assert len(found) == 1 and "api/src/other.py" in found[0]  # the path it left, not only the new


def test_a_change_committed_straight_onto_the_base_is_read_with_the_series_it_landed_in(
    landed: dict[str, Any],
) -> None:
    at_the_tip = closing(landed, "straight", None, base=landed["straight"])
    assert any("evals/golden.toml" in line for line in at_the_tip)
    assert any("evals/golden.toml" in line for line in closing(landed, "straight", None))
    # the commit on top of it landed in the same series, and a merge came after: neither hides it
    assert any("evals/golden.toml" in line for line in closing(landed, "on top", None))


def test_a_branch_that_landed_as_a_fast_forward_is_read_whole(landed: dict[str, Any]) -> None:
    found = closing(landed, "series", None)  # tested at its last commit, which is evidence only
    assert len(found) == 1 and "api/src/series.py" in found[0]


def test_a_merged_path_git_would_quote_is_read_as_the_path_it_is(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    git(repo, "config", "core.quotepath", "true")  # git's default, whatever this machine sets
    git(repo, "checkout", "-q", "-b", "accented")
    (repo / "data").mkdir()
    (repo / "data" / "Área.json").write_text("{}\n", encoding="utf-8")
    tested = commit(repo, "a data file with a non-ASCII name", {})
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge accented", "accented")
    found = closure.merged_e2e_paths(repo, None, [tested], "main", closure._git)
    assert found == ["data/Área.json"]


def test_a_product_commit_made_before_its_branch_merged_main_in_is_seen(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, "the product change", {"api/src/ask.py": "code\n"})
    git(repo, "checkout", "-q", "main")
    commit(repo, "main moves on", {"docs/other.md": "x\n"})
    git(repo, "checkout", "-q", "work")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge main into work", "main")
    tested = commit(repo, "docs, where the row was tested", {"docs/a.md": "x\n"})
    commit(repo, "one more commit, so the tested head is not the tip", {"docs/b.md": "x\n"})
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge work", "work")
    found = closure.merged_e2e_paths(repo, None, [tested], "main", closure._git)
    assert found == ["api/src/ask.py"]


def test_a_tested_head_spelled_short_or_in_capitals_is_the_same_commit(
    landed: dict[str, Any],
) -> None:
    # a commit made straight onto main and followed by a merge: read as another commit, it
    # would be taken for that merge, which changed docs only
    head = landed["on top"]
    full = closing(landed, head, None)
    assert full and "evals/golden.toml" in full[0]
    for spelled in (head[:10], head.upper(), head[:8].upper()):
        assert closing(landed, spelled, None) == full, spelled
    assert closing(landed, landed["feature"][:12].upper(), None) == closing(landed, "feature", None)


def test_work_that_is_not_on_the_base_cannot_close_without_a_run(landed: dict[str, Any]) -> None:
    found = closing(landed, "unmerged", ticket(1))
    assert len(found) == 1 and "not on main" in found[0]


def test_a_merge_git_cannot_diff_owes_the_run(landed: dict[str, Any]) -> None:
    def no_diff(root: Path, *args: str) -> Any:
        if args[0] == "diff" and "--no-renames" in args:  # what a landed commit changed
            return subprocess.CompletedProcess(args, 128, "", "bad object")
        return closure._git(root, *args)

    found = closing(landed, "docs", ticket(1), git=no_diff)
    assert len(found) == 1 and "E2E is required" in found[0]

    def no_parents(root: Path, *args: str) -> Any:
        if args[:2] == ("rev-list", "--parents"):  # what it landed on
            return subprocess.CompletedProcess(args, 128, "", "bad object")
        return closure._git(root, *args)

    found = closing(landed, "docs", ticket(1), git=no_parents)
    assert len(found) == 1 and "E2E is required" in found[0]


def test_a_half_recorded_post_merge_run_is_not_waved_through(landed: dict[str, Any]) -> None:
    repo = landed["repo"]
    body = manifest(repo, row(repo, tested_head=landed["docs"], affects=["gate1.txt"]))
    body["post_merge"] = {"e2e": pinned(repo)}  # a run with no head: recorded wrongly, not absent
    found = closure.problems(body, repo, base="main", path=ticket(1))
    assert any("post_merge" in line for line in found)


def test_check_file_names_the_manifest_whose_merges_are_diffed(landed: dict[str, Any]) -> None:
    repo = landed["repo"]
    digest = hashlib.sha256((repo / "gate1.txt").read_bytes()).hexdigest()
    lines = [
        'required = ["AC1"]',
        "[[row]]",
        'id = "AC1"',
        'status = "PASS"',
        'command = "pytest"',
        'expected = "passes"',
        'observed = "passed"',
        'reviewer = "gate2.txt"',
        'affects = ["gate1.txt"]',
        f'tested_head = "{landed["evidence"]}"',  # a head whose own merge is evidence only, so
        f'evidence = [{{path = "gate1.txt", sha256 = "{digest}"}}]',  # the manifest alone decides
    ]
    for number, owed in ((1, False), (2, True)):
        (repo / ticket(number)).write_text("\n".join(lines) + "\n")
        found = closure.check_file(repo / ticket(number), root=repo, base="main")
        assert bool(found) is owed, number
        assert all("api/src/ask.py" in line for line in found)


@pytest.mark.parametrize(
    ("branch", "key"),
    [
        ("feat/cc-145-one-source", "CC-145"),
        ("fix/one-source-CC-145", "CC-145"),
        ("evidence/cc145-post-merge", "CC-145"),
        ("docs/slice-6_cc_32_notes", "CC-32"),
        ("chore/cc-07-x", "CC-7"),
    ],
)
def test_a_conventional_branch_names_its_ticket_wherever_the_key_sits(
    branch: str, key: str
) -> None:
    assert closure.branch_ticket(branch) == (key, "")


@pytest.mark.parametrize(
    "branch",
    [
        "cc-145/one-source",  # no conventional type
        "feature/cc-145-x",  # not a conventional type
        "feat/one-source",  # no ticket
        "feat/cc-145-and-cc-146",  # two tickets
        "feat",  # nothing after the type
        "chore/launch-inspect-ask",
    ],
)
def test_any_other_branch_names_no_ticket_and_says_why(branch: str) -> None:
    key, why = closure.branch_ticket(branch)
    assert key is None and branch in why


def test_the_readiness_check_requires_every_id_approved_at_pre_flight(tmp_path: Path) -> None:
    manifest = {
        "required": ["AC1"],
        "approved_ids": ["AC1", "AC2", "TC1"],
        "row": [],
    }
    found = closure.problems(manifest, tmp_path, readiness=True, done=False)
    assert "AC2: absent from the manifest" in found and "TC1: absent from the manifest" in found


def test_an_amendment_that_reapproves_criteria_text_does_not_excuse_a_row() -> None:
    amendment = {
        "id": "AC3",
        "date": "2026-11-26",
        "owner": "owner",
        "reason": "added",
        "destination": "this ticket",
        "criteria_sha256": "0" * 64,
    }
    manifest = {"amendment": [amendment], "row": [{"id": "AC3", "status": "AMENDED"}]}
    found = closure.problems(manifest, ROOT, readiness=False)
    assert "AC3: AMENDED without an [[amendment]] for it" in found


FIXTURES = ROOT / "api" / "tests" / "fixtures" / "gate_wording"
REAL = sorted(FIXTURES.glob("*.json"))


def reword_first_criterion(node: Any) -> bool:
    """Change one word in the first text that starts a criterion line, in place."""
    if isinstance(node, dict):
        if node.get("type") == "text" and closure.required_ids(str(node.get("text"))):
            node["text"] = str(node["text"]) + " (reworded)"
            return True
        return any(reword_first_criterion(child) for child in node.get("content") or [])
    return False


@pytest.mark.parametrize("path", REAL, ids=lambda p: p.stem)
def test_every_criterion_of_a_real_jira_description_is_fingerprinted(path: Path) -> None:
    doc = json.loads(path.read_text(encoding="utf-8"))
    ids = closure.required_ids(closure.adf_text(doc))
    assert ids and len(closure.criteria_blocks(doc)) == len(ids)
    assert closure.criteria_fingerprint(doc) != hashlib.sha256(b"").hexdigest()


@pytest.mark.parametrize("path", REAL, ids=lambda p: p.stem)
def test_rewording_a_criterion_of_a_real_jira_description_moves_its_fingerprint(path: Path) -> None:
    doc = json.loads(path.read_text(encoding="utf-8"))
    before = closure.criteria_fingerprint(doc)
    assert reword_first_criterion(doc)
    assert closure.criteria_fingerprint(doc) != before


def lines_doc(*paragraphs: str) -> dict[str, Any]:
    """Paragraphs as Jira stores them: lines in one paragraph joined by hard breaks."""
    content = []
    for paragraph in paragraphs:
        parts: list[dict[str, Any]] = []
        for i, line in enumerate(paragraph.split("|")):
            parts += [{"type": "hardBreak"}] if i else []
            parts.append({"type": "text", "text": line})
        content.append({"type": "paragraph", "content": parts})
    return {"type": "doc", "content": content}


def test_a_lead_in_line_belongs_to_no_criterion_and_each_id_starts_its_own() -> None:
    doc = lines_doc("Acceptance criteria|AC1. One.|more of one|AC2. Two.", "Decisions|We chose.")
    assert closure.criteria_blocks(doc) == ["AC1. One. more of one", "AC2. Two."]


def test_a_text_kept_in_an_attribute_is_part_of_a_criterion() -> None:
    def with_date(stamp: str) -> dict[str, Any]:
        date_node = {"type": "date", "attrs": {"timestamp": stamp}}
        text = {"type": "text", "text": "AC1. Ships by "}
        return {"type": "doc", "content": [{"type": "paragraph", "content": [text, date_node]}]}

    one, two = with_date("1764115200000"), with_date("1764201600000")
    assert closure.criteria_blocks(one) == ["AC1. Ships by 2025-11-26"]
    assert closure.criteria_fingerprint(one) != closure.criteria_fingerprint(two)


def pass_row(repo: Path, tested: str, affects: list[str]) -> dict[str, Any]:
    """A PASS row pinned to gate1.txt as it is on disk (bytes, not text: Windows writes CRLF)."""
    pinned = hashlib.sha256((repo / "gate1.txt").read_bytes()).hexdigest()
    return {
        "id": "AC1",
        "status": "PASS",
        "command": "pytest",
        "expected": "x",
        "observed": "x",
        "reviewer": "x",
        "tested_head": tested,
        "affects": affects,
        "evidence": [{"path": "gate1.txt", "sha256": pinned}],
    }


def test_a_closed_record_is_not_stale_against_later_code_and_an_open_one_is(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    tested = git(repo, "rev-parse", "HEAD")
    (repo / "src" / "code.py").write_text("two\n")
    git(repo, "commit", "-q", "-am", "later work")
    manifest = {"required": ["AC1"], "row": [pass_row(repo, tested, ["src/code.py"])]}
    later = closure.problems(manifest, repo, done=False)
    assert any("stale" in p for p in later)
    assert closure.problems(manifest, repo, done=False, closed=True) == []


def test_a_closed_record_still_needs_its_evidence_intact(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    tested = git(repo, "rev-parse", "HEAD")
    manifest = {"required": ["AC1"], "row": [pass_row(repo, tested, ["src/code.py"])]}
    assert closure.problems(manifest, repo, done=False, closed=True) == []
    (repo / "gate1.txt").write_text("rewritten\n", newline="\n")
    assert any(
        "changed since" in p for p in closure.problems(manifest, repo, done=False, closed=True)
    )


def test_an_id_added_by_owner_reapproval_needs_its_row_to_close(tmp_path: Path) -> None:
    reapproval = {
        "id": "AC2",
        "date": "2026-11-26",
        "owner": "owner",
        "reason": "added",
        "destination": "this ticket",
        "criteria_sha256": "0" * 64,
        "approved_ids": ["AC1", "AC2"],
    }
    manifest = {"required": ["AC1"], "approved_ids": ["AC1"], "amendment": [reapproval], "row": []}
    assert "AC2: absent from the manifest" in closure.problems(manifest, tmp_path, done=False)


def test_a_reapproval_without_its_ids_is_incomplete() -> None:
    reapproval = {
        "id": "AC2",
        "date": "2026-11-26",
        "owner": "o",
        "reason": "r",
        "destination": "d",
    }
    assert "approved_ids" in closure.amendment_problems({**reapproval, "criteria_sha256": "0" * 64})
    assert closure.amendment_problems(reapproval) == []  # a scope removal needs no id list


@pytest.mark.parametrize(("flags", "closed"), [([], False), (["--closed"], True)])
def test_the_closed_flag_on_the_command_line_reaches_the_check(
    monkeypatch: pytest.MonkeyPatch, flags: list[str], closed: bool
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(closure, "check_file", lambda path, **kwargs: seen.update(kwargs) or [])
    monkeypatch.setattr(sys, "argv", ["closure.py", "check", "CC-9.toml", *flags])
    assert closure.main() == 0
    assert seen.get("closed") is closed


@pytest.mark.parametrize("branch", ["feat/cc-²", "feat/cc¹²-x"])
def test_a_superscript_digit_is_no_ticket_number(branch: str) -> None:
    key, why = closure.branch_ticket(branch)
    assert key is None and "exactly one ticket" in why


# --------------------------------------------------------------------------
# The Gate 2 transcript cap


CC104_TEN = {  # CC-104's transcripts and the author dates git gives them on its branch
    "gate2.txt": "2026-11-11T07:23:40-06:00",
    "gate2-r2.txt": "2026-11-11T07:42:23-06:00",
    "gate2-c3.txt": "2026-11-11T09:27:51-06:00",
    "gate2-c3-r2.txt": "2026-11-11T09:41:47-06:00",
    "gate2-ac3.txt": "2026-11-12T09:25:46-06:00",
    "gate2-timeprod.txt": "2026-11-12T10:25:11-06:00",
    "gate2-rebase.txt": "2026-11-21T20:14:33-06:00",
    "gate2-rebase-r2.txt": "2026-11-21T20:47:25-06:00",
    "gate2-final.txt": "2026-11-22T16:46:30-06:00",
    "gate2-final-r2.txt": "2026-11-22T17:27:09-06:00",
}
CC104_COMMITTED = "2026-11-23T19:10:31-06:00"  # its last rebase: the latest committer date there
LATE = "2026-12-01T12:00:00+00:00"
EARLY = "2026-11-01T00:00:00+00:00"
FOUR = ["gate2-cold.txt", "gate2.txt", "gate2-cold-r2.txt", "gate2-r2.txt"]


def transcripts(
    repo: Path,
    names: list[str],
    authored: str | None = LATE,
    folder: str = "evidence/slice-9/cc-9",
    committed: str = LATE,
) -> None:
    """Write each transcript and, unless `authored` is None, commit it with that author date."""
    for name in names:
        (repo / folder / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / folder / name).write_text(f"{name}\n", newline="\n")
    if authored is None:
        return
    git(repo, "add", "evidence")
    env = {**os.environ, "GIT_AUTHOR_DATE": authored, "GIT_COMMITTER_DATE": committed}
    subprocess.run(
        ["git", "commit", "-q", "-m", "gate 2"], cwd=repo, env=env, check=True, capture_output=True
    )


def counted(repo: Path) -> list[str]:
    return closure.gate2_transcripts(repo, "CC-9", closure._git)


def cap_lines(repo: Path, **extra: Any) -> list[str]:
    body = manifest(repo, row(repo, status="NOT RUN"), ticket="CC-9", **extra)
    found = closure.problems(body, repo, base="main", done=False)
    return [line for line in found if line.startswith("gate 2:")]


def test_one_transcript_over_the_cap_fails_the_closure_check(fresh: Path) -> None:
    transcripts(fresh, FOUR)
    assert cap_lines(fresh) == []
    transcripts(fresh, ["gate2-r3.txt"])
    lines = cap_lines(fresh)
    assert len(lines) == 1 and "5 transcripts, over the cap of 4" in lines[0]


@pytest.mark.parametrize("committed", [CC104_COMMITTED, LATE])  # as it stands; after a rebase
def test_ten_transcripts_written_before_the_cap_landed_do_not_count_even_after_a_rebase(
    fresh: Path, committed: str
) -> None:
    for name, authored in CC104_TEN.items():
        transcripts(fresh, [name], authored, committed=committed)
    assert counted(fresh) == []
    assert cap_lines(fresh) == []
    transcripts(fresh, ["gate2-cold.txt", "gate2-after.txt"])
    assert len(counted(fresh)) == 2


def test_the_author_date_decides_and_the_instant_the_cap_landed_is_exempt(fresh: Path) -> None:
    landed = closure.CAP_LANDED.isoformat()
    transcripts(fresh, ["gate2-at.txt"], landed, committed=landed)
    transcripts(fresh, ["gate2-rebased.txt"], EARLY, committed=LATE)  # or `git commit --date`
    transcripts(fresh, ["gate2-new.txt"], LATE, committed=EARLY)
    assert counted(fresh) == ["evidence/slice-9/cc-9/gate2-new.txt"]


def test_editing_an_old_transcript_does_not_make_it_new(fresh: Path) -> None:
    transcripts(fresh, ["gate2.txt"], EARLY, committed=EARLY)
    (fresh / "evidence/slice-9/cc-9/gate2.txt").write_text("edited later\n")
    git(fresh, "commit", "-q", "-am", "edit")
    assert counted(fresh) == []


def test_an_uncommitted_transcript_counts(fresh: Path) -> None:
    transcripts(fresh, [*FOUR, "gate2-r3.txt"], authored=None)
    assert len(cap_lines(fresh)) == 1


def test_fix_and_mutation_records_backup_copies_and_other_gates_do_not_count(fresh: Path) -> None:
    others = [
        "gate2-fixes.txt",
        "gate2-fixes-r2-mutations.txt",
        "gate2-mutations.txt",
        "gate1.txt",
        "gate1-gate2-fixes.txt",
        "gate2-r3-fixes.md",
        "gate1-e2e-single-parent.txt",
        "gate1-r2.txt",
        "preflight.txt",
        "gate2-cold.txt.orig",
        "gate2.txt.bak",
        "GATE2-R2.TXT.BAK",
    ]
    transcripts(fresh, FOUR + others)
    assert len(counted(fresh)) == 4


def test_a_gate_2_transcript_of_any_extension_or_spelling_counts(fresh: Path) -> None:
    names = ["gate2-r3.md", "gate-2-r3.txt", "GATE_2.txt", "gate2-cold-r3.json"]
    transcripts(fresh, names)
    assert sorted(counted(fresh)) == sorted(f"evidence/slice-9/cc-9/{n}" for n in names)


def test_a_ticket_folder_inside_one_of_its_own_name_is_read_once(fresh: Path) -> None:
    transcripts(fresh, FOUR[:3], folder="evidence/cc-9/cc-9")
    assert len(counted(fresh)) == 3


def test_an_oddly_named_review_counts_wherever_the_ticket_keeps_its_evidence(
    fresh: Path,
) -> None:
    transcripts(fresh, FOUR[:2])
    transcripts(fresh, ["gate2-codex-599a57d.txt"], folder="evidence/cc-9")
    transcripts(fresh, ["outside/GATE2-owner-review.txt"])
    transcripts(fresh, ["gate2-code-365adee.txt"], folder="evidence/slice-8/cc-9")
    transcripts(fresh, FOUR, folder="evidence/slice-9/cc-90")  # another ticket's
    assert len(counted(fresh)) == 5


def test_a_transcript_git_cannot_date_counts(fresh: Path) -> None:
    transcripts(fresh, ["gate2.txt"], EARLY)

    def failing(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(args), 128, "1000000000\n", "no history")

    assert len(closure.gate2_transcripts(fresh, "CC-9", failing)) == 1


def allowance(cap: object, **change: Any) -> dict[str, Any]:
    made = {
        "id": "AC1",
        "date": "2026-12-02",
        "owner": "owner",
        "reason": "one more round",
        "destination": "CC-9",
        "gate2_cap": cap,
    }
    return {**made, **change}


def test_only_a_whole_owner_amendment_raises_the_cap_and_only_to_its_number(fresh: Path) -> None:
    transcripts(fresh, [*FOUR, "gate2-r3.txt"])
    assert cap_lines(fresh, amendment=[allowance(5)]) == []
    for refused in ("5", True, 4, 1, None, 0, False, ""):
        assert cap_lines(fresh, amendment=[allowance(refused)]), refused
    for missing in ("id", "date", "owner", "reason", "destination"):
        assert cap_lines(fresh, amendment=[allowance(5, **{missing: ""})]), missing
    transcripts(fresh, ["gate2-cold-r3.txt"])
    assert cap_lines(fresh, amendment=[allowance(5)])


@pytest.mark.parametrize("cap", [6, 0, False, ""])
def test_raising_the_cap_does_not_amend_a_row_out_of_scope(repo: Path, cap: object) -> None:
    amended = row(repo, status="AMENDED")
    found = blocked(repo, manifest(repo, amended, amendment=[allowance(cap)]))
    assert any("AC1: AMENDED without" in line for line in found)


def test_the_cap_follows_the_manifest_files_name_not_what_it_says(fresh: Path) -> None:
    transcripts(fresh, [*FOUR, "gate2-r3.txt"])
    body = manifest(fresh, row(fresh, status="NOT RUN"), ticket="CC-90")
    found = closure.problems(
        body, fresh, base="main", done=False, path="evidence/closure/CC-9.toml"
    )
    assert any(line.startswith("gate 2:") for line in found)


def test_a_record_only_checked_for_form_is_not_held_to_the_cap(fresh: Path) -> None:
    transcripts(fresh, [*FOUR, "gate2-r3.txt"])
    body = manifest(fresh, row(fresh, status="NOT RUN"), ticket="CC-9")
    assert closure.problems(body, fresh, readiness=False) == []


#: Each file a transcript can be, under this repository's .gitattributes: what is on disk, and the
#: form git commits it in. Checked against git itself below, never only against this table.
COMMITTED_FORMS = {
    # text=auto, text git reads as text: CRLF becomes LF
    "evidence/cc-0/redirect.txt": (b"one\r\ntwo\r\n", b"one\ntwo\n"),
    "evidence/cc-0/mixed.txt": (b"one\r\ntwo\nthree\r\n", b"one\ntwo\nthree\n"),
    "evidence/cc-0/colour.txt": (
        b"\x1b[32mPASS\x1b[0m suite\r\n" * 5,
        b"\x1b[32mPASS\x1b[0m suite\n" * 5,
    ),
    "evidence/cc-0/ctrl-z-text.txt": (b"a" * 128 + b"\r\n\x01\x1a", b"a" * 128 + b"\n\x01\x1a"),
    # text=auto, what git reads as binary: committed as written
    "evidence/cc-0/zero.txt": (b"a\0b\r\n", b"a\0b\r\n"),
    "evidence/cc-0/progress.txt": (b"10%\r20%\r\ndone\r\n", b"10%\r20%\r\ndone\r\n"),
    "evidence/cc-0/control.txt": (b"\x01\x02\x03 abc\r\n", b"\x01\x02\x03 abc\r\n"),
    "evidence/cc-0/ctrl-z.txt": (b"a" * 127 + b"\r\n\x01\x1a", b"a" * 127 + b"\r\n\x01\x1a"),
    # text=auto over an index copy that already holds CR: committed as written
    "evidence/cc-0/legacy-crlf.txt": (b"one\r\ntwo\r\n", b"one\r\ntwo\r\n"),
    "evidence/cc-0/legacy-mixed.txt": (b"one\r\ntwo\r\n", b"one\r\ntwo\r\n"),
    # the attributes the repository's own rules give
    "evidence/cc-0/text-set.txt": (b"one\r\ntwo\r\n", b"one\ntwo\n"),  # `text`, added below
    "evidence/metrics/runs/cc118-b1.json": (b'{"a": 1}\r\n', b'{"a": 1}\n'),  # eol=crlf
    "evidence/metrics/runs/cc118-b2.json": (b'{"a": 1}\r\n{"b": 2}\n', b'{"a": 1}\n{"b": 2}\n'),
    "evidence/cc-159/e2e-post.txt": (b"one\r\ntwo\r\n", b"one\r\ntwo\r\n"),  # -text
    "evidence/cc-0/plot.png": (b"one\r\ntwo\r\n", b"one\r\ntwo\r\n"),  # binary
    "evidence/cc-0/plain.txt": (b"already LF\n", b"already LF\n"),
}
LEGACY = {
    "evidence/cc-0/legacy-crlf.txt": b"one\r\ntwo\r\n",
    "evidence/cc-0/legacy-mixed.txt": b"one\r\ntwo\n",
}


@pytest.fixture(scope="module")
def committed(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, bytes]]:
    """One repository holding this repository's .gitattributes and every file above, and what
    `committed_bytes` said of each before git had seen it. core.autocrlf off, so only the
    attributes decide; core.safecrlf on, as Git for Windows ships it, so a mixed file is
    committed only by saying so."""
    path = tmp_path_factory.mktemp("committed")
    git(path, "init", "-q", "-b", "main")
    for key, value in (
        ("user.email", "t@example.com"),
        ("user.name", "t"),
        ("core.autocrlf", "false"),
        ("core.safecrlf", "true"),
    ):
        git(path, "config", key, value)
    rules = (ROOT / ".gitattributes").read_bytes()
    pinned_as_written = "".join(f"{rel} -text\n" for rel in LEGACY).encode()
    (path / ".gitattributes").write_bytes(rules + pinned_as_written)
    for rel, data in LEGACY.items():  # committed as written, then text=auto again
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_bytes(data)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "legacy copies")
    (path / ".gitattributes").write_bytes(rules + b"evidence/cc-0/text-set.txt text\n")
    git(path, "commit", "-q", "-am", "attributes")
    before = {}
    for rel, (data, _) in COMMITTED_FORMS.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_bytes(data)
        before[rel] = closure.committed_bytes(path, rel)
    git(path, "-c", "core.safecrlf=false", "add", "-A")
    git(path, "commit", "-q", "-m", "transcripts")
    return path, before


def blob(repo: Path, rel: str) -> bytes:
    return subprocess.run(
        ["git", "show", f"HEAD:{rel}"], cwd=repo, capture_output=True, check=True
    ).stdout


@pytest.mark.parametrize("rel", list(COMMITTED_FORMS))
def test_evidence_hashes_in_the_form_git_commits_it(
    committed: tuple[Path, dict[str, bytes]], rel: str
) -> None:
    repo, before = committed
    data, form = COMMITTED_FORMS[rel]
    assert (repo / rel).read_bytes() == data  # the working copy is as written after the commit
    assert blob(repo, rel) == form  # what git committed
    assert before[rel] == form  # recorded before git had seen it
    assert closure.committed_bytes(repo, rel) == form  # and after


def crlf_record(rel: str, digest: str) -> dict[str, Any]:
    """A whole record whose row evidence, mutation check and post-merge run are all `rel`."""
    entry = {"path": rel, "sha256": digest}
    made = {
        "id": "AC1",
        "status": "PASS",
        "command": "pytest",
        "expected": "passes",
        "observed": "passed",
        "evidence": [entry],
        "tested_head": FAKE,
        "affects": [rel],
        "new_tests": ["test_x"],
        "mutation": entry,
        "reviewer": "gate2.txt",
    }
    return {"required": ["AC1"], "row": [made], "post_merge": {"e2e": entry, "main_head": FAKE}}


def test_a_row_whose_evidence_is_crlf_on_disk_and_lf_in_git_closes_on_its_committed_pin(
    committed: tuple[Path, dict[str, bytes]],
) -> None:
    repo, _ = committed
    rel = "evidence/cc-0/redirect.txt"
    disk, form = (repo / rel).read_bytes(), blob(repo, rel)
    assert b"\r\n" in disk and b"\r" not in form
    assert blocked(repo, crlf_record(rel, hashlib.sha256(form).hexdigest())) == []
    found = blocked(repo, crlf_record(rel, hashlib.sha256(disk).hexdigest()))
    assert sorted(found) == [
        f"AC1: evidence {rel} changed since it was recorded",
        f"AC1: evidence {rel} changed since it was recorded",
        f"post_merge: evidence {rel} changed since it was recorded",
    ]


def test_the_playbooks_pin_recipe_prints_the_hash_closure_checks(
    committed: tuple[Path, dict[str, bytes]],
) -> None:
    repo, _ = committed
    text = (ROOT / "docs" / "playbooks" / "run-slice.md").read_text("utf-8")
    e2e = text.split("\n## 6.", 1)[1].split("\n## ", 1)[0]
    recipes = [span for span in e2e.split("`")[1::2] if "sha256sum" in span]
    assert len(recipes) == 1, recipes
    *producer, last = recipes[0].split("|")
    assert last.strip() == "sha256sum" and len(producer) == 1, recipes[0]
    rel = "evidence/cc-0/redirect.txt"
    argv = [arg.replace("<path>", rel) for arg in producer[0].split()]
    printed = subprocess.run(argv, cwd=repo, capture_output=True, check=True).stdout
    digest = hashlib.sha256(printed).hexdigest()
    assert digest != hashlib.sha256((repo / rel).read_bytes()).hexdigest()  # CRLF on disk
    assert blocked(repo, crlf_record(rel, digest)) == []


def test_where_git_cannot_answer_the_working_copy_is_hashed(tmp_path: Path) -> None:
    (tmp_path / "e2e-post.txt").write_bytes(b"one\r\ntwo\r\n")  # not in any repository
    assert closure.committed_bytes(tmp_path, "e2e-post.txt") == b"one\r\ntwo\r\n"
