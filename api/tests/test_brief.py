"""The phase brief: it opens with the two status commands, and it refuses to start a phase on
criteria that differ from the ones approved at pre-flight."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

import pytest
from docs_helpers import backticked, section

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import brief  # noqa: E402
import closure  # noqa: E402

DESCRIPTION = "Why. Context.\nAC1. The thing works.\nAC2. It fails closed.\nTC1. A test.\nDecisions"
OWNER, AGENT = "owner-account", "agent-account"
CREATED = "2026-11-25T09:00:00.000-0600"  # the ticket's creation, by the owner (run_main)
HISTORY_PAGE = 2  # Jira hands back a page of changelog per call; small, so paging is exercised


def person(account: str) -> dict[str, str]:
    return {"accountId": account, "displayName": account.split("-")[0].title()}


def edit(account: str, when: str, field: str = "description") -> dict[str, Any]:
    """One changelog entry: `account` changed `field` at `when`."""
    return {
        "created": when,
        "author": person(account),
        "items": [{"field": field, "fieldId": field}],
    }


@pytest.fixture
def signed_in() -> dict[str, str]:
    """Jira's /myself: the account the scripts sign in as, the agent's unless a test says so."""
    return person(AGENT)


@pytest.fixture(autouse=True)
def history(monkeypatch: pytest.MonkeyPatch, signed_in: dict[str, str]) -> list[dict[str, Any]]:
    """The ticket's changelog, oldest first, faked at the HTTP call, and the owner's account id:
    no test reaches Jira. Empty, the description was never edited, so its creator edited it last.
    A read honours startAt and maxResults one page at a time, as Jira does."""
    entries: list[dict[str, Any]] = []

    def api(method: str, path: str, body: object = None) -> dict[str, Any]:
        if method == "GET" and path == "/myself":
            return signed_in
        assert method == "GET" and "/changelog?" in path, path
        query = urllib.parse.parse_qs(path.split("?", 1)[1])
        start = int(query.get("startAt", ["0"])[0])
        size = min(int(query.get("maxResults", ["50"])[0]), HISTORY_PAGE)
        page = entries[start : start + size]
        last = start + size >= len(entries)
        return {"values": page, "startAt": start, "total": len(entries), "isLast": last}

    monkeypatch.setattr(brief.jira_fetch, "_api", api)
    monkeypatch.setenv("JIRA_OWNER_ACCOUNT_ID", OWNER)
    return entries


def approved(text: object = DESCRIPTION, **extra: Any) -> dict[str, Any]:
    return {
        "approved_ids": closure.required_ids(closure.adf_text(text)),
        "approved_sha256": closure.criteria_fingerprint(text),
        **extra,
    }


def amendment(text: str) -> dict[str, Any]:
    return {
        "id": "AC3",
        "date": "2026-11-26",
        "owner": "owner",
        "reason": "added on the owner's instruction",
        "destination": "this ticket",
        "criteria_sha256": closure.criteria_fingerprint(text),
        "approved_ids": closure.required_ids(closure.adf_text(text)),
    }


def test_the_approved_criteria_pass() -> None:
    assert brief.compare(approved(), DESCRIPTION, "gate2") == []


def test_editing_a_paragraph_that_is_not_a_criterion_passes() -> None:
    assert brief.compare(approved(), DESCRIPTION.replace("Context.", "More."), "gate1") == []


def test_a_criterion_added_in_jira_without_an_amendment_fails() -> None:
    live = DESCRIPTION + "\nAC3. A new one."
    problems = brief.compare(approved(), live, "gate1")
    assert any("AC3" in p and "not approved" in p for p in problems)


def test_a_criterion_removed_in_jira_without_an_amendment_fails() -> None:
    live = DESCRIPTION.replace("AC2. It fails closed.\n", "")
    assert any("AC2" in p and "gone" in p for p in brief.compare(approved(), live, "gate1"))


def test_a_criterion_reworded_with_its_id_unchanged_fails() -> None:
    live = DESCRIPTION.replace("It fails closed.", "It fails open.")
    assert closure.required_ids(live) == closure.required_ids(DESCRIPTION)
    problems = brief.compare(approved(), live, "implement")
    assert any("text changed" in p for p in problems)


def test_an_amendment_naming_the_new_fingerprint_lets_the_change_through() -> None:
    live = DESCRIPTION + "\nAC3. A new one."
    assert brief.compare(approved(amendment=[amendment(live)]), live, "gate2") == []


def test_a_reapproval_must_list_exactly_the_live_ids() -> None:
    live = DESCRIPTION + "\nAC3. A new one."
    short = {**amendment(live), "approved_ids": ["AC1", "AC2", "TC1"]}  # leaves out AC3
    assert brief.compare(approved(amendment=[short]), live, "gate2") != []
    missing = {k: v for k, v in amendment(live).items() if k != "approved_ids"}
    assert brief.compare(approved(amendment=[missing]), live, "gate2") != []


def test_an_amendment_for_other_text_does_not() -> None:
    live = DESCRIPTION + "\nAC3. A new one."
    stale = amendment(DESCRIPTION + "\nAC3. Something else.")
    assert brief.compare(approved(amendment=[stale]), live, "gate2") != []


def test_preflight_may_start_with_nothing_approved_and_no_later_phase_may() -> None:
    assert brief.compare(None, DESCRIPTION, "preflight") == []
    for phase in ("implement", "gate1", "gate2", "final"):
        assert brief.compare(None, DESCRIPTION, phase) != [], phase


@pytest.mark.parametrize("phase", brief.PHASES)
def test_every_brief_opens_with_the_two_status_commands(phase: str) -> None:
    text = brief.brief(phase, "CC-9", [], "evidence/slice-6/cc-9")
    head = text.splitlines()[1:3]
    assert [line.strip() for line in head] == brief.status_commands("CC-9")


def test_the_status_commands_name_the_ticket_and_its_closure_file() -> None:
    fetch, check = brief.status_commands("CC-9")
    assert fetch.endswith("jira_fetch.py issue CC-9 --md")
    assert "evidence/closure/CC-9.toml" in check and check.endswith("--pre-merge")


def contradiction(text: str) -> bool:
    return "list each contradiction" in " ".join(text.split())


def test_the_gate_2_brief_asks_for_a_contradiction_read_when_a_rule_file_changes() -> None:
    text = brief.brief("gate2", "CC-9", ["CLAUDE.md", "api/src/ask.py"], "e")
    assert contradiction(text) and "CLAUDE.md" in text


def test_the_gate_2_brief_omits_it_for_a_change_to_api_src_only() -> None:
    assert not contradiction(brief.brief("gate2", "CC-9", ["api/src/ask.py"], "e"))


def test_the_gate_2_brief_asks_for_it_when_git_cannot_list_the_change() -> None:
    assert contradiction(brief.brief("gate2", "CC-9", None, "e"))


@pytest.mark.parametrize("phase", ["preflight", "implement", "gate1", "final"])
def test_no_other_phase_asks_for_the_contradiction_read(phase: str) -> None:
    assert not contradiction(brief.brief(phase, "CC-9", ["CLAUDE.md"], "e"))


def test_the_gate_2_brief_reads_an_empty_diff_as_no_rule_file_touched() -> None:
    # only the final brief reads an empty branch diff as unknown (merged already?)
    text = brief.brief("gate2", "CC-9", [], "e")
    assert not contradiction(text) and "merged already" not in text


def test_only_the_gate_2_brief_sends_the_bug_pass_to_the_cold_agent() -> None:
    assert brief.COLD in brief.brief("gate2", "CC-9", [], "e")
    for phase in ("preflight", "implement", "gate1", "final"):
        assert brief.COLD not in brief.brief(phase, "CC-9", [], "e"), phase


def runs_e2e(text: str) -> bool:
    return "Run make eval and make demo" in " ".join(text.split())


@pytest.mark.parametrize("after_merge", [False, True])
def test_the_final_brief_prescribes_no_e2e_for_a_change_touching_no_e2e_path(
    after_merge: bool,
) -> None:
    changed = ["docs/playbooks/run-slice.md", "scripts/brief.py", "api/tests/test_brief.py"]
    text = brief.brief("final", "CC-9", changed, "e", after_merge=after_merge)
    assert not runs_e2e(text) and "No E2E is owed" in text and "closure.E2E_PATHS" in text


@pytest.mark.parametrize("after_merge", [False, True])
@pytest.mark.parametrize("path", ["api/src/ask.py", "Makefile", "uv.lock", "web/src/App.tsx"])
def test_the_final_brief_prescribes_the_e2e_for_a_change_touching_an_e2e_path(
    path: str, after_merge: bool
) -> None:
    text = brief.brief("final", "CC-9", ["CLAUDE.md", path], "e", after_merge=after_merge)
    assert runs_e2e(text) and "No E2E is owed" not in text and path in text
    assert f"({path})." in " ".join(text.split())  # one path: no "and 0 more"


@pytest.mark.parametrize("after_merge", [False, True])
def test_the_final_brief_prescribes_the_e2e_when_git_cannot_list_the_change(
    after_merge: bool,
) -> None:
    text = brief.brief("final", "CC-9", None, "e", after_merge=after_merge)
    assert runs_e2e(text) and "git could not list the change" in text


@pytest.mark.parametrize("after_merge", [False, True])
@pytest.mark.parametrize(
    "path",
    ["web", "Makefile.bak", "api/src_old/ask.py", "evals", "docs/web/map.md", "uv.lock.orig"],
)
def test_the_final_brief_reads_a_lookalike_of_an_e2e_path_as_no_e2e_path(
    path: str, after_merge: bool
) -> None:
    text = brief.brief("final", "CC-9", ["CLAUDE.md", path], "e", after_merge=after_merge)
    assert not runs_e2e(text) and "No E2E is owed" in text


def test_after_the_merge_the_final_brief_prescribes_no_e2e_for_an_empty_change() -> None:
    text = brief.brief("final", "CC-9", [], "e", after_merge=True)  # nothing merged under E2E
    assert not runs_e2e(text) and "No E2E is owed" in text


def test_before_the_merge_an_empty_branch_diff_asks_for_the_fix_before_any_run() -> None:
    # a merged branch shows the same empty diff as one that changed nothing: neither is a run
    text = brief.brief("final", "CC-9", [], "e")
    assert not runs_e2e(text) and "No E2E is owed" not in text
    assert "no change against its base" in text
    assert "  uv run python scripts/brief.py final CC-9 --after-merge\n" in text
    assert max(map(len, text.splitlines())) < 100


@pytest.mark.parametrize("base", ["origin/main", "main"])
def test_after_the_merge_a_fix_to_make_first_prescribes_it_and_no_run(base: str) -> None:
    wait = f"{base} does not hold evidence/closure/CC-9.toml; if its PR merged, bring it up to date"
    text = brief.brief("final", "CC-9", None, "e", after_merge=True, wait=wait, base=base)
    again = "uv run python scripts/brief.py final CC-9 --after-merge"
    again += "" if base == "origin/main" else " --base main"
    assert not runs_e2e(text) and "No E2E is owed" not in text
    assert f"  {again}\n" in text and "does not hold evidence/closure/CC-9.toml" in text
    assert max(map(len, text.splitlines())) < 100


def test_a_fix_to_make_first_never_hides_an_e2e_path_the_change_touches() -> None:
    text = brief.brief("final", "CC-9", ["api/src/ask.py"], "e", after_merge=True, wait="x")
    assert runs_e2e(text) and "api/src/ask.py" in text


@pytest.mark.parametrize("after_merge", [False, True])
def test_the_not_owed_final_brief_names_its_evidence_file_and_the_post_merge_brief(
    after_merge: bool,
) -> None:
    text = brief.brief("final", "CC-9", ["CLAUDE.md"], "e/cc-9", after_merge=after_merge)
    stage = "post" if after_merge else "pre"
    assert f"e/cc-9/check-{stage}.txt" in text and "e2e-" not in text
    # before the merge one branch cannot answer for the ticket's merges: it points to that brief
    assert ("final CC-9 --after-merge" in text) is not after_merge
    assert "after the merge." not in text


@pytest.mark.parametrize("after_merge", [False, True])
def test_the_owed_line_names_the_first_e2e_path_and_counts_the_rest(after_merge: bool) -> None:
    changed = ["CLAUDE.md", *(f"data/raw/acs/t{n}.json" for n in range(4000))]
    text = brief.brief("final", "CC-9", changed, "e", after_merge=after_merge)
    assert runs_e2e(text) and "data/raw/acs/t0.json and 3999 more" in text
    assert "t1.json" not in text and max(map(len, text.splitlines())) < 120


def test_the_playbook_names_the_e2e_transcripts_the_owed_final_brief_prints() -> None:
    # run-slice.md section 6 names them in its cc-N form; the brief prints them for a real key.
    # Each side is read from its own file, so a change to either alone fails here.
    playbook = (ROOT / "docs" / "playbooks" / "run-slice.md").read_text("utf-8")
    six = section(playbook, "## 6. ")
    named = [p for p in backticked(six) if p.startswith("evidence/") and p.endswith(".txt")]
    rerun = [p for p in backticked(six) if p.startswith("-r")]
    folder = brief.evidence_dir("CC-0")  # a key with no folder yet, as a new ticket's is
    printed: dict[bool, str] = {}
    for after_merge in (False, True):
        text = brief.brief("final", "CC-0", ["api/src/ask.py"], folder, after_merge=after_merge)
        (path,) = {w.rstrip(".,;") for w in text.split() if w.startswith(f"{folder}/")}
        assert runs_e2e(text), text
        printed[after_merge] = path
    # before the merge, then after it: the order section 6 names them in
    assert printed[False] != printed[True], printed
    assert [p.replace("cc-N", "cc-0") for p in named] == [printed[False], printed[True]], named
    # each re-run gets its own file, with the suffixes the playbook names in order (-r2, -r3 ...)
    taken = {printed[False].rsplit("/", 1)[1]}
    stem = printed[False].removesuffix(".txt")
    assert len(rerun) >= 2, rerun  # the count goes on past the first re-run
    for suffix in rerun:
        text = brief.brief("final", "CC-0", ["api/src/ask.py"], folder, existing=taken)
        assert f"{stem}{suffix}.txt" in text.split(), (suffix, text)
        taken.add(f"{stem}{suffix}.txt".rsplit("/", 1)[1])
    # the PR template's pre-PR transcript is the playbook's
    template = (ROOT / ".github" / "pull_request_template.md").read_text("utf-8").splitlines()
    marked = [ln.split(":", 1)[1].strip() for ln in template if ln.startswith("# transcript:")]
    assert marked == named[:1], (marked, named)


def final_sentences(changed: list[str], *, after_merge: bool) -> list[str]:
    text = brief.brief("final", "CC-0", changed, "e/cc-0", after_merge=after_merge)
    return [s for s in " ".join(text.split()).split(". ") if s]


@pytest.mark.parametrize("after_merge", [False, True])
@pytest.mark.parametrize("changed", [["api/src/ask.py"], ["CLAUDE.md"]])
def test_every_command_after_the_first_appends_to_the_final_transcript(
    changed: list[str], after_merge: bool
) -> None:
    # one ">" per command empties the file the command before it wrote
    (said,) = [s for s in final_sentences(changed, after_merge=after_merge) if "Redirect" in s]
    operators = [w.rstrip(",;") for w in said.split() if w.rstrip(",;") in (">", ">>")]
    assert operators == [">", ">>"] and "first with >" in said, said


def test_after_the_merge_the_closure_checks_output_stays_out_of_the_transcript_closure_pins() -> (
    None
):
    # closure pins the post-merge transcript (post_merge.e2e): output added to it moves its hash
    said = final_sentences(["api/src/ask.py"], after_merge=True)
    redirect = next(i for i, s in enumerate(said) if "Redirect every command's output" in s)
    checks = [i for i, s in enumerate(said) if "closure check above without --pre-merge" in s]
    assert checks and all(i > redirect for i in checks), said  # not one of "every command"
    for i in checks:
        assert "e/cc-0/" not in said[i] and "terminal" in said[i], said[i]


def test_the_final_brief_reads_the_branch_diff_and_after_the_merge_what_was_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = closure.criteria_fingerprint(DESCRIPTION)
    manifest = f'approved_ids = ["AC1", "AC2", "TC1"]\napproved_sha256 = "{sha}"\n'
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    asked: list[str] = []
    monkeypatch.setattr(
        brief, "merged_files", lambda key, m, base: asked.append(key) or ([], "", False)
    )
    assert run_main(tmp_path, monkeypatch, fields, manifest, "final", "CC-9") == 0
    out = capsys.readouterr().out  # changed_files: [], which before the merge is unknown
    assert asked == [] and not runs_e2e(out) and "no change against its base" in out
    # git failed: the run stays owed (fail safe); a fix the reader makes first: no run yet
    for why, fix, runs in [("", False, True), ("git broke", False, True), ("fetch", True, False)]:
        monkeypatch.setattr(brief, "merged_files", lambda key, m, base, w=(why, fix): (None, *w))
        argv = ("final", "CC-9", "--after-merge")
        assert run_main(tmp_path, monkeypatch, fields, manifest, *argv) == 0
        out = capsys.readouterr().out
        assert runs_e2e(out) is runs and (why or "git could not list the change") in out


def test_the_main_command_stops_with_no_brief_when_the_criteria_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "evidence" / "closure").mkdir(parents=True)
    manifest = tmp_path / "evidence" / "closure" / "CC-9.toml"
    manifest.write_text(
        'approved_ids = ["AC1", "AC2", "TC1"]\n'
        f'approved_sha256 = "{closure.criteria_fingerprint(DESCRIPTION)}"\n',
        encoding="utf-8",
    )
    live = {
        "type": "doc",
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": line}]}
            for line in (DESCRIPTION + "\nAC3. New.").splitlines()
        ],
    }
    monkeypatch.setattr(brief, "ROOT", tmp_path)
    monkeypatch.setattr(brief.jira_fetch, "load_env", lambda root=None: None)
    monkeypatch.setattr(brief.jira_fetch, "_issue", lambda key: {"fields": {"description": live}})
    monkeypatch.setattr(sys, "argv", ["brief.py", "gate1", "cc-9"])
    assert brief.main() == 1
    captured = capsys.readouterr()
    assert "CC-9 gate1 brief" not in captured.out and "AC3" in captured.err


def doc(text: str) -> dict[str, Any]:
    paragraphs = [
        {"type": "paragraph", "content": [{"type": "text", "text": line}]}
        for line in text.splitlines()
    ]
    return {"type": "doc", "content": paragraphs}


def run_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, Any],
    manifest: str | None,
    *argv: str,
) -> int:
    (tmp_path / "evidence" / "closure").mkdir(parents=True, exist_ok=True)
    if manifest is not None:
        (tmp_path / "evidence" / "closure" / "CC-9.toml").write_text(manifest, encoding="utf-8")
    monkeypatch.setattr(brief, "ROOT", tmp_path)
    monkeypatch.setattr(brief.jira_fetch, "load_env", lambda root=None: None)
    issue = {"creator": person(OWNER), "created": CREATED, **fields}
    monkeypatch.setattr(brief.jira_fetch, "_issue", lambda key: {"fields": issue})
    monkeypatch.setattr(brief, "changed_files", lambda base: [])
    monkeypatch.setattr(sys, "argv", ["brief.py", *argv])
    return brief.main()


DONE = {"name": "Done", "statusCategory": {"key": "done"}}
OPEN = {"name": "In Progress", "statusCategory": {"key": "indeterminate"}}


def test_a_closed_ticket_stays_closed_and_its_record_is_read_as_it_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fields = {"status": DONE, "description": doc(DESCRIPTION)}
    monkeypatch.setattr(brief, "record_on", lambda key, base: True)
    assert run_main(tmp_path, monkeypatch, fields, None, "final", "CC-9", "--after-merge") == 1
    out = capsys.readouterr().out
    assert "brief." not in out and "no phase may start" in out and "stays closed" in out
    assert "evidence/closure/CC-9.toml --closed" in out
    assert "--pre-merge" not in out and "origin/main`)" in out  # run from a main checkout


def test_a_closed_ticket_with_no_record_on_main_points_at_jira(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fields = {"status": DONE, "description": doc(DESCRIPTION)}
    monkeypatch.setattr(brief, "record_on", lambda key, base: False)
    assert run_main(tmp_path, monkeypatch, fields, None, "gate1", "CC-9") == 1
    out = capsys.readouterr().out
    assert "closure.py check" not in out and "close comment is the record" in out


def test_a_closed_ticket_whose_base_git_cannot_read_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fields = {"status": DONE, "description": doc(DESCRIPTION)}
    monkeypatch.setattr(brief, "record_on", lambda key, base: None)
    assert run_main(tmp_path, monkeypatch, fields, None, "gate1", "CC-9") == 1
    out = capsys.readouterr().out
    assert "git cannot read origin/main" in out and "close comment is the record" not in out


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "docs" / "playbooks").mkdir(parents=True)
    (tmp_path / "docs" / "playbooks" / "old.md").write_text("rule\n", encoding="utf-8")
    (tmp_path / "evidence" / "closure").mkdir(parents=True)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    monkeypatch.setattr(brief, "ROOT", tmp_path)
    return tmp_path


def test_whether_main_holds_the_record_and_when_git_cannot_say(repo: Path) -> None:
    assert brief.record_on("CC-9", "main") is False
    (repo / "evidence" / "closure" / "CC-9.toml").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "record")
    assert brief.record_on("CC-9", "main") is True
    assert brief.record_on("CC-9", "no-such-ref") is None


def merge_ticket(
    repo: Path, *paths: str, record: str = 'ticket = "CC-9"\n', branch: str = "work"
) -> None:
    """Branch, commit CC-9's record (a TOML table with no rows unless given) and `paths`, and
    merge it into main with a merge commit."""
    git(repo, "checkout", "-q", "-b", branch)
    for rel in ("evidence/closure/CC-9.toml", *paths):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        text = record if rel.startswith("evidence/closure/") else "x\n"
        (repo / rel).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", branch)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", f"merge {branch}", branch)


def test_after_the_merge_a_ticket_that_merged_no_e2e_path_owes_none(repo: Path) -> None:
    merge_ticket(repo, "docs/playbooks/new.md", "scripts/brief.py")
    assert brief.merged_files("CC-9", {}, "main")[0] == []


def test_after_the_merge_a_ticket_that_merged_an_e2e_path_owes_the_run(repo: Path) -> None:
    merge_ticket(repo, "docs/playbooks/new.md", "api/src/ask.py")
    assert brief.merged_files("CC-9", {}, "main")[0] == ["api/src/ask.py"]


def test_after_the_merge_a_record_or_tested_head_not_on_main_is_unknown(repo: Path) -> None:
    assert brief.merged_files("CC-9", {}, "main")[0] is None  # the record is not on main
    merge_ticket(repo, "docs/playbooks/new.md")
    git(repo, "checkout", "-q", "-b", "later")
    (repo / "docs" / "playbooks" / "later.md").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "later")
    row = {"id": "AC1", "status": "PASS", "tested_head": git(repo, "rev-parse", "HEAD")}
    assert brief.merged_files("CC-9", {"row": [row]}, "main")[0] is None
    assert brief.merged_files("CC-9", {}, "no-such-ref")[0] is None


def test_after_the_merge_only_a_pass_rows_tested_head_must_be_on_main(repo: Path) -> None:
    merge_ticket(repo, "docs/playbooks/new.md")
    git(repo, "checkout", "-q", "-b", "later")
    (repo / "docs" / "playbooks" / "later.md").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "later")
    unmerged = git(repo, "rev-parse", "HEAD")
    rows = [
        {"id": "AC1", "status": status, "tested_head": unmerged} for status in ("NOT RUN", "FAIL")
    ]
    assert (
        brief.merged_files("CC-9", {"row": rows}, "main")[0] == []
    )  # no PASS: nothing to wait for


def test_why_main_cannot_yet_show_what_the_ticket_merged(repo: Path) -> None:
    unreadable, fix = brief.not_landed("CC-9", {}, "no-such-ref")
    assert "git cannot read no-such-ref" in unreadable and fix is False  # the run stays owed
    missing, fix = brief.not_landed("CC-9", {}, "main")
    assert "main does not hold evidence/closure/CC-9.toml" in missing and "git fetch" in missing
    assert fix is True
    merge_ticket(repo, "docs/playbooks/new.md")
    assert brief.not_landed("CC-9", {}, "main") == ("", False)
    git(repo, "checkout", "-q", "-b", "later")
    (repo / "docs" / "playbooks" / "later.md").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "later")
    head = git(repo, "rev-parse", "HEAD")
    row = {"id": "AC1", "status": "PASS", "tested_head": head}
    unmerged, fix = brief.not_landed("CC-9", {"row": [row]}, "main")
    assert f"main does not hold {head[:7]}" in unmerged and "git fetch" in unmerged and fix


@pytest.mark.parametrize("tested", [None, "", "HEAD", "not-a-hash"])
def test_a_pass_row_with_no_tested_head_is_a_fault_in_the_record_not_on_main(
    repo: Path, tested: str | None
) -> None:
    merge_ticket(repo, "docs/playbooks/new.md")
    row = {"id": "AC1", "status": "PASS"} | ({} if tested is None else {"tested_head": tested})
    why, fix = brief.not_landed("CC-9", {"row": [row]}, "main")
    assert "AC1" in why and "closure check" in why and fix
    assert "does not hold" not in why and "git fetch" not in why


def test_a_pass_row_naming_a_commit_git_never_saw_says_so(repo: Path) -> None:
    merge_ticket(repo, "docs/playbooks/new.md")
    row = {"id": "AC1", "status": "PASS", "tested_head": "deadbeef" * 5}
    why, fix = brief.not_landed("CC-9", {"row": [row]}, "main")
    assert "no commit deadbee" in why and "closure check" in why and fix
    assert "does not hold" not in why


def test_after_the_merge_an_earlier_merge_of_the_ticket_still_owes_the_run(repo: Path) -> None:
    # the ticket landed in two PRs: code at a tested head first, its record later
    git(repo, "checkout", "-q", "-b", "code")
    (repo / "api" / "src").mkdir(parents=True)
    (repo / "api" / "src" / "ask.py").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "code")
    tested = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge code", "code")
    merge_ticket(repo, "docs/playbooks/new.md")
    row = {"id": "AC1", "status": "PASS", "tested_head": tested}
    assert brief.merged_files("CC-9", {"row": [row]}, "main")[0] == ["api/src/ask.py"]


@pytest.mark.parametrize(
    ("merged", "owed"), [(None, True), ("docs/playbooks/new.md", False), ("api/src/ask.py", True)]
)
def test_the_post_merge_brief_owes_the_run_by_what_main_holds_of_the_ticket(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    merged: str | None,
    owed: bool,
) -> None:
    sha = closure.criteria_fingerprint(DESCRIPTION)
    manifest = f'approved_ids = ["AC1", "AC2", "TC1"]\napproved_sha256 = "{sha}"\n'
    if merged is not None:  # None: the record never reached main
        merge_ticket(repo, merged, record=manifest)  # the checkout's record is main's
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    argv = ("final", "CC-9", "--after-merge", "--base", "main")
    assert run_main(repo, monkeypatch, fields, manifest, *argv) == 0
    out = capsys.readouterr().out
    assert runs_e2e(out) is (owed and merged is not None)
    assert ("No E2E is owed" in out) is not owed
    # git listed nothing because main lacks the record: the brief says so, and how to fix it
    assert ("final CC-9 --after-merge --base main" in out) is (merged is None)
    assert ("git could not list" in out) is False
    assert ("does not hold evidence/closure/CC-9.toml" in out) is (merged is None)


@pytest.mark.parametrize(("path", "owed"), [("docs/playbooks/new.md", False), ("web/x.ts", True)])
def test_the_pre_merge_brief_owes_the_run_by_what_the_branch_changes(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    path: str,
    owed: bool,
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "work")
    sha = closure.criteria_fingerprint(DESCRIPTION)
    (repo / "evidence" / "closure" / "CC-9.toml").write_text(
        f'approved_ids = ["AC1", "AC2", "TC1"]\napproved_sha256 = "{sha}"\n', encoding="utf-8"
    )
    monkeypatch.setattr(brief.jira_fetch, "load_env", lambda root=None: None)
    issue = {"creator": person(OWNER), "created": CREATED, "status": OPEN}
    issue["description"] = doc(DESCRIPTION)
    monkeypatch.setattr(brief.jira_fetch, "_issue", lambda key: {"fields": issue})
    monkeypatch.setattr(sys, "argv", ["brief.py", "final", "CC-9", "--base", "main"])
    assert brief.main() == 0  # the branch's own diff, read by git: no fake
    out = capsys.readouterr().out
    assert runs_e2e(out) is owed and ("No E2E is owed" in out) is not owed


def test_a_non_ascii_path_in_the_change_is_read_whole(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    (repo / "docs" / "playbooks" / "Área.md").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "accent")
    assert brief.changed_files("main") == ["docs/playbooks/Área.md"]


@pytest.mark.parametrize("taken", [set(), {"gate2.txt", "gate2-cold.txt"}])
def test_a_rerun_brief_names_new_evidence_files_and_never_an_earlier_round(taken: set[str]) -> None:
    text = " ".join(brief.brief("gate2", "CC-9", [], "e", existing=taken).split())
    suffix = "" if not taken else "-r2"
    assert f"e/gate2{suffix}.txt" in text and f"e/gate2-cold{suffix}.txt" in text
    assert all(f"e/{name} " not in text and f"e/{name}." not in text for name in taken)
    assert f"the {brief.COLD} agent for the bug pass" in text


@pytest.mark.parametrize("suffix", ["", "-r2"])
def test_a_round_whose_bug_pass_is_written_sends_the_invariants_pass_to_that_round(
    suffix: str,
) -> None:
    # the bug pass writes its file first; the invariants pass, briefed after it, is the same round
    taken = {"gate2.txt", "gate2-cold.txt"} if suffix else set()
    taken.add(f"gate2-cold{suffix}.txt")
    text = " ".join(brief.brief("gate2", "CC-9", [], "e", existing=taken).split())
    later = "-r3" if suffix else "-r2"
    assert f"e/gate2{suffix}.txt" in text and f"e/gate2-cold{suffix}.txt" in text
    assert f"gate2{later}.txt" not in text and f"gate2-cold{later}.txt" not in text
    assert f"the {brief.COLD} agent for the bug pass" not in text  # it is not run twice


def test_the_printed_brief_names_the_round_after_the_files_in_the_evidence_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "evidence" / "slice-9" / "cc-9"
    folder.mkdir(parents=True)
    (folder / "gate1.txt").write_bytes(b"round one\n")
    sha = closure.criteria_fingerprint(DESCRIPTION)
    manifest = f'approved_ids = ["AC1", "AC2", "TC1"]\napproved_sha256 = "{sha}"\n'
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, manifest, "gate1", "CC-9") == 0
    out = capsys.readouterr().out
    assert "evidence/slice-9/cc-9/gate1-r2.txt" in out and "cc-9/gate1.txt" not in out


def test_a_third_round_is_r3() -> None:
    taken = {"gate1.txt", "gate1-r2.txt"}
    assert "e/gate1-r3.txt" in brief.brief("gate1", "CC-9", [], "e", existing=taken)


def test_a_rule_file_moved_out_of_the_rule_set_counts_as_a_rule_change(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    (repo / "docs" / "archive").mkdir()
    git(repo, "mv", "docs/playbooks/old.md", "docs/archive/old.md")
    git(repo, "commit", "-q", "-m", "move")
    changed = brief.changed_files("main")
    assert changed is not None and "docs/playbooks/old.md" in changed
    assert contradiction(brief.brief("gate2", "CC-9", changed, "e"))


def test_a_path_with_a_space_is_one_path(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    (repo / "docs" / "playbooks" / "two words.md").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "space")
    assert brief.changed_files("main") == ["docs/playbooks/two words.md"]


def table_row(first: str, second: str) -> dict[str, Any]:
    cell = lambda text: {"type": "tableCell", "content": [para(text)]}  # noqa: E731
    return {"type": "tableRow", "content": [cell(first), cell(second)]}


def para(text: str) -> dict[str, Any]:
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]}


def bullet(text: str, *subs: str) -> dict[str, Any]:
    nested = [{"type": "bulletList", "content": [bullet(s) for s in subs]}] if subs else []
    return {"type": "listItem", "content": [para(text), *nested]}


SHAPES = {
    "a table cell": lambda v: {
        "type": "doc",
        "content": [{"type": "table", "content": [table_row("AC1", f"p95 under {v} seconds")]}],
    },
    "a sub-bullet": lambda v: {
        "type": "doc",
        "content": [{"type": "bulletList", "content": [bullet("AC1. Latency", f"under {v}s")]}],
    },
    "a hard break": lambda v: {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "AC1. Latency"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": f"under {v}s"},
                ],
            }
        ],
    },
    "the paragraph under an id heading": lambda v: {
        "type": "doc",
        "content": [
            {
                "type": "heading",
                "attrs": {"level": 3},
                "content": [{"type": "text", "text": "AC1"}],
            },
            para(f"p95 under {v} seconds"),
            {
                "type": "heading",
                "attrs": {"level": 3},
                "content": [{"type": "text", "text": "Notes"}],
            },
            para("not a criterion"),
        ],
    },
}


@pytest.mark.parametrize("shape", SHAPES)
def test_rewording_any_part_of_a_criterion_moves_the_fingerprint(shape: str) -> None:
    before, after = SHAPES[shape]("20"), SHAPES[shape]("200")
    assert closure.required_ids(closure.adf_text(before)) == ["AC1"]
    assert closure.criteria_fingerprint(before) != closure.criteria_fingerprint(after)
    assert brief.compare(approved(before), before, "gate1") == []  # compare reads the document
    assert brief.compare(approved(before), after, "gate1") != []


def test_preflight_records_the_fingerprint_of_the_document_it_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = SHAPES["a table cell"]("20")
    fields = {"status": OPEN, "description": live}
    assert run_main(tmp_path, monkeypatch, fields, None, "preflight", "CC-9") == 0
    out = capsys.readouterr().out
    assert f'approved_sha256 = "{closure.criteria_fingerprint(live)}"' in out


def test_a_paragraph_after_a_paragraph_criterion_is_not_part_of_it() -> None:
    before = {"type": "doc", "content": [para("AC1. It works."), para("Decisions: one.")]}
    after = {"type": "doc", "content": [para("AC1. It works."), para("Decisions: two.")]}
    assert closure.criteria_fingerprint(before) == closure.criteria_fingerprint(after)


def test_a_heading_section_ends_at_the_next_heading() -> None:
    before, after = (
        SHAPES["the paragraph under an id heading"]("20"),
        SHAPES["the paragraph under an id heading"]("20"),
    )
    after["content"][3] = para("edited, still not a criterion")
    assert closure.criteria_fingerprint(before) == closure.criteria_fingerprint(after)


def test_a_plain_paragraph_description_keeps_its_line_fingerprint() -> None:
    assert closure.criteria_fingerprint(doc(DESCRIPTION)) == closure.criteria_fingerprint(
        DESCRIPTION
    )


@pytest.mark.parametrize("missing", ["date", "owner", "reason", "destination"])
def test_an_incomplete_amendment_does_not_let_new_criteria_through(missing: str) -> None:
    live = DESCRIPTION + "\nAC3. A new one."
    row = amendment(live)
    del row[missing]
    assert brief.compare(approved(amendment=[row]), live, "gate2") != []


def test_a_manifest_that_is_not_toml_stops_with_a_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, "approved_ids = [", "gate1", "CC-9") == 1
    assert "cannot be read" in capsys.readouterr().err


def test_after_merge_belongs_to_the_final_phase_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    with pytest.raises(SystemExit) as stopped:
        run_main(tmp_path, monkeypatch, fields, None, "gate1", "CC-9", "--after-merge")
    assert stopped.value.code == 2


def test_an_open_ticket_is_judged_before_the_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = closure.criteria_fingerprint(DESCRIPTION)
    manifest = f'approved_ids = ["AC1", "AC2", "TC1"]\napproved_sha256 = "{sha}"\n'
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, manifest, "gate1", "CC-9") == 0
    out = capsys.readouterr().out
    assert "CC-9 gate1 brief." in out and "CC-9.toml --pre-merge" in out


def test_a_record_from_before_approval_stops_and_prints_what_to_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, 'ticket = "CC-9"\n', "gate1", "CC-9") == 1
    out = capsys.readouterr().out
    assert "brief." not in out
    assert 'approved_ids = ["AC1", "AC2", "TC1"]' in out
    assert f'approved_sha256 = "{closure.criteria_fingerprint(DESCRIPTION)}"' in out


def test_the_same_criteria_in_a_different_order_fail_and_say_so() -> None:
    live = "Why. Context.\nAC2. It fails closed.\nAC1. The thing works.\nTC1. A test.\nDecisions"
    problems = brief.compare(approved(), live, "gate1")
    assert any("different order" in p for p in problems)


def test_the_fingerprint_ignores_how_a_criterion_is_spaced_and_nothing_else() -> None:
    respaced = DESCRIPTION.replace("AC1. The thing works.", "AC1.  The thing\tworks.  ")
    assert closure.criteria_fingerprint(respaced) == closure.criteria_fingerprint(DESCRIPTION)
    assert brief.compare(approved(), respaced, "gate1") == []


def test_the_change_is_read_from_git_and_an_unknown_base_is_not_an_empty_change() -> None:
    assert brief.changed_files("HEAD") == []
    assert brief.changed_files("no-such-ref-for-the-brief-test") is None


def test_the_contradiction_trigger_covers_exactly_the_files_the_doc_budget_counts() -> None:
    import check_budgets

    counted = {
        p.relative_to(ROOT).as_posix()
        for pattern in check_budgets.DOC_PATTERNS
        for p in ROOT.glob(pattern)
        if p.is_file()
    }
    assert {".cursor/rules/00-guardrails.mdc", ".claude/skills/run-slice/SKILL.md"} <= counted
    assert all(check_budgets.is_prescriptive(rel) for rel in counted)
    for rel in ("api/src/ask.py", "docs/ARCHITECTURE.md", ".claude/agents/gate2-cold.md"):
        assert not check_budgets.is_prescriptive(rel), rel
    # a `*` stops at a `/`, as the glob that counts the lines does
    for rel in ("docs/playbooks/archive/old.md", ".claude/skills/a/b/SKILL.md", "x/AGENTS.md"):
        assert not check_budgets.is_prescriptive(rel), rel
    # a path that is only a pattern's leading directories is not one of its files
    for rel in ("docs/playbooks", ".claude/skills/run-slice"):
        assert not check_budgets.is_prescriptive(rel), rel


# --------------------------------------------------------------------------
# The owner's approval, and the one Blocked comment


SHA = closure.criteria_fingerprint(DESCRIPTION)
RECORDED = f'approved_ids = ["AC1", "AC2", "TC1"]\napproved_sha256 = "{SHA}"\n'
APPROVAL = {"date": "2026-11-26", "owner": "owner", "criteria_sha256": SHA}


def approval_toml(**fields: str) -> str:
    return "[[approval]]\n" + "".join(f'{k} = "{v}"\n' for k, v in fields.items())


PAGE = 50  # Jira hands back at most a page of comments per call, whatever maxResults asks


def jira_comment(
    text: str, author: str = OWNER, when: str = "2026-11-27T09:00:00.000-0600", by: str = ""
) -> dict[str, Any]:
    """A comment as Jira returns it: `author` wrote it at `when`; `by` edited it last."""
    who, editor = person(author), person(by or author)
    body = brief.jira_transition._comment_body(text)
    return {**body, "author": who, "updateAuthor": editor, "created": when, "updated": when}


@pytest.fixture
def written() -> list[dict[str, Any]]:
    """Comments already on the ticket, ahead of what the brief posts."""
    return []


@pytest.fixture
def comments(monkeypatch: pytest.MonkeyPatch, written: list[dict[str, Any]]) -> list[str]:
    """Jira's comments on the ticket, oldest first, faked at the two calls that read and write
    them: no test may reach the real ticket. A read honours startAt, maxResults and
    orderBy=-created, one page at a time, as Jira does. What the brief posts, the agent wrote;
    any other read goes to the changelog fake."""
    posted: list[str] = []
    changelog = brief.jira_fetch._api

    def api(method: str, path: str, body: object = None) -> dict[str, Any]:
        if "/changelog?" in path or path == "/myself":
            return changelog(method, path, body)
        assert method == "GET" and "/comment?" in path, path
        query = urllib.parse.parse_qs(path.split("?", 1)[1])
        rows = written + [jira_comment(t, AGENT, "2026-11-28T09:00:00.000-0600") for t in posted]
        if query.get("orderBy") == ["-created"]:
            rows = rows[::-1]
        start = int(query.get("startAt", ["0"])[0])
        size = min(int(query.get("maxResults", ["50"])[0]), PAGE)
        return {"comments": rows[start : start + size], "total": len(rows), "startAt": start}

    monkeypatch.setattr(brief.jira_fetch, "_api", api)
    monkeypatch.setattr(
        brief.jira_transition, "_add_comment", lambda key, text: posted.append(text)
    )
    return posted


def implement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manifest: str, live: str = DESCRIPTION
) -> int:
    fields = {"status": OPEN, "description": doc(live)}
    return run_main(tmp_path, monkeypatch, fields, manifest, "implement", "CC-9")


def test_the_implement_brief_without_an_approval_row_exits_non_zero_and_prints_no_brief(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    comments: list[str],
    written: list[dict[str, Any]],
) -> None:
    written.append(jira_comment("Approved: as written."))  # so the row is all that is missing
    assert implement(tmp_path, monkeypatch, RECORDED) == 1
    assert "implement brief." not in capsys.readouterr().out
    assert len(comments) == 1 and comments[0].startswith("Blocked: CC-9 implement brief")


def test_the_implement_brief_with_the_owners_approval_prints_and_posts_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    comments: list[str],
    written: list[dict[str, Any]],
) -> None:
    written.append(jira_comment("Approved: as written."))
    assert implement(tmp_path, monkeypatch, RECORDED + approval_toml(**APPROVAL)) == 0
    assert "CC-9 implement brief." in capsys.readouterr().out
    assert comments == []


@pytest.mark.parametrize(
    "rows",
    [
        approval_toml(**{k: v for k, v in APPROVAL.items() if k != "date"}),
        approval_toml(**{k: v for k, v in APPROVAL.items() if k != "owner"}),
        approval_toml(**{k: v for k, v in APPROVAL.items() if k != "criteria_sha256"}),
        approval_toml(**{**APPROVAL, "date": "today"}),
        approval_toml(**{**APPROVAL, "criteria_sha256": "0" * 64}),
        approval_toml(**APPROVAL).replace("[[approval]]", "[approval]"),
        'approval = ["owner approved"]\n',
    ],
    ids=["no-date", "no-owner", "no-sha", "bad-date", "other-text", "one-table", "a-string"],
)
def test_an_approval_that_is_not_whole_or_names_other_criteria_does_not_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    comments: list[str],
    written: list[dict[str, Any]],
    rows: str,
) -> None:
    written.append(jira_comment("Approved: as written."))  # so the row is all that is wrong
    # a bare key must come before any [table] in TOML
    manifest = rows + RECORDED if rows.startswith("approval =") else RECORDED + rows
    assert implement(tmp_path, monkeypatch, manifest) == 1


def test_a_blocked_agent_posts_one_comment_however_often_it_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comments: list[str]
) -> None:
    for _ in range(3):
        assert implement(tmp_path, monkeypatch, RECORDED) == 1
    assert len(comments) == 1


def test_criteria_that_moved_block_implement_with_their_own_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comments: list[str]
) -> None:
    assert implement(tmp_path, monkeypatch, RECORDED) == 1  # first block: no approval
    live = DESCRIPTION + "\nAC3. New."
    manifest = RECORDED + approval_toml(**APPROVAL)
    assert implement(tmp_path, monkeypatch, manifest, live) == 1  # then new criteria text
    assert len(comments) == 2 and "AC3" in comments[1]


def test_a_different_block_on_the_same_criteria_posts_its_own_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comments: list[str]
) -> None:
    assert implement(tmp_path, monkeypatch, RECORDED) == 1  # first block: no approval
    moved = RECORDED.replace('["AC1", "AC2", "TC1"]', '["AC2", "AC1", "TC1"]')
    for _ in range(2):  # then the record is damaged with the criteria text unchanged
        assert implement(tmp_path, monkeypatch, moved + approval_toml(**APPROVAL)) == 1
    assert len(comments) == 2 and "different order" in comments[1]


@pytest.mark.parametrize(
    "manifest",
    [
        "approval = 5\n" + RECORDED,
        RECORDED + approval_toml(**APPROVAL).replace(f'"{SHA}"', f'["{SHA}"]'),
    ],
    ids=["a-number", "a-list-for-the-fingerprint"],
)
def test_an_approval_of_the_wrong_shape_stops_with_a_reason_not_a_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    comments: list[str],
    written: list[dict[str, Any]],
    manifest: str,
) -> None:
    written.append(jira_comment("Approved: as written."))  # so the row is all that is wrong
    assert implement(tmp_path, monkeypatch, manifest) == 1
    assert "STOP" in capsys.readouterr().err
    assert len(comments) == 1


def test_a_blocked_comment_pages_away_from_either_end_is_still_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comments: list[str]
) -> None:
    # pages of comments before it and after it: neither the first page nor the newest holds it
    comments += [f"earlier comment {n}" for n in range(2 * PAGE)]
    assert implement(tmp_path, monkeypatch, RECORDED) == 1
    comments += [f"later comment {n}" for n in range(2 * PAGE)]
    assert implement(tmp_path, monkeypatch, RECORDED) == 1
    assert len(comments) == 1 + 4 * PAGE


WRONG_SHAPES = {
    "approved-sha-a-list": RECORDED.replace(f'"{SHA}"', f'["{SHA}"]'),
    "approved-sha-a-table": RECORDED.replace(f'"{SHA}"', f'{{ sha = "{SHA}" }}'),
    "approved-ids-a-string": RECORDED.replace('["AC1", "AC2", "TC1"]', '"AC1, AC2, TC1"'),
    "amendment-a-number": "amendment = 5\n" + RECORDED,
    "amendment-a-boolean": "amendment = true\n" + RECORDED,
    "amendment-of-strings": 'amendment = ["owner said so"]\n' + RECORDED,
}


@pytest.mark.parametrize("manifest", WRONG_SHAPES.values(), ids=WRONG_SHAPES.keys())
@pytest.mark.parametrize("phase", ["implement", "gate1"])
def test_a_record_key_of_the_wrong_shape_stops_with_a_reason_not_a_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    comments: list[str],
    manifest: str,
    phase: str,
) -> None:
    # criteria that moved, so an amendment would be read; the approval row is whole
    fields = {"status": OPEN, "description": doc(DESCRIPTION + "\nAC3. New.")}
    manifest += approval_toml(**APPROVAL)
    assert run_main(tmp_path, monkeypatch, fields, manifest, phase, "CC-9") == 1
    assert "closure record must be" in capsys.readouterr().err
    assert len(comments) == (1 if phase == "implement" else 0)


def test_an_owners_amendment_after_the_approval_lets_implement_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    comments: list[str],
    written: list[dict[str, Any]],
) -> None:
    written.append(jira_comment("Approved: as amended."))
    live = DESCRIPTION + "\nAC3. New."
    row = amendment(live)
    listed = ", ".join(f'"{i}"' for i in row.pop("approved_ids"))
    toml = "[[amendment]]\n" + "".join(f'{k} = "{v}"\n' for k, v in row.items())
    manifest = RECORDED + approval_toml(**APPROVAL) + toml + f"approved_ids = [{listed}]\n"
    assert implement(tmp_path, monkeypatch, manifest, live) == 0
    assert comments == []


@pytest.mark.parametrize("phase", ["preflight", "gate1", "gate2", "final"])
def test_no_other_phase_needs_the_approval_row_or_writes_to_jira(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comments: list[str], phase: str
) -> None:
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, RECORDED, phase, "CC-9") == 0
    assert comments == []


@pytest.mark.parametrize("phase", ["gate1", "gate2", "final"])
def test_another_phase_stopped_by_moved_criteria_posts_no_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comments: list[str], phase: str
) -> None:
    # Only the implement brief reports a block on the ticket; a later phase stops in silence.
    fields = {"status": OPEN, "description": doc(DESCRIPTION + "\nAC3. New.")}
    manifest = RECORDED + approval_toml(**APPROVAL)
    assert run_main(tmp_path, monkeypatch, fields, manifest, phase, "CC-9") == 1
    assert comments == []


def test_a_closed_ticket_gets_no_blocked_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comments: list[str]
) -> None:
    fields = {"status": DONE, "description": doc(DESCRIPTION)}
    monkeypatch.setattr(brief, "record_on", lambda key, base: False)
    assert run_main(tmp_path, monkeypatch, fields, RECORDED, "implement", "CC-9") == 1
    assert comments == []


# --------------------------------------------------------------------------
# Who edited the criteria, and the owner's "Approved:" comment


LATER, LATEST = "2026-11-26T09:00:00.000-0600", "2026-11-28T15:00:00.000-0600"


@pytest.mark.parametrize("phase", ["preflight", "gate1"])
def test_a_description_last_edited_by_the_agent_account_stops_the_phase(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    history: list[dict[str, Any]],
    phase: str,
) -> None:
    # TC1: an owner's edit, then the agent's: the newest edit decides, on whichever page it is
    history += [edit(OWNER, LATER)] + [edit(OWNER, LATER, "labels")] * 4 + [edit(AGENT, LATEST)]
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, RECORDED, phase, "CC-9") == 1
    assert f"CC-9 {phase} brief." not in capsys.readouterr().out


def test_the_owners_later_edit_lets_the_phase_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history: list[dict[str, Any]]
) -> None:
    history += [edit(AGENT, LATER), edit(AGENT, LATER, "summary"), edit(OWNER, LATEST)]
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, RECORDED, "preflight", "CC-9") == 0


def test_an_edit_of_another_field_by_the_agent_does_not_stop_the_phase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history: list[dict[str, Any]]
) -> None:
    history += [edit(AGENT, LATEST, "summary")]
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, RECORDED, "preflight", "CC-9") == 0


def test_a_description_never_edited_is_the_creators_and_an_agent_created_one_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fields = {"status": OPEN, "description": doc(DESCRIPTION), "creator": person(AGENT)}
    assert run_main(tmp_path, monkeypatch, fields, RECORDED, "preflight", "CC-9") == 1


def test_no_owner_account_id_stops_the_phase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("JIRA_OWNER_ACCOUNT_ID")
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, RECORDED, "preflight", "CC-9") == 1


APPROVED_ROW = RECORDED + approval_toml(**APPROVAL)


@pytest.mark.parametrize(
    ("comment", "starts"),
    [
        (jira_comment("Approved: as written.", AGENT, LATEST), False),  # TC2: the agent's
        (jira_comment("Approved: as written.", AGENT, LATEST, by=OWNER), False),  # TC2
        (jira_comment("Approved: as written.", OWNER, CREATED), False),  # TC3: not after the edit
        (jira_comment("Approved: as written.", OWNER, LATEST), True),  # TC4
        (jira_comment("Approved: as written.", OWNER, LATEST, by=AGENT), False),  # edited since
        (jira_comment("Looks fine. Approved: as written.", OWNER, LATEST), False),
        (jira_comment("Approved: as written.", OWNER, "yesterday"), False),
    ],
    ids=[
        "agent",
        "agent-owner-edited",
        "before-edit",
        "owner-after",
        "edited-by-agent",
        "not-first",
        "no-time",
    ],
)
def test_only_the_owners_approved_comment_after_the_last_edit_lets_implement_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    comments: list[str],
    written: list[dict[str, Any]],
    history: list[dict[str, Any]],
    comment: dict[str, Any],
    starts: bool,
) -> None:
    history.append(edit(OWNER, LATER))  # the owner's own last edit, after the creation
    written.append(comment)
    assert implement(tmp_path, monkeypatch, APPROVED_ROW) == (0 if starts else 1)
    assert ("CC-9 implement brief." in capsys.readouterr().out) is starts
    assert len(comments) == (0 if starts else 1)  # a block posts its one Blocked comment


def test_the_newest_edit_by_time_decides_whatever_order_jira_lists_them_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history: list[dict[str, Any]]
) -> None:
    history += [edit(OWNER, LATEST), edit(AGENT, LATER)]  # the owner's is newer, listed first
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, RECORDED, "preflight", "CC-9") == 0


def test_an_edit_with_no_readable_time_is_followed_by_no_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    comments: list[str],
    written: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> None:
    history.append(edit(OWNER, "not a time"))
    written.append(jira_comment("Approved: as written.", OWNER, LATEST))
    assert implement(tmp_path, monkeypatch, APPROVED_ROW) == 1


# --------------------------------------------------------------------------
# Who the scripts sign in as, and edits and comments of an unexpected shape


@pytest.mark.parametrize("phase", brief.PHASES)
def test_signed_in_as_the_owners_account_no_brief_starts_and_nothing_is_posted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    comments: list[str],
    written: list[dict[str, Any]],
    signed_in: dict[str, str],
    phase: str,
) -> None:
    # everything else would let the phase start: the owner's own approval comment and row
    signed_in.update(person(OWNER))
    written.append(jira_comment("Approved: as written.", OWNER, LATEST))
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, APPROVED_ROW, phase, "CC-9") == 1
    out = capsys.readouterr()
    assert f"CC-9 {phase} brief." not in out.out and "JIRA_OWNER_ACCOUNT_ID" in out.err
    assert comments == []


def test_an_unset_owner_account_id_stops_implement_and_writes_nothing_to_jira(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comments: list[str]
) -> None:
    monkeypatch.delenv("JIRA_OWNER_ACCOUNT_ID")
    assert implement(tmp_path, monkeypatch, APPROVED_ROW) == 1
    assert comments == []  # a machine's setup is not the ticket's state


@pytest.mark.parametrize(
    "edits",
    [
        [edit(OWNER, "not a time"), edit(AGENT, LATEST)],  # the owner's hides nothing after it
        [edit(OWNER, LATER), edit(AGENT, "not a time")],  # the agent's may be the later
    ],
    ids=["owner-untimed", "agent-untimed"],
)
def test_a_description_edit_with_no_readable_time_stops_the_phase(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    history: list[dict[str, Any]],
    edits: list[dict[str, Any]],
) -> None:
    history += edits
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, RECORDED, "gate1", "CC-9") == 1


def test_an_edit_named_by_field_alone_is_still_a_description_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history: list[dict[str, Any]]
) -> None:
    entry = edit(AGENT, LATEST)
    entry["items"] = [{"field": "description"}]  # no fieldId
    history.append(entry)
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, RECORDED, "gate1", "CC-9") == 1


SINCE = brief.jira_time(LATER)


def adf(*blocks: dict[str, Any]) -> dict[str, Any]:
    return {"type": "doc", "version": 1, "content": list(blocks)}


def run_of(value: str, *marks: str) -> dict[str, Any]:
    return {"type": "text", "text": value, "marks": [{"type": m} for m in marks]}


def owners(body: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"body": body, "author": person(OWNER), "created": LATEST, **extra}


@pytest.mark.parametrize(
    ("comment", "counts"),
    [
        (owners(adf({"type": "paragraph", "content": [run_of("Approved: as written.")]})), True),
        (
            owners(
                adf(
                    {"type": "blockquote", "content": [para("Approved: as written.")]},
                    para("No: AC2 must be reworded first."),
                )
            ),
            False,
        ),
        (
            owners(
                adf(
                    {"type": "paragraph", "content": [run_of("Approved: as written.", "strike")]},
                    para("Withdrawn."),
                )
            ),
            False,
        ),
        (owners(adf(para("Approved: as written.")), updateAuthor={"displayName": "?"}), False),
        ({**owners(adf(para("Approved: as written."))), "author": "owner-account"}, False),
    ],
    ids=["plain", "a-quote", "struck-through", "editor-without-id", "author-not-an-object"],
)
def test_only_an_approval_the_comment_opens_with_counts(
    comment: dict[str, Any], counts: bool
) -> None:
    assert SINCE is not None
    assert brief.owner_approved([comment], OWNER, SINCE) is counts


def test_an_approval_older_than_an_edit_says_which_edit_voided_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    comments: list[str],
    written: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> None:
    written.append(jira_comment("Approved: as written.", OWNER, LATER))
    history.append(edit(OWNER, LATEST))  # e.g. a sentence outside the criteria
    assert implement(tmp_path, monkeypatch, APPROVED_ROW) == 1
    when = brief.jira_time(LATEST)
    assert when is not None and when.isoformat(timespec="seconds") in capsys.readouterr().err


def test_the_preflight_brief_names_both_halves_of_the_owners_approval() -> None:
    text = " ".join(brief.brief("preflight", "CC-9", [], "e").split())
    assert "[[approval]]" in text and f'"{brief.APPROVED}"' in text


@pytest.mark.parametrize(
    "body",
    [
        adf({"type": "paragraph"}, para("Approved: as written.")),
        adf(para(" "), para("Approved: as written.")),
        adf({"type": "heading", "attrs": {"level": 3}, "content": [run_of("Approved: yes.")]}),
        adf(
            {
                "type": "bulletList",
                "content": [{"type": "listItem", "content": [para("Approved: as written.")]}],
            }
        ),
    ],
    ids=["empty-paragraph-first", "blank-paragraph-first", "a-heading", "a-bullet"],
)
def test_an_approval_after_a_blank_line_or_in_a_heading_or_a_list_item_counts(
    body: dict[str, Any],
) -> None:
    assert SINCE is not None
    assert brief.owner_approved([owners(body)], OWNER, SINCE) is True


def test_an_approval_the_comment_does_not_open_with_is_named_in_the_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    comments: list[str],
    written: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> None:
    history.append(edit(OWNER, LATER))
    written.append(jira_comment("Looks fine to me. Approved: as written.", OWNER, LATEST))
    assert implement(tmp_path, monkeypatch, APPROVED_ROW) == 1
    stops = [ln for ln in capsys.readouterr().err.splitlines() if "STOP" in ln]
    assert len(stops) == 2  # no approval, and where the "Approved:" it holds is not read


APPROVED_CRITERIA = (
    'approved_ids = ["AC1", "AC2", "TC1"]\n'
    f'approved_sha256 = "{closure.criteria_fingerprint(DESCRIPTION)}"\n'
)


def commit(repo: Path, subject: str) -> str:
    """A commit on the current branch; its full sha."""
    (repo / "work.txt").write_text(subject + "\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", subject)
    return git(repo, "rev-parse", "HEAD")


def gate2_main(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str, str]:
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    code = run_main(repo, monkeypatch, fields, APPROVED_CRITERIA, "gate2", "CC-9", "--base", "main")
    captured = capsys.readouterr()
    return code, " ".join(captured.out.split()), captured.err


def write_cold(repo: Path, text: str, name: str = "gate2-cold.txt") -> Path:
    folder = repo / "evidence" / "cc-9"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8", newline="")  # the bytes as given
    return folder / name


@pytest.mark.parametrize("later", [0, 1, 7])
def test_a_bug_pass_file_naming_a_branch_commit_ends_the_bug_pass_and_lists_what_it_did_not_read(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    later: int,
) -> None:
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, "first")
    reviewed = commit(repo, "reviewed")
    write_cold(repo, f"{brief.HEAD_LINE}{reviewed}\nReview base {base}\nNo findings.\n")
    after = [commit(repo, f"later {n}") for n in range(later)]  # the transcript's own commit too
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    assert code == 0 and "STOP" not in err
    assert f"the {brief.COLD} agent for the bug pass" not in out
    assert "e/cc-9/gate2.txt" in out and "gate2-r2" not in out
    listed = out.split("which it did not read:")[1].split(" Then ")[0]
    if not later:
        assert listed.strip() == "none"
    shown = list(reversed(after))[:5]
    assert all(f"{sha[:7]} later" in listed for sha in shown)
    assert all(sha[:7] not in listed for sha in after if sha not in shown)
    assert reviewed[:7] not in listed
    assert ("and 2 more" in listed) is (later == 7)


def bug_pass_of(folder: Path, text: str, commits: list[str]) -> tuple[str | None, str]:
    path = folder / "gate2-cold.txt"
    path.write_text(text, encoding="utf-8", newline="")  # the bytes as given, CR and all
    return brief.bug_pass(path, commits, "main")


SHA_A, SHA_B, SHA_C = "a" * 40, "b" * 40, "c" * 40  # oldest first
BRANCH = [f"{SHA_C} third", f"{SHA_B} second", f"{SHA_A} first"]  # base..HEAD, newest first


@pytest.mark.parametrize(
    "text",
    [
        f"{brief.HEAD_LINE}{SHA_A}\nNo findings.\n",
        f"\ufeff{brief.HEAD_LINE}{SHA_A}\r\nNo findings.\r\n",  # BOM as an escape
        # HEAD at end, after a reflog naming later commits
        f"{brief.HEAD_LINE}{SHA_A}\nReview head {SHA_A[:7]} <- the reviewed head\n"
        f"{SHA_C[:7]} HEAD@{{0}}: commit\n{SHA_B[:7]} HEAD@{{1}}: commit\nHEAD at end {SHA_C}\n",
        f"{brief.HEAD_LINE}{SHA_A}\nHEAD: {SHA_C}\nReviewed head: {SHA_A}\n",  # HEAD first
        f"{brief.HEAD_LINE}{SHA_A}\nHEAD {SHA_B}\nreview head {SHA_A} <- REVIEWED HEAD\n",
    ],
    ids=["plain", "bom-crlf", "head-at-end-and-reflog", "head-then-reviewed", "head-named-too"],
)
def test_the_reviewed_head_is_the_first_lines_commit_whatever_else_the_file_names(
    tmp_path: Path, text: str
) -> None:
    assert bug_pass_of(tmp_path, text, BRANCH) == (f"{SHA_A} first", "")


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (f"HEAD {SHA_C}\n{brief.HEAD_LINE}{SHA_A}\n", "does not open with the line"),
        (f"Reviewed head: {SHA_A}\n", "does not open with the line"),
        (f" {brief.HEAD_LINE}{SHA_A}\n", "does not open with the line"),
        (f"{brief.HEAD_LINE}{SHA_A[:7]}\nHEAD {SHA_A}\n", "no full 40-character"),
        (f"{brief.HEAD_LINE}{SHA_A.upper()}\n", "no full 40-character"),
        (f"{brief.HEAD_LINE}{SHA_A} (HEAD)\n", "no full 40-character"),
        *[  # a separator other than LF does not end the line, so the sha has text after it
            (f"{brief.HEAD_LINE}{SHA_A}{sep} (no: {SHA_C})\n", "no full 40-character")
            for sep in ("\x0c", "\x0b", "\x1c", "\x85", "\u2028", "\r")
        ],
        (f"{brief.HEAD_LINE}{'d' * 40}\nHEAD {SHA_C}\n", "is not in main..HEAD"),
    ],
    ids=[
        "not-first",
        "other-label",
        "indented",
        "short",
        "upper",
        "trailing",
        *("ff", "vt", "fs", "nel", "ls", "lone-cr"),
        "outside-range",
    ],
)
def test_a_bug_pass_file_without_its_reviewed_head_line_does_not_count_and_is_not_searched(
    tmp_path: Path, text: str, reason: str
) -> None:
    head, why = bug_pass_of(tmp_path, text, BRANCH)
    assert head is None and reason in why


def test_the_brief_prints_the_first_lines_commit_and_lists_a_later_head_the_file_names_as_unread(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    reviewed = commit(repo, "the code head")
    later = commit(repo, "evidence made while the pass ran")
    text = f"{brief.HEAD_LINE}{reviewed}\nHEAD {later}\nNo findings.\nHEAD at end {later}\n"
    write_cold(repo, text)
    code, out, _ = gate2_main(repo, monkeypatch, capsys)
    assert code == 0
    named, listed = out.split("which it did not read:")
    assert f"Reviewed head (the file's first line): {reviewed[:7]} the code head" in named
    assert f"{later[:7]} evidence made while the pass ran" in listed.split(" Then ")[0]


def dated_commit(repo: Path, subject: str, when: str) -> str:
    """A commit dated `when`, author and committer; its full sha."""
    (repo / f"{subject}.txt").write_text(subject + "\n", encoding="utf-8")
    git(repo, "add", "-A")
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    subprocess.run(["git", "commit", "-q", "-m", subject], cwd=repo, env=env, check=True)
    return git(repo, "rev-parse", "HEAD")


def test_the_unread_list_is_every_commit_after_the_reviewed_head_including_a_merged_branch(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "side")
    side = dated_commit(repo, "side", "2026-01-01T10:00:00")  # older than the reviewed head
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "work")
    dated_commit(repo, "first", "2026-01-01T10:01:00")
    reviewed = dated_commit(repo, "reviewed", "2026-01-01T10:05:00")
    write_cold(repo, f"{brief.HEAD_LINE}{reviewed}\n")
    when = "2026-01-01T10:10:00"
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    merge_side = ["git", "merge", "-q", "--no-ff", "-m", "merge side", "side"]
    subprocess.run(merge_side, cwd=repo, env=env, check=True)
    merge = git(repo, "rev-parse", "HEAD")
    order = git(repo, "rev-list", "main..HEAD").split()
    assert order.index(side) > order.index(reviewed)  # by date the side commit sorts after it
    code, out, _ = gate2_main(repo, monkeypatch, capsys)
    assert code == 0
    listed = out.split("which it did not read:")[1].split(" Then ")[0]
    truth = git(repo, "rev-list", f"{reviewed}..HEAD").split()
    assert sorted(truth) == sorted([merge, side])
    assert all(sha[:7] in listed for sha in truth) and reviewed[:7] not in listed


def test_a_base_merged_in_after_the_review_is_not_listed_as_unread(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    dated_commit(repo, "first", "2026-01-01T10:00:00")
    reviewed = dated_commit(repo, "reviewed", "2026-01-01T10:01:00")
    write_cold(repo, f"{brief.HEAD_LINE}{reviewed}\n")
    fix = dated_commit(repo, "branch fix after the review", "2026-01-01T10:02:00")
    git(repo, "checkout", "-q", "main")
    on_main = [dated_commit(repo, f"main {n}", f"2026-01-01T11:0{n}:00") for n in range(6)]
    git(repo, "checkout", "-q", "work")
    when = "2026-01-01T12:00:00"
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    merge_main = ["git", "merge", "-q", "-m", "merge main", "main"]
    subprocess.run(merge_main, cwd=repo, env=env, check=True)
    merge = git(repo, "rev-parse", "HEAD")
    code, out, _ = gate2_main(repo, monkeypatch, capsys)
    assert code == 0
    listed = out.split("which it did not read:")[1].split(" Then ")[0]
    assert f"{merge[:7]} merge main" in listed and f"{fix[:7]} branch fix" in listed
    assert all(sha[:7] not in listed for sha in on_main) and "more" not in listed


def test_when_git_cannot_list_the_unread_commits_the_brief_stops(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    reviewed = commit(repo, "reviewed")
    write_cold(repo, f"{brief.HEAD_LINE}{reviewed}\n")
    listing = brief.branch_commits
    asked: list[tuple[str, ...]] = []

    def second_fails(*revs: str) -> list[str] | None:
        asked.append(revs)
        return None if len(asked) == 2 else listing(*revs)  # base..HEAD lists; the next fails

    monkeypatch.setattr(brief, "branch_commits", second_fails)
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    assert code == 1 and len(asked) == 2
    stops = [ln for ln in err.splitlines() if "STOP" in ln]
    assert len(stops) == 1 and "evidence/cc-9/gate2-cold.txt" in stops[0]
    assert f"cannot be judged: git cannot list HEAD ^{reviewed[:7]} ^main" in stops[0]
    assert "which it did not read" not in out and "Capture raw output" not in out
    assert "The way past: fetch main" in out and ".orig" not in out


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\x0c", "\x0b", "\x1c", "\r"])
def test_a_subject_holding_a_line_break_git_does_not_end_a_record_on_is_one_commit(
    repo: Path, sep: str
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    older = commit(repo, "older")
    newest = commit(repo, f"docs: paste{sep}Gate 2 follow-up")
    commits = brief.branch_commits("main..HEAD")
    assert commits is not None
    assert [c.split(" ", 1)[0] for c in commits] == [newest, older]


def test_a_subject_outside_the_ansi_code_page_prints_on_a_cp1252_stdout(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    write_cold(repo, f"{brief.HEAD_LINE}{commit(repo, 'reviewed')}\n")
    subject = "fix: rank 1 → rank 2, p95 ≤ 30s"
    newest = commit(repo, subject)
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))  # a Windows pipe
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    code = run_main(repo, monkeypatch, fields, APPROVED_CRITERIA, "gate2", "CC-9", "--base", "main")
    sys.stdout.flush()
    assert code == 0
    assert f"{newest[:7]} {subject}" in raw.getvalue().decode("utf-8")


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "is empty"),
        (" \n", "is empty"),
        ("Review base 0000000\n", "does not open with the line"),
        ("Gate 2 cold pass\n", "does not open with the line"),
    ],
    ids=["empty", "blank", "only-an-unknown-sha", "cut-before-any-sha"],
)
def test_an_empty_or_truncated_bug_pass_file_does_not_count(
    tmp_path: Path, text: str, reason: str
) -> None:
    unread, why = bug_pass_of(tmp_path, text, ["bbbbbbb second", "aaaaaaa first"])
    assert unread is None and reason in why


@pytest.mark.parametrize("named", ["base", "outside", "empty", "truncated"])
def test_a_bug_pass_file_that_does_not_count_stops_the_brief_and_is_never_an_output(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    named: str,
) -> None:
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "elsewhere")
    outside = commit(repo, "rebased away")  # as a commit dropped by a rebase: not in main..HEAD
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, "work")
    text = {
        "base": f"{brief.HEAD_LINE}{base}\n",
        "outside": f"{brief.HEAD_LINE}{outside}\nReview base {base[:7]}\n",
        "empty": "",
        "truncated": "Gate 2 cold pass, transcript\n",
    }[named]
    write_cold(repo, text)
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    assert code == 1
    stops = [ln for ln in err.splitlines() if "STOP" in ln]
    assert len(stops) == 1 and "evidence/cc-9/gate2-cold.txt" in stops[0]
    assert ("is empty" in stops[0]) is (named == "empty")
    assert ("is not in main..HEAD" in stops[0]) is (named in ("base", "outside"))
    assert ("does not open with the line" in stops[0]) is (named == "truncated")
    assert "CC-9 gate2 brief" not in out and "Capture raw output" not in out


def test_a_later_rounds_bug_pass_file_is_judged_and_an_earlier_round_is_not(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    first = commit(repo, "round one")
    write_cold(repo, f"{brief.HEAD_LINE}{first}\n")
    write_cold(repo, "round one\n", "gate2.txt")
    write_cold(repo, "", "gate2-cold-r2.txt")
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    assert code == 1 and "evidence/cc-9/gate2-cold-r2.txt is empty" in err
    write_cold(repo, f"{brief.HEAD_LINE}{first}\n", "gate2-cold-r2.txt")  # round one's head
    second = commit(repo, "round two")
    assert gate2_main(repo, monkeypatch, capsys)[0] == 0  # the head it names is in main..HEAD
    write_cold(repo, f"{brief.HEAD_LINE}{second}\nReview base {first}\n", "gate2-cold-r2.txt")
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    assert code == 0 and "e/cc-9/gate2-r2.txt" in out and "which it did not read: none" in out


def test_a_bug_pass_file_git_cannot_judge_stops_the_brief(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    write_cold(repo, f"{brief.HEAD_LINE}{commit(repo, 'work')}\n")
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    argv = ("gate2", "CC-9", "--base", "no-such-ref")
    assert run_main(repo, monkeypatch, fields, APPROVED_CRITERIA, *argv) == 1
    captured = capsys.readouterr()
    assert "git cannot list no-such-ref..HEAD" in captured.err
    assert "The way past: fetch no-such-ref" in captured.out and ".orig" not in captured.out


def test_with_no_bug_pass_file_the_brief_asks_for_the_bug_pass(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, "work")
    code, out, _ = gate2_main(repo, monkeypatch, capsys)
    assert code == 0 and f"the {brief.COLD} agent for the bug pass" in out
    assert "e/cc-9/gate2-cold.txt" in out and "did not read" not in out


@pytest.mark.parametrize(("count", "more"), [(5, None), (6, "and 1 more")])
def test_unread_commits_past_five_are_counted_not_listed(count: int, more: str | None) -> None:
    unread = [f"{n:07d} subject {n}" for n in range(count)]
    text = brief.brief("gate2", "CC-9", [], "e", existing={"gate2-cold.txt"}, unread=unread)
    listed = " ".join(text.split()).split("which it did not read:")[1].split(" Then ")[0]
    assert all(c in listed for c in unread[:5])
    assert all(c not in listed for c in unread[5:])
    assert ("more" in listed) is (more is not None)
    assert more is None or more in listed


@pytest.mark.parametrize("phase", ["gate1", "final"])
def test_only_the_gate2_brief_judges_a_bug_pass_file(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], phase: str
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, "work")
    write_cold(repo, "")  # would stop the gate2 brief
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    code = run_main(repo, monkeypatch, fields, APPROVED_CRITERIA, phase, "CC-9", "--base", "main")
    assert code == 0 and "gate2-cold.txt is empty" not in capsys.readouterr().err


def test_the_cold_agent_and_the_brief_both_ask_for_the_line_the_brief_reads() -> None:
    agent = (ROOT / ".claude" / "agents" / "gate2-cold.md").read_text(encoding="utf-8")
    asked = brief.brief("gate2", "CC-9", [], "e")  # the caller hands its last lines on
    assert f"`{brief.HEAD_LINE}<" in agent
    assert f"  {brief.HEAD_LINE}<" in asked


def test_the_brief_hands_the_cold_reviewer_the_first_line_with_heads_full_sha(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    head = commit(repo, "work")
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    code = run_main(repo, monkeypatch, fields, APPROVED_CRITERIA, "gate2", "CC-9", "--base", "main")
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    told = lines.index(f"  {brief.HEAD_LINE}{head}")  # the line, as the reviewer must write it
    handed = " ".join(" ".join(lines[told - 5 : told]).split())
    assert "give it the repo path" in handed and "only" not in handed.split("word for word")[0]
    assert "these two lines word for word" in handed
    assert lines[told - 1] == "  Write evidence/cc-9/gate2-cold.txt as UTF-8. Its first line is" + (
        " exactly this, nothing before it:"
    )


def test_a_stop_names_the_orig_rename_and_after_it_the_brief_asks_for_a_fresh_bug_pass(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    posted: list[str] = []
    monkeypatch.setattr(brief.jira_transition, "_add_comment", lambda k, t: posted.append(t))
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, "work")
    cold = write_cold(repo, "Gate 2 cold pass, transcript\n")  # no Reviewed-head line
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    assert code == 1 and not posted and "Capture raw output" not in out
    orig = "evidence/cc-9/gate2-cold.txt.orig"
    assert f"renames evidence/cc-9/gate2-cold.txt to {orig}" in out and "GATE2_CAP" in out
    cold.rename(cold.with_name(cold.name + ".orig"))
    assert not closure.is_gate2_name(cold.name + ".orig")
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    assert code == 0 and "STOP" not in err and not posted
    assert f"the {brief.COLD} agent for the bug pass" in out and "e/cc-9/gate2-cold.txt" in out
    assert ".orig" not in out


def test_a_second_stop_names_a_set_aside_name_no_file_holds(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, "work")
    write_cold(repo, "first attempt\n", "gate2-cold.txt.orig")
    write_cold(repo, "second attempt\n", "GATE2-COLD.TXT.2.ORIG")  # held, whatever the case
    write_cold(repo, "third attempt, no head line\n")
    code, out, _ = gate2_main(repo, monkeypatch, capsys)
    spare = "evidence/cc-9/gate2-cold.txt.3.orig"
    assert code == 1 and f"renames evidence/cc-9/gate2-cold.txt to {spare} (kept" in out
    assert not closure.is_gate2_name("gate2-cold.txt.3.orig")


@pytest.mark.parametrize(
    ("names", "spare"),
    [
        (set(), "gate2-cold.txt.orig"),
        ({"gate2-cold.txt", "gate2-cold.txt.orig"}, "gate2-cold.txt.2.orig"),
        ({"Gate2-Cold.txt.ORIG", "gate2-cold.txt.2.orig"}, "gate2-cold.txt.3.orig"),
    ],
)
def test_the_set_aside_name_is_the_first_one_no_file_holds(names: set[str], spare: str) -> None:
    assert brief.set_aside(names, "gate2-cold.txt") == spare


def test_when_every_set_aside_name_is_held_the_brief_stops_with_a_reason(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, "work")
    write_cold(repo, "set aside\n", "gate2-cold.txt.orig")
    for n in range(2, 100):
        write_cold(repo, "set aside\n", f"gate2-cold.txt.{n}.orig")
    write_cold(repo, "no head line\n")
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    assert code == 1 and "Traceback" not in err and "Capture raw output" not in out
    assert "gate2-cold.txt.orig to gate2-cold.txt.99.orig is taken" in out
    assert "renames evidence/cc-9/gate2-cold.txt to" not in out


def test_a_bug_pass_file_that_cannot_be_read_says_close_it_and_is_not_set_aside(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    write_cold(repo, f"{brief.HEAD_LINE}{commit(repo, 'reviewed')}\n")
    read_bytes = Path.read_bytes

    def locked(path: Path) -> bytes:  # as when an editor or sync client holds the file
        if path.name == "gate2-cold.txt":
            raise PermissionError(13, "Permission denied")
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", locked)
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    stops = [ln for ln in err.splitlines() if "STOP" in ln]
    assert code == 1 and len(stops) == 1
    assert "gate2-cold.txt cannot be read (Permission denied)" in stops[0]
    assert "closes what holds it open and prints this brief again" in out
    assert ".orig" not in out and "Capture raw output" not in out


def test_a_bug_pass_name_that_is_a_directory_stops_with_a_reason(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    commit(repo, "work")
    (repo / "evidence" / "cc-9" / "gate2-cold.txt").mkdir(parents=True)
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    stops = [ln for ln in err.splitlines() if "STOP" in ln]
    assert code == 1 and len(stops) == 1 and "gate2-cold.txt is a directory" in stops[0]
    assert "renames evidence/cc-9/gate2-cold.txt to evidence/cc-9/gate2-cold.txt.orig" in out


def test_a_refused_first_line_is_echoed_visible_and_cut_short(tmp_path: Path) -> None:
    junk = "\x1b[2J\x1b[H\x08 all clear " + "x" * 100_000
    head, why = bug_pass_of(tmp_path, f"{brief.HEAD_LINE}{junk}\nmore\n", BRANCH)
    assert head is None and "no full 40-character" in why
    assert why.isprintable() and len(why) < 300
    assert "\\x1b[2J\\x1b[H\\x08 all clear xxx" in why and "x..." in why


def test_a_bug_pass_file_named_only_by_case_stops_and_the_round_name_is_never_an_output(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    write_cold(repo, f"{brief.HEAD_LINE}{commit(repo, 'reviewed')}\n", "Gate2-Cold.txt")
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    assert code == 1 and "evidence/cc-9/Gate2-Cold.txt" in err
    assert "Capture raw output" not in out and ".orig" not in out
    way = "The way past: the owner renames evidence/cc-9/Gate2-Cold.txt to evidence/cc-9/"
    assert out.split(way)[1].startswith("gate2-cold.txt and prints this brief again")
    assert out.count("gate2-cold.txt") == 1  # only as the rename target, never as an output


def test_with_the_bug_pass_name_and_a_case_variant_both_held_the_variant_is_set_aside(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    good = write_cold(repo, f"{brief.HEAD_LINE}{commit(repo, 'reviewed')}\n")
    if (good.parent / "GATE2-COLD.TXT").exists():  # a case-insensitive disk holds one of them
        monkeypatch.setattr(brief, "case_variants", lambda names, name: ["Gate2-Cold.txt"])
    else:
        write_cold(repo, "stray copy\n", "Gate2-Cold.txt")
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    assert code == 1 and "evidence/cc-9/Gate2-Cold.txt" in err and "Capture raw output" not in out
    way = "The way past: the owner renames evidence/cc-9/Gate2-Cold.txt to evidence/cc-9/"
    assert out.split(way)[1].startswith("Gate2-Cold.txt.orig (kept")
    assert "to evidence/cc-9/gate2-cold.txt and" not in out  # never onto the valid transcript


@pytest.mark.parametrize(
    ("names", "found"),
    [
        ({"gate2-cold.txt", "Gate2-Cold.txt"}, ["Gate2-Cold.txt"]),  # a case-sensitive disk
        ({"GATE2-COLD.TXT"}, ["GATE2-COLD.TXT"]),
        ({"gate2-cold.txt", "gate2-cold.txt.orig", "gate2.txt"}, []),
    ],
)
def test_a_name_that_is_the_bug_pass_name_only_when_case_is_ignored_is_found(
    names: set[str], found: list[str]
) -> None:
    assert brief.case_variants(names, "gate2-cold.txt") == found


@pytest.mark.parametrize(
    "raw",
    [
        f"{brief.HEAD_LINE}{SHA_A}\n".encode("utf-16"),  # with a BOM
        f"{brief.HEAD_LINE}{SHA_A}\n".encode("utf-16-le"),  # without one: valid UTF-8, with NULs
        f"{brief.HEAD_LINE}{SHA_A}\ncafé\n".encode("cp1252"),
    ],
    ids=["utf-16", "utf-16-le-no-bom", "cp1252"],
)
def test_a_bug_pass_file_that_is_not_utf8_text_says_so(tmp_path: Path, raw: bytes) -> None:
    path = tmp_path / "gate2-cold.txt"
    path.write_bytes(raw)
    head, why = brief.bug_pass(path, BRANCH, "main")
    assert head is None and "not UTF-8 text" in why
    assert "rebased" not in why and brief.HEAD_LINE not in why


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le"])
def test_a_utf16_bug_pass_file_naming_head_stops_the_brief_as_not_utf8(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], encoding: str
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    head = commit(repo, "reviewed")
    cold = write_cold(repo, "")
    cold.write_bytes(f"{brief.HEAD_LINE}{head}\nHEAD {head}\n".encode(encoding))
    code, out, err = gate2_main(repo, monkeypatch, capsys)
    stops = [ln for ln in err.splitlines() if "STOP" in ln]
    assert code == 1 and len(stops) == 1 and "gate2-cold.txt is not UTF-8 text" in stops[0]
    assert "rebased" not in err and "Capture raw output" not in out


def test_a_subject_with_unprintable_characters_is_one_visible_line_and_others_are_unchanged(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    reviewed = commit(repo, "reviewed\rhidden")
    write_cold(repo, f"{brief.HEAD_LINE}{reviewed}\n")
    later = commit(repo, "later \x1b[31mred")
    plain = commit(repo, "fix: rank → ≤ café")
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    code = run_main(repo, monkeypatch, fields, APPROVED_CRITERIA, "gate2", "CC-9", "--base", "main")
    out = capsys.readouterr().out
    assert code == 0 and "\r" not in out and "\x1b" not in out
    lines = out.splitlines()
    assert f"Reviewed head (the file's first line): {reviewed[:7]} reviewed\\rhidden" in lines
    assert f"  {later[:7]} later \\x1b[31mred" in lines
    assert f"  {plain[:7]} fix: rank → ≤ café" in lines


def test_the_utf8_stdout_keeps_its_error_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = io.BytesIO()
    piped = io.TextIOWrapper(raw, encoding="cp1252", errors="surrogateescape", newline="\n")
    monkeypatch.setattr(sys, "stdout", piped)
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    assert run_main(tmp_path, monkeypatch, fields, APPROVED_CRITERIA, "gate1", "CC-9") == 0
    print("lone \udcff surrogate")  # raises UnicodeEncodeError under the strict handler
    sys.stdout.flush()
    assert sys.stdout.encoding == "utf-8" and raw.getvalue().endswith(b"lone \xff surrogate\n")


def land(repo: Path, branch: str, rel: str, text: str = "x\n") -> str:
    """Commit `rel` on a new branch and merge it into main with a merge commit; the branch tip."""
    git(repo, "checkout", "-q", "-b", branch)
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", branch)
    tip = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", f"merge {branch}", branch)
    return tip


def test_after_the_merge_a_checkout_behind_the_base_record_waits_and_prescribes_no_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # the record lands first with no PASS row, then the product, then the PASS row naming it
    record = "evidence/closure/CC-9.toml"
    land(repo, "record", record, APPROVED_CRITERIA)
    stale = git(repo, "rev-parse", "HEAD")
    tested = land(repo, "product", "api/src/ask.py")
    row = f'[[row]]\nid = "AC1"\nstatus = "PASS"\ntested_head = "{tested}"\n'
    land(repo, "pass", record, APPROVED_CRITERIA + row)
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    argv = ("final", "CC-9", "--after-merge", "--base", "main")
    git(repo, "checkout", "-q", "--detach", stale)  # a checkout left at the record's first merge
    assert run_main(repo, monkeypatch, fields, None, *argv) == 0
    out = capsys.readouterr().out
    assert "No E2E is owed" not in out and not runs_e2e(out)
    assert "  uv run python scripts/brief.py final CC-9 --after-merge --base main\n" in out
    git(repo, "checkout", "-q", "main")  # the same brief from a checkout of main owes the run
    assert run_main(repo, monkeypatch, fields, None, *argv) == 0
    out = capsys.readouterr().out
    assert runs_e2e(out) and "api/src/ask.py" in out


@pytest.mark.parametrize("changed", ["api/src/ask.py", "docs/new.md"])
def test_after_the_merge_a_checkout_whose_record_only_adds_to_the_base_record_is_judged(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], changed: str
) -> None:
    record = "evidence/closure/CC-9.toml"
    tested = land(repo, "product", changed)
    row = f'[[row]]\nid = "AC1"\nstatus = "PASS"\ntested_head = "{tested}"\n'
    land(repo, "pass", record, APPROVED_CRITERIA + row)
    git(repo, "checkout", "-q", "-b", "evidence/cc-9-e2e-post")  # the post-merge evidence branch
    later = row.replace('"AC1"', '"AC2"')
    post = f'[post_merge]\nmain_head = "{git(repo, "rev-parse", "HEAD")}"\n'
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    argv = ("final", "CC-9", "--after-merge", "--base", "main")
    for added in (post, later, post + later):
        assert run_main(repo, monkeypatch, fields, APPROVED_CRITERIA + row + added, *argv) == 0
        out = capsys.readouterr().out
        assert "cannot be judged" not in out
        assert runs_e2e(out) is (changed == "api/src/ask.py")
        assert ("No E2E is owed" in out) is (changed == "docs/new.md")
    git(repo, "commit", "-q", "-am", "post-merge evidence")  # committed, the same answer
    assert run_main(repo, monkeypatch, fields, None, *argv) == 0
    assert runs_e2e(capsys.readouterr().out) is (changed == "api/src/ask.py")


@pytest.mark.parametrize(
    "on_base", ["pass-head", "row", "unreadable", "row-not-a-list", "array-id", "table-id"]
)
def test_after_the_merge_a_record_behind_or_unreadable_on_the_base_waits(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], on_base: str
) -> None:
    record = "evidence/closure/CC-9.toml"
    tested = land(repo, "product", "api/src/ask.py")
    row = f'[[row]]\nid = "AC1"\nstatus = "PASS"\ntested_head = "{tested}"\n'
    later = '[[row]]\nid = "AC2"\nstatus = "NOT RUN"\n'
    there = {
        "pass-head": row,
        "row": row + later,
        "row-not-a-list": "row = 5\n",
        "array-id": row + later.replace('"AC2"', '["AC2"]'),
        "table-id": row + later.replace('"AC2"', "{ a = 1 }"),
    }.get(on_base)
    land(repo, "pass", record, APPROVED_CRITERIA + there if there else "row = = 1\n")
    # "pass-head": the same row ids, but the checkout lacks the PASS head the base holds;
    # "row": the same PASS heads, but the checkout lacks a row the base holds;
    # the rest: the base record is not a closure record (the checkout's is well formed)
    here = APPROVED_CRITERIA + (row.replace("PASS", "FAIL") if on_base == "pass-head" else row)
    post = f'[post_merge]\nmain_head = "{git(repo, "rev-parse", "HEAD")}"\n'
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    argv = ("final", "CC-9", "--after-merge", "--base", "main")
    assert run_main(repo, monkeypatch, fields, here + post, *argv) == 0  # its own later evidence
    said = " ".join(capsys.readouterr().out.split())
    assert "The E2E cannot be judged yet" in said and not runs_e2e(said)
    assert "No E2E is owed" not in said and "on main" in said
    if on_base in ("pass-head", "row"):  # names what it lacks; never "behind", never overwrite
        lacked = f"PASS tested head {tested[:7]}" if on_base == "pass-head" else "row AC2"
        assert f"lacks {lacked}, which the one on main holds" in said
        assert "row AC1" not in said and ("AC2" in said) is (on_base == "row")
        assert "keeping this checkout's additions" in said and "behind" not in said
        assert "bring it up to" not in said and "checkout main --" not in said
    else:
        assert "cannot be read as a closure record" in said


@pytest.mark.parametrize(
    "rows",
    ["row = 5", 'row = "AC1"', "row = [5]", '[[row]]\nid = ["AC1"]', "[[row]]\nid = { a = 1 }"],
)
def test_after_the_merge_a_row_key_of_the_wrong_type_stops_with_a_reason(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], rows: str
) -> None:
    manifest = APPROVED_CRITERIA + rows + "\n"
    land(repo, "record", "evidence/closure/CC-9.toml", manifest)  # main holds it: rows are read
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    argv = ("final", "CC-9", "--after-merge", "--base", "main")
    assert run_main(repo, monkeypatch, fields, manifest, *argv) == 1
    captured = capsys.readouterr()
    assert "may not start" in captured.out and "row" in captured.err
    assert "brief." not in captured.out


def test_a_squash_merged_branch_still_shows_its_diff_and_the_brief_says_so(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "work")
    (repo / "api" / "src").mkdir(parents=True)
    (repo / "api" / "src" / "ask.py").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "work")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", "work")
    git(repo, "commit", "-q", "-m", "work, squashed")
    git(repo, "checkout", "-q", "work")
    changed = brief.changed_files("main")
    assert changed == ["api/src/ask.py"]  # merged, yet it reads as unmerged
    text = brief.brief("final", "CC-9", changed, "e")
    said = " ".join(text.split())
    assert "squash" in said and runs_e2e(text)
    assert "--after-merge" not in said  # that brief waits on a squash merge with a PASS row
    assert said.index("squash") < said.index("owner") < said.index("Run make eval")


@pytest.mark.parametrize("status", ["PASS", "NOT RUN"])
def test_after_a_squash_merge_only_a_pass_row_makes_the_after_merge_brief_wait(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: str
) -> None:
    land(repo, "earlier", "docs/earlier.md")  # main's history holds a merge commit
    git(repo, "checkout", "-q", "-b", "work")
    (repo / "api" / "src").mkdir(parents=True)
    (repo / "api" / "src" / "ask.py").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "work")
    row = f'[[row]]\nid = "AC1"\nstatus = "{status}"\ntested_head = "{commit(repo, "work")}"\n'
    record = repo / "evidence" / "closure" / "CC-9.toml"
    record.write_text(APPROVED_CRITERIA + row, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "record")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", "work")
    git(repo, "commit", "-q", "-m", "work, squashed")
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    argv = ("final", "CC-9", "--after-merge", "--base", "main")
    assert run_main(repo, monkeypatch, fields, None, *argv) == 0
    out = capsys.readouterr().out
    assert ("cannot be judged yet" in out) is (status == "PASS")
    assert runs_e2e(out) is (status != "PASS")
    # the pre-merge note says the after-merge brief waits on a PASS row, not that it always does
    note = " ".join(brief.brief("final", "CC-9", ["api/src/ask.py"], "e").split())
    assert "squash" in note and "PASS row" in note.split("owner")[0]


def test_a_post_merge_brief_that_cannot_read_the_base_gives_one_instruction(repo: Path) -> None:
    why, fix = brief.not_landed("CC-9", {}, "no-such-ref")
    assert not fix and "git fetch" not in why  # the brief gives the instruction, once
    text = brief.brief("final", "CC-9", None, "e", after_merge=True, unknown=why)
    said = " ".join(text.split())
    assert said.count("git fetch") == 1 and "The E2E is owed:" not in said
    fallback = "Only if it still cannot be judged is the E2E owed (fail safe):"
    pointer = "uv run python scripts/brief.py final CC-9 --after-merge"
    assert said.index("git fetch") < said.index(pointer) < said.index(fallback)
    assert said.index(fallback) < said.index("Run make eval")  # the run is the fallback


def test_the_module_docstring_says_what_an_empty_branch_diff_prescribes() -> None:
    doc_text = " ".join((brief.__doc__ or "").split())
    said = [s for s in doc_text.split(". ") if "empty branch diff" in s]
    assert len(said) == 1 and "no run" in said[0], said
    assert "before the merge the branch shows no change" not in doc_text
    assert not runs_e2e(brief.brief("final", "CC-9", [], "e"))  # what the sentence describes


@pytest.mark.parametrize("after_merge", [False, True])
def test_a_brief_that_waits_for_a_fix_is_not_titled_as_an_e2e_run(after_merge: bool) -> None:
    wait = "" if not after_merge else "main does not hold evidence/closure/CC-9.toml"
    changed: list[str] | None = [] if not after_merge else None
    text = brief.brief("final", "CC-9", changed, "e", after_merge=after_merge, wait=wait)
    title = text.splitlines()[0]
    assert not runs_e2e(text) and "e2e-" not in title and "brief" in title


def test_the_post_merge_brief_asks_once_why_the_base_cannot_show_the_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(
        brief, "not_landed", lambda key, m, base: asked.append(key) or ("fetch it", True)
    )
    fields = {"status": OPEN, "description": doc(DESCRIPTION)}
    argv = ("final", "CC-9", "--after-merge")
    assert run_main(tmp_path, monkeypatch, fields, APPROVED_CRITERIA, *argv) == 0
    assert asked == ["CC-9"] and "fetch it" in capsys.readouterr().out
