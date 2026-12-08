"""Tests for the claims the process docs make about themselves.

`docs/playbooks/run-slice.md` and `docs/process-evidence.md` argue from evidence:
pinned git transcripts, an adversarial matrix where every row must name the slice
or PR whose defect it would have caught, a handoff rule. Each of those is a factual
claim about a repository that keeps moving, and nothing checked any of them until
this module.

It is deliberately narrow: it does not grade the prose, it re-runs what the
documents say they ran and compares. A pinned transcript that stops reproducing is
the failure this exists to catch, because the whole argument of the playbook is
that only real output counts.

**Nothing here may skip.** A guard that quietly passes when it cannot run (a
shallow clone, an unreachable commit) is worse than no guard: these tests fail and
say what to fix.
"""

from __future__ import annotations

import ast
import inspect
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from docs_helpers import (
    LOOKALIKES,
    backticked,
    cells,
    code_spans,
    fenced_blocks,
    grep,
    prose_only,
    section,
    table_rows,
)

ROOT = Path(__file__).resolve().parents[2]
CLAUDE_MD = ROOT / "CLAUDE.md"
PROCESS_EVIDENCE_MD = ROOT / "docs" / "process-evidence.md"
RUN_SLICE_MD = ROOT / "docs" / "playbooks" / "run-slice.md"
CHECK_YML = ROOT / ".github" / "workflows" / "check.yml"

#: The adversarial matrix header in docs/process-evidence.md. Its preamble states
#: the rule this file enforces: a row that cannot name a slice or PR does not
#: belong there.
MATRIX_HEADER = "| Probe | Caught in |"

#: How many git transcripts the process docs pin between them. Asserted rather
#: than inferred: a parser change that returns nothing would otherwise turn every
#: transcript test below into a silent pass over an empty list.
EXPECTED_TRANSCRIPTS = 2

#: The matrix starts seeded from slice-0 findings and grows one row per real
#: defect. This floor catches it being emptied, which `table_rows` (asserts
#: non-empty) would not - one surviving row passes that.
MATRIX_MIN_ROWS = 4

#: Shared playbooks with Claude Code, Cursor and Codex discovery adapters.
TRIOS = ("run-slice", "review-pr")

CITATION = re.compile(r"(?:PR #\d+|slice-\d+)")


def claude_md() -> str:
    return CLAUDE_MD.read_text(encoding="utf-8")


def evidence_md() -> str:
    return PROCESS_EVIDENCE_MD.read_text(encoding="utf-8")


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        # `-c core.abbrev=7` so a caller's `[core] abbrev = 12` does not fail a
        # transcript for a reason that has nothing to do with the docs drifting.
        ["git", "-c", "core.abbrev=7", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


# --------------------------------------------------------------------------
# Re-running the pinned transcripts


def transcript_blocks() -> list[tuple[str, str]]:
    """Every `(source, block)` in the process docs whose block runs git.

    Both files are scanned, not just the evidence file where the transcripts
    live today, so one re-added to a playbook later gets the same reproduction
    check instead of being silently dropped.
    """
    return [
        (source, block)
        for source, text in (
            ("docs/process-evidence.md", evidence_md()),
            ("CLAUDE.md", claude_md()),
        )
        for block in fenced_blocks(text)
        if block.startswith("$ git ")
    ]


def steps(block: str) -> list[tuple[str, str]]:
    """Split one transcript block into (command, expected output) pairs."""
    pairs: list[tuple[str, str]] = []
    command: str | None = None
    output: list[str] = []
    for line in block.splitlines():
        if line.startswith("$ "):
            if command is not None:
                pairs.append((command, "\n".join(output)))
            command = line[2:]
            output = []
        else:
            output.append(line)
    if command is not None:
        pairs.append((command, "\n".join(output)))
    return pairs


def run_transcript_command(command: str) -> str:
    """Execute one documented git command and return its stdout.

    The pipeline is re-implemented rather than handed to a shell: `shell=True`
    runs through `cmd.exe` on Windows, where `grep` does not exist, and this
    suite has to give the same answer on both platforms.

    An unrecognised shape **raises** - adding a transcript this cannot execute
    must break the build, not quietly reduce what is checked.
    """
    show = re.fullmatch(r"git show (\S+) \| grep (-n|-c) [\"']?(.+?)[\"']?", command)
    if show:
        ref, flag, pattern = show.groups()
        result = git("show", ref)
        assert result.returncode == 0, (
            f"`git show {ref}` failed: {result.stderr.strip()}. If this is CI, the "
            "checkout is shallow - check.yml must set fetch-depth: 0."
        )
        return grep(pattern, result.stdout, count=flag == "-c")

    raise AssertionError(
        f"no executor for the documented command {command!r}. Add one rather than "
        "letting the transcript go unchecked."
    )


def test_the_expected_number_of_transcripts_are_pinned() -> None:
    """Anti-vacuity. Every transcript test below iterates this list; a broken
    `fenced_blocks` would empty it and turn the module green checking nothing."""
    assert len(transcript_blocks()) == EXPECTED_TRANSCRIPTS


def test_every_pinned_commit_is_reachable() -> None:
    """Fails rather than skips when history is missing.

    `actions/checkout@v4` clones to depth 1 by default. The remedy is
    `fetch-depth: 0`; the point of this test is that its absence is loud.
    """
    assert git("rev-parse", "--is-shallow-repository").stdout.strip() == "false", (
        "shallow clone: the pinned transcripts cannot be re-run. Set fetch-depth: 0."
    )
    refs = {
        ref.split(":", 1)[0]
        for _source, block in transcript_blocks()
        for command, _ in steps(block)
        for ref in re.findall(r"git show (\S+)", command)
    }
    assert refs, "no pinned commits found; the parser is not seeing the transcripts"
    for ref in sorted(refs):
        assert git("cat-file", "-e", f"{ref}^{{commit}}").returncode == 0, (
            f"{ref} is not in this clone, so the transcript pinned to it cannot be "
            "re-run. Fetch full history."
        )


@pytest.mark.parametrize("index", range(EXPECTED_TRANSCRIPTS))
def test_each_pinned_transcript_still_reproduces(index: int) -> None:
    """The documents' central claim, applied to the documents."""
    source, block = transcript_blocks()[index]
    for command, expected in steps(block):
        actual = run_transcript_command(command)
        assert actual == expected.rstrip("\n"), (
            f"`{command}` no longer produces what {source} records.\n"
            f"documented:\n{expected}\n\nactual:\n{actual}"
        )


# --------------------------------------------------------------------------
# The adversarial matrix


def matrix_citation(row: str) -> str:
    """The "Caught in" cell of one matrix row."""
    columns = cells(row)
    assert len(columns) >= 2, f"matrix row has no 'Caught in' column: {row[:80]!r}"
    return columns[1]


def test_every_matrix_row_cites_a_slice_or_pr() -> None:
    """The rule the matrix opens with. It erodes one plausible row at a time, so
    it is enforced rather than trusted."""
    for row in table_rows(evidence_md(), MATRIX_HEADER):
        caught_in = matrix_citation(row)
        assert CITATION.search(caught_in), f"matrix row cites no slice or PR: {row[:80]!r}"


def test_the_matrix_has_not_quietly_emptied() -> None:
    assert len(table_rows(evidence_md(), MATRIX_HEADER)) >= MATRIX_MIN_ROWS


def test_every_matrix_citation_resolves_to_a_defect_section() -> None:
    """Each `slice-N` / `PR #N` the matrix cites must resolve to a `### slice-N`
    or `### PR #N` heading in the defect index below it.

    Anchored to the heading, not a substring: `slice-0` appears throughout the
    evidence file's prose, so a substring check would pass with the section
    deleted - the exact failure this catches.
    """
    cited = {
        token
        for row in table_rows(evidence_md(), MATRIX_HEADER)
        for token in CITATION.findall(matrix_citation(row))
    }
    assert cited, "no citations found in the matrix; the parser is not seeing the rows"
    headings = set(re.findall(r"(?m)^### (slice-\d+|PR #\d+)$", evidence_md()))
    assert headings, "no `### slice-N` / `### PR #N` sections in docs/process-evidence.md"
    missing = sorted(cited - headings)
    assert not missing, (
        f"the matrix cites {missing} with no matching `### ...` section in docs/process-evidence.md"
    )


# --------------------------------------------------------------------------
# Characters, pointers, CI


@pytest.mark.parametrize(
    "path",
    [CLAUDE_MD, PROCESS_EVIDENCE_MD, RUN_SLICE_MD, ROOT / "docs" / "playbooks" / "review-pr.md"],
    ids=lambda p: p.name,
)
def test_no_lookalike_characters_inside_code_spans(path: Path) -> None:
    """Prose may use typographic characters; commands and code may not. A
    fullwidth pipe inside a documented command reproduces wrongly and silently."""
    spans = code_spans(path.read_text(encoding="utf-8"))
    assert spans, f"no code spans found in {path.name}; the parser is not seeing them"
    for span in spans:
        for character, description in LOOKALIKES.items():
            assert character not in span, f"{description} in {path.name} code span: {span[:60]!r}"


@pytest.mark.parametrize("name", TRIOS)
def test_the_trio_pointers_resolve(name: str) -> None:
    """Every host adapter must name the canonical playbook, and it must
    exist. A rename that updates one pointer and not the others is the drift."""
    playbook = ROOT / "docs" / "playbooks" / f"{name}.md"
    skill = ROOT / ".claude" / "skills" / name / "SKILL.md"
    command = ROOT / ".cursor" / "commands" / f"{name}.md"
    codex_skill = ROOT / ".agents" / "skills" / name / "SKILL.md"
    assert playbook.is_file(), f"missing canonical playbook {playbook}"
    for pointer in (skill, command, codex_skill):
        assert pointer.is_file(), f"missing trio pointer {pointer}"
        if name == "run-slice":  # these point at AGENTS.md and the brief; see the next test
            continue
        assert f"docs/playbooks/{name}.md" in pointer.read_text(encoding="utf-8"), (
            f"{pointer} does not point at docs/playbooks/{name}.md"
        )


RUN_SLICE_POINTER = (
    "Read `AGENTS.md`. Print the brief, `uv run python scripts/brief.py <phase> CC-N`, "
    "and follow it."
)


def pointer_body(path: Path) -> str:
    """A host pointer without its frontmatter and title: the instruction itself."""
    text = path.read_text(encoding="utf-8")
    if text.startswith("---"):
        text = text.split("---", 2)[2]
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith("# ")]
    return " ".join(" ".join(lines).split())


@pytest.mark.parametrize(
    "rel",
    [
        ".claude/skills/run-slice/SKILL.md",
        ".cursor/commands/run-slice.md",
        ".agents/skills/run-slice/SKILL.md",
    ],
)
def test_a_run_slice_pointer_says_only_read_agents_print_the_brief_follow_it(rel: str) -> None:
    assert pointer_body(ROOT / rel) == RUN_SLICE_POINTER
    assert (ROOT / "AGENTS.md").is_file() and (ROOT / "scripts" / "brief.py").is_file()


def test_run_slice_playbook_states_the_handoff_rule() -> None:
    """The context-management property the playbook exists for, asserted in the
    section that makes it so a rewrite inverting it fails here."""
    body = section(RUN_SLICE_MD.read_text(encoding="utf-8"), "## The handoff rule").lower()
    assert "persist" in body
    assert "before the next" in body
    assert "reconstruct" in body
    assert "never from conversation" in body


def test_the_committed_settings_turn_auto_compaction_and_auto_memory_off() -> None:
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text("utf-8"))
    assert settings["autoCompactEnabled"] is False and settings["autoMemoryEnabled"] is False


def test_ci_invariants_job_fetches_full_history() -> None:
    """`check_invariants --base` needs the merge base. The claim (a comment in
    check.yml) and the config are separate; a local run cannot tell the
    difference because this clone is never shallow. Parsed, not grepped."""
    workflow = yaml.safe_load(CHECK_YML.read_text(encoding="utf-8"))
    jobs = [
        job
        for job in workflow["jobs"].values()
        if any("check_invariants" in str(step.get("run", "")) for step in job["steps"])
    ]
    assert jobs, "no job in check.yml runs check_invariants.py"
    for job in jobs:
        depths = [
            (step.get("with") or {}).get("fetch-depth")
            for step in job["steps"]
            if str(step.get("uses", "")).startswith("actions/checkout@")
        ]
        assert depths, "the invariants job has no actions/checkout step"
        for depth in depths:
            assert depth is not None and int(depth) == 0, (
                "actions/checkout defaults to depth 1, which cannot resolve the merge "
                "base; the invariants job must set fetch-depth: 0."
            )


def test_process_evidence_has_code_spans() -> None:
    """Standalone anti-vacuity for the lookalike sweep's parser."""
    assert len(code_spans(evidence_md())) > 10


def test_run_slice_playbook_has_code_spans() -> None:
    assert len(code_spans(RUN_SLICE_MD.read_text(encoding="utf-8"))) > 5


# --------------------------------------------------------------------------
# The helpers' own defensive branches
#
# Each guards a case no document in the repo contains today, so the
# document-level tests above would agree with a broken implementation.


def test_cells_respects_an_escaped_pipe() -> None:
    row = r"| **probe `a \| b`** | slice-0: something |"
    assert cells(row) == [r"**probe `a \| b`**", "slice-0: something"]
    assert CITATION.search(cells(row)[1])


def test_cells_handles_an_ordinary_row() -> None:
    assert cells("| Probe | Caught in |") == ["Probe", "Caught in"]


def test_grep_applies_the_pattern_as_a_regex() -> None:
    text = "def one():\n    indented def two():\ndef three():"
    assert grep("^def ", text, count=False) == "1:def one():\n3:def three():"
    assert grep("^def ", text, count=True) == "2"
    assert grep("def ", text, count=True) == "3"


@pytest.mark.parametrize(
    "text",
    ["prose\n\n```bash\nunclosed\n", "```\nopened and never closed\n\n```\n\n```\n"],
    ids=["single-unclosed", "odd-number-of-fences"],
)
def test_an_unbalanced_fence_is_loud(text: str) -> None:
    with pytest.raises(ValueError, match="unbalanced"):
        fenced_blocks(text)
    with pytest.raises(ValueError, match="unbalanced"):
        prose_only(text)


def test_backticked_does_not_span_lines() -> None:
    text = "here is a lone ` backtick\nand a line later `real span` end"
    assert backticked(text) == ["real span"]


def test_section_stops_at_the_next_heading() -> None:
    text = (
        "# Doc\n\n## First\n\nhandoff rule: persist before the next phase\n\n"
        "## Second\n\nsomething else entirely\n"
    )
    assert "persist" in section(text, "## First")
    assert "persist" not in section(text, "## Second")
    assert "something else" not in section(text, "## First")


PLAN_RULE = "Jira alone says whether a ticket is open or finished"
POINTS_AT_PLAN_RULE = ("CLAUDE.md", "AGENTS.md", "docs/slices.md", "docs/playbooks/run-slice.md")


def prescriptive_docs() -> dict[str, str]:
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_budgets

    found = {p for pattern in check_budgets.DOC_PATTERNS for p in ROOT.glob(pattern) if p.is_file()}
    return {p.relative_to(ROOT).as_posix(): p.read_text(encoding="utf-8") for p in found}


def flat(text: str) -> str:
    return " ".join(text.split())


def test_one_rule_file_and_no_other_states_what_plan_md_holds() -> None:
    holders = [rel for rel, text in prescriptive_docs().items() if PLAN_RULE in flat(text)]
    assert holders == [".claude/PLAN.md"]


@pytest.mark.parametrize("rel", POINTS_AT_PLAN_RULE)
def test_the_other_rule_files_point_at_that_rule(rel: str) -> None:
    text = flat((ROOT / rel).read_text(encoding="utf-8"))
    assert "the rule at its top" in text and ".claude/PLAN.md" in text


def test_no_rule_file_asks_for_a_close_pointer_or_numbers_in_plan_md() -> None:
    for rel, text in prescriptive_docs().items():
        assert "close pointer" not in flat(text).lower(), rel


def closure_step() -> dict[str, Any]:
    workflow = yaml.safe_load(CHECK_YML.read_text(encoding="utf-8"))
    steps = [s for s in workflow["jobs"]["check"]["steps"] if "closure.py" in str(s.get("run"))]
    assert len(steps) == 1, "the check job must run the closure check once"
    return steps[0]


def working_bash() -> str:
    """A bash that sees the environment it is given. From PowerShell the first `bash` on PATH
    can be the WSL launcher, which does not pass variables through: that is no bash here."""
    for candidate in (shutil.which("bash"), "C:/Program Files/Git/bin/bash.exe"):
        if not candidate or not Path(candidate).exists():
            continue
        env = {**os.environ, "PROBE": "seen"}
        probe = subprocess.run(
            [candidate, "-c", 'printf %s "$PROBE"'], env=env, capture_output=True, text=True
        )
        if probe.returncode == 0 and probe.stdout == "seen":
            return candidate
    pytest.skip("no bash on this machine that passes the environment through")


def run_closure_step(tmp_path: Path, branch: str, verdict: int) -> tuple[int, str]:
    """Run the workflow step under bash -e with `uv` stubbed: the ticket call runs the real
    closure.py, the check call is recorded and answers `verdict`."""
    bash = working_bash()
    python = Path(sys.executable).as_posix()
    script = (ROOT / "scripts" / "closure.py").as_posix()
    called = tmp_path / "called"
    stub = tmp_path / "uv"
    lines = [
        "#!/bin/sh",
        f'if [ "$4" = ticket ]; then exec "{python}" "{script}" ticket "$5"; fi',
        f'echo "$@" >> "{called.as_posix()}"',
        f"exit {verdict}",
    ]
    stub.write_text("\n".join(lines) + "\n", newline="\n")
    stub.chmod(0o755)
    env = {
        **os.environ,
        "BRANCH": branch,
        "TIP": "abc1234",
        "PATH": f"{tmp_path.as_posix()}{os.pathsep}{os.environ['PATH']}",
    }
    done = subprocess.run(
        [bash, "-e", "-c", closure_step()["run"]], env=env, capture_output=True, text=True
    )
    return done.returncode, called.read_text().strip() if called.exists() else ""


MANIFEST_CHECK = "run python scripts/closure.py check evidence/closure/CC-145.toml"


def test_ci_runs_the_readiness_check_for_the_ticket_the_branch_names(tmp_path: Path) -> None:
    assert closure_step()["if"] == "github.event_name == 'pull_request'"
    code, called = run_closure_step(tmp_path, "feat/cc-145-one-source", verdict=0)
    assert (code, called) == (0, f"{MANIFEST_CHECK} --pre-merge --head abc1234")


def test_ci_fails_when_the_closure_check_does(tmp_path: Path) -> None:
    assert run_closure_step(tmp_path, "feat/cc-145-one-source", verdict=1)[0] != 0


@pytest.mark.parametrize("branch", ["cc-145/one-source", "chore/launch-inspect-ask"])
def test_ci_fails_a_branch_without_a_type_or_a_ticket_and_runs_no_check(
    tmp_path: Path, branch: str
) -> None:
    code, called = run_closure_step(tmp_path, branch, verdict=0)
    assert code != 0 and called == ""


# --------------------------------------------------------------------------
# Who runs each phase, what a delegated agent may run, and the loop limits

SETTINGS = ROOT / ".claude" / "settings.json"
JIRA_WRITE_TOOLS = {
    "mcp__claude_ai_Atlassian_Rovo__": [
        "addCommentToJiraIssue",
        "addTeamworkGraphContext",
        "addWorklogToJiraIssue",
        "createIssueLink",
        "createJiraIssue",
        "editJiraIssue",
        "transitionJiraIssue",
    ],
    "mcp__plugin_atlassian_atlassian__": [
        "addGraphContext",
        "addOrEditJiraIssueComment",
        "createJiraIssue",
        "editJiraIssue",
        "executeDestructive",
        "executeWrite",
        "transitionJiraIssue",
    ],
    "mcp__GitKraken__": ["issues_add_comment", "issues_create"],
}
# Git verbs an agent may run unprompted. Only these take any argument: none of them writes a file
# or reads one outside the repository, whatever follows. diff, log and show can do both
# (--output, --no-index, a path outside the work tree), so they are allowed in fixed forms only.
GIT_ANY_ARGUMENTS = {"status", "rev-parse", "ls-files", "merge-base"}
GIT_FIXED_ONLY = {"diff", "log", "show"}
UV_PROGRAMS = {"pytest", "ruff", "mypy"}
NPM_FORMS = (["ci"], ["test"], ["run", "typecheck"], ["run", "build"])


def playbook_section(heading: str) -> str:
    return flat(section(RUN_SLICE_MD.read_text(encoding="utf-8"), heading)).lower()


def permissions() -> dict[str, list[str]]:
    return json.loads(SETTINGS.read_text("utf-8"))["permissions"]


def commands_section() -> str:
    return section(RUN_SLICE_MD.read_text(encoding="utf-8"), "### Commands a delegated agent needs")


def listed_commands() -> list[str]:
    return backticked(commands_section().split("Allowed:", 1)[1].split("Covered:", 1)[0])


def narrow(command: str) -> bool:
    """A command an agent may run unprompted: a named program or script, a git verb that only
    reads, never one that stages, commits, pushes, discards or closes a ticket."""
    words = command.split()
    if "jira_transition" in command or not words:
        return False
    if words[0] == "git":
        verb = words[1] if len(words) > 1 else ""
        return verb in GIT_ANY_ARGUMENTS or (verb in GIT_FIXED_ONLY and "*" not in command)
    if words[0] == "npm":
        return words[1:3] == ["--prefix", "web"] and words[3:] in NPM_FORMS
    if words[:2] == ["uv", "sync"]:
        return words == ["uv", "sync", "--frozen"]
    if words[:2] != ["uv", "run"] or len(words) < 3:
        return False
    if words[2] in UV_PROGRAMS:
        return True
    script = words[3] if words[2] == "python" and len(words) > 3 else ""
    return (
        script.startswith("scripts/")
        and script.endswith(".py")
        and not any(c in script for c in "*?[")
        and ".." not in script
    )


def test_the_session_the_owner_starts_only_coordinates() -> None:
    body = playbook_section("## 2. The coordinator, and implement")
    for claim in ("only coordinates", "fresh agent", "delegation tool", "implementation included"):
        assert claim in body, claim
    for banned in ("never use headless", "permission bypasses", "--force", "--yolo"):
        assert banned in body, banned


def test_nothing_still_keeps_implementation_in_the_session_that_coordinates() -> None:
    for path in (RUN_SLICE_MD, ROOT / "scripts" / "brief.py"):
        text = flat(path.read_text(encoding="utf-8")).lower()
        for old in ("interactive session only", "has to stay in the session that writes it"):
            assert old not in text, f"{path.name}: {old}"


def test_the_permission_file_allows_exactly_the_listed_commands_in_both_shells() -> None:
    commands = listed_commands()
    assert len(commands) > 20 and len(set(commands)) == len(commands)
    wanted = {f"{shell}({c})" for shell in ("Bash", "PowerShell") for c in commands}
    allow = permissions()["allow"]
    assert set(allow) == wanted and len(allow) == len(wanted)


def test_no_listed_command_can_push_close_discard_or_run_anything_at_all() -> None:
    for command in listed_commands():
        assert narrow(command), command


@pytest.mark.parametrize(
    "command",
    [
        "git clean *",
        "git stash *",
        "git rm *",
        "git rebase *",
        "git push *",
        "git checkout *",
        "git switch *",
        "git worktree *",
        "git *",
        "uv run python scripts/*",
        "uv run python scripts/*.py *",
        "uv run python scripts/../anything.py *",
        "uv run python scripts/jira_transition.py *",
        "uv run python3 scripts/jira_transition.py *",
        "uv run python.exe scripts/jira_transition.py *",
        "uv run --frozen python scripts/jira_transition.py *",
        "uv run python3 *",
        "uv run python *",
        "uv run --with requests python *",
        "uv run git push *",
        "uv run bash *",
        "uv tool run *",
        "uv sync *",
        "uv *",
        "npm --prefix web *",
        "npm --prefix web exec *",
        "npm --prefix web install *",
        "npm --prefix web run *",
        "npx *",
        "git add *",
        "git commit *",
        "git diff *",
        "git log *",
        "git show *",
        "git diff --stat *",
        "git log --oneline *",
    ],
)
def test_the_guard_refuses_a_command_that_could_discard_or_run_anything(command: str) -> None:
    assert not narrow(command)


def test_staging_and_committing_are_the_permission_modes_and_not_covered_is_stated() -> None:
    # the mode named is the one the browser tools row observed on this machine; no host table
    # row recorded a git write, so the section may not say one prompts the owner or does not
    body = flat(commands_section()).lower()
    assert "`git add` and `git commit` included, the session's permission mode decides" in body
    assert "prompts the owner" not in body and "no owner prompt" not in body
    rows = {cells(r)[0]: cells(r) for r in table_rows(RUN_SLICE_MD.read_text("utf-8"), HOST_TABLE)}
    browser = [row for name, row in rows.items() if name.startswith("browser tools")]
    observed = re.findall(r"`(\w+)` on this machine", browser[0][1])
    assert observed and re.findall(r"`(\w+)` on this machine", body) == observed[:1], body
    assert "git write" in body and "not recorded" in body, body
    assert "none seen" in rows["owner prompts"][1] and "no owner prompt" in browser[0][1]
    assert "covered:" in body and "not covered:" in body
    assert not any(c.split()[:2] in (["git", "add"], ["git", "commit"]) for c in listed_commands())


def test_the_permission_file_denies_every_jira_write_tool_of_the_connectors() -> None:
    wanted = {server + tool for server, tools in JIRA_WRITE_TOOLS.items() for tool in tools}
    assert set(permissions()["deny"]) == wanted


def test_the_loop_limits_are_a_new_ticket_and_one_fix_cycle() -> None:
    body = playbook_section("## 5. Fixes are new code")
    assert "new requirement or reversal during a ticket becomes a new ticket" in body
    assert "red final run gets one fix cycle" in body


def test_the_playbook_states_the_cap_closure_enforces() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import closure

    body = playbook_section("## 5. Fixes are new code")
    assert f"past {closure.GATE2_CAP} gate 2 transcripts" in body and "gate2_cap" in body


HOST_TABLE = "| | Claude Code | Cursor | Codex / other hosts |"


def test_the_host_table_has_a_row_per_host_for_owner_prompts_compaction_and_memory() -> None:
    rows = {cells(r)[0]: cells(r) for r in table_rows(RUN_SLICE_MD.read_text("utf-8"), HOST_TABLE)}
    for wanted in ("owner prompts", "compaction", "memory setting"):
        assert wanted in rows, wanted
        assert len(rows[wanted]) == 4 and all(rows[wanted]), rows[wanted]
        assert not any("not yet run" in cell for cell in rows[wanted]), rows[wanted]


def test_the_host_table_records_each_hosts_jira_connector() -> None:
    rows = {cells(r)[0]: cells(r) for r in table_rows(RUN_SLICE_MD.read_text("utf-8"), HOST_TABLE)}
    connector = [row for name, row in rows.items() if name.startswith("Jira connector")]
    assert len(connector) == 1 and len(connector[0]) == 4 and all(connector[0]), connector
    # each host states its own connector's status, apart from what the scripts' whoami prints
    # (the row's label): it signs in as the agent account, is not signed in, or is disconnected
    # or disabled. Signed in as the owner is never a status this row may record.
    stated = ("in as the agent account", "not signed in", "disconnected", "disabled")
    for cell in connector[0][1:]:
        own = cell.replace("`whoami` prints the agent account", "")
        assert any(s in own for s in stated), cell
        assert "as the owner" not in own and "owner's account" not in own, cell
    # the denial the Claude Code cell states holds: every connector it names writes nothing
    deny = json.loads((ROOT / ".claude" / "settings.json").read_text("utf-8"))["permissions"]
    for server in ("claude_ai_Atlassian_Rovo", "plugin_atlassian_atlassian", "GitKraken"):
        assert any(t.startswith(f"mcp__{server}__") for t in deny["deny"]), server
    for server in ("claude_ai_Atlassian_Rovo", "plugin_atlassian_atlassian"):
        for write in ("editJiraIssue", "createJiraIssue", "transitionJiraIssue"):
            assert f"mcp__{server}__{write}" in deny["deny"], (server, write)


#: The limits the browser-tools row records, word for word: the decision ("not denied") and the
#: limit that keeps each tool off Jira, with who set it.
CHROME_LIMIT = "never opens `atlassian.net` or `atlassian.com` (default, unenforced)"
CODEX_LIMIT = "never open `atlassian.net` or `atlassian.com` (default, unenforced)"
PROFILE_LIMIT = (
    "its own profile never signed in to Atlassian (the owner cleared its profiles, 2026-12-06)"
)
#: Per host cell: (subject named in exactly one clause, tokens that clause holds, its ending).
#: Only these tokens are pinned; the rest of a clause may be reworded.
BROWSER_CLAUSES: dict[int, list[tuple[str, tuple[str, ...], str]]] = {
    1: [
        ("claude-in-chrome", (), f": not denied, {CHROME_LIMIT}"),
        ("Playwright MCP", (), f": not denied, {PROFILE_LIMIT}"),
        ("`.claude/settings.json`", ("names neither", "no `defaultMode`"), ""),
        (
            "permission mode",
            (
                "`auto`",
                "`~/.claude/settings.json` `defaultMode`",
                "observed 2026-12-06",
                "classifier",
            ),
            "no owner prompt",
        ),
        ("browser pane", ("computer use",), ": unverified"),
    ],
    2: [
        ("Playwright MCP from `.cursor/mcp.json`", (), f": not denied, {PROFILE_LIMIT}"),
        (
            "approval mode",
            ("`unrestricted`", "`~/.cursor/cli-config.json` `approvalMode`", "observed 2026-12-06"),
            "no owner prompt",
        ),
        ("Cursor's own browser", (), ": unverified"),
    ],
    3: [
        (
            "`chrome@openai-bundled`",
            (
                "`browser@openai-bundled`",
                "`computer-use@openai-bundled`",
                "`unified-computer-use@openai-bundled`",
            ),
            f": not denied, {CODEX_LIMIT}",
        ),
        ("approval prompts", (), ": not recorded"),
    ],
}
#: Every server the tracked MCP configs may hold, entry for entry; the host cell each file feeds.
#: A new server, or Playwright pointed at another browser or profile (`--extension`,
#: `--cdp-endpoint`, `--user-data-dir`), fails until the row and this map record it.
MCP_SERVERS = {
    "docs-langchain": {"url": "https://docs.langchain.com/mcp"},
    "playwright": {"command": "npx", "args": ["-y", "@playwright/mcp@latest"]},
}
MCP_CONFIGS = {".cursor/mcp.json": 2, ".mcp.json": 1}


def names_server(rule: str, server: str) -> bool:
    """Whether a permission rule names an MCP server, whole, by tool or by a glob."""
    if rule == f"mcp__{server}" or rule.startswith(f"mcp__{server}__"):
        return True
    return "*" in rule and f"mcp__{server}__tool".startswith(rule.split("*", 1)[0])


def test_the_host_table_records_each_hosts_browser_tools_and_their_limit() -> None:
    rows = [cells(r) for r in table_rows(RUN_SLICE_MD.read_text("utf-8"), HOST_TABLE)]
    browser = [row for row in rows if row[0].startswith("browser tools")]
    assert len(browser) == 1 and len(browser[0]) == 4 and all(browser[0]), browser
    label = browser[0][0]
    assert "owner, 2026-12-06" in label and "this row and its test: default" in label, label
    # each host's decision and limit tokens: every subject is named in exactly one clause (cells
    # split on "; "), which holds its tokens and ends with its decision and limit
    for host, wanted in BROWSER_CLAUSES.items():
        clauses = browser[0][host].split("; ")
        for subject, tokens, ending in wanted:
            naming = [c for c in clauses if subject in c]
            assert len(naming) == 1, (host, subject, clauses)
            assert all(t in naming[0] for t in tokens), (host, subject, naming[0])
            assert naming[0].endswith(ending), (host, subject, naming[0])
            # nothing between the subject and its decision states another decision
            between = naming[0][: len(naming[0]) - len(ending)].split(subject, 1)[1]
            if ending.startswith(": "):
                assert ": " not in between and "allowed" not in between, (host, naming[0])
    # no tool is recorded denied, prompting the owner, or signed in as the owner: in auto mode
    # (Claude Code) and unrestricted mode (Cursor) no prompt runs
    for cell in browser[0]:
        assert "denied" not in cell.replace("not denied", ""), cell
        assert "prompts the owner" not in cell.lower(), cell
        assert cell.count("owner prompt") == cell.count("no owner prompt"), cell
        assert "as the owner" not in cell, cell
    # what the Claude Code cell states about the repo's settings holds: no allow, ask or deny rule
    # names either browser server, glob forms included, and no `defaultMode` overrides the user's
    perms = permissions()
    for server in ("claude-in-chrome", "playwright"):
        named = [
            r for k in ("allow", "ask", "deny") for r in perms.get(k, []) if names_server(r, server)
        ]
        assert not named, (server, named)
    assert "defaultMode" not in perms, perms["defaultMode"]
    # every server in an MCP config git sees is one the row names, in its plain form
    listed = git("ls-files", "--cached", "--others", "--exclude-standard").stdout.splitlines()
    configs = [p for p in listed if Path(p).name in ("mcp.json", ".mcp.json")]
    assert ".cursor/mcp.json" in configs, configs
    for path in configs:
        assert path in MCP_CONFIGS, path
        servers = json.loads((ROOT / path).read_text("utf-8"))["mcpServers"]
        for name, entry in servers.items():
            assert MCP_SERVERS.get(name) == entry, (path, name, entry)
        if "playwright" in servers:
            assert "Playwright MCP" in browser[0][MCP_CONFIGS[path]], path
    cursor = json.loads((ROOT / ".cursor" / "mcp.json").read_text("utf-8"))["mcpServers"]
    assert "playwright" in cursor, cursor


def test_the_delegation_table_names_pre_flight_and_implement_as_well_as_the_gates() -> None:
    rows = [cells(r)[0] for r in table_rows(RUN_SLICE_MD.read_text("utf-8"), HOST_TABLE)]
    first = rows[0].lower()
    assert all(phase in first for phase in ("pre-flight", "implement", "gates")), first


def words(text: str) -> list[str]:
    """`text` as lower-case words; a file name keeps its underscores (run_grid)."""
    return re.findall(r"[a-z0-9_]+", text.lower())


def has_run(seq: list[str], run: tuple[str, ...]) -> bool:
    return any(tuple(seq[i : i + len(run)]) == run for i in range(len(seq)))


def clauses(text: str) -> list[str]:
    return [c for c in re.split(r"(?<=[.;]) ", flat(text)) if c]


#: Words that set something apart from a rule (a transcript that goes elsewhere).
EXCEPTION_MARKS = (("other", "than"), ("except",), ("apart", "from"), ("besides",))
EXCEPTION_MARKS += (("excluding",), ("elsewhere",), ("but", "not"))
#: The capture that writes its own folder: naming it beside the rule is an exception to it.
CAPTURE_NAMES = ("make e2e", "scripts/e2e_capture.py", "e2e_capture.py")


def transcript_folder_problems(workflow: str, folder: str) -> list[str]:
    """What a rule section says against "every phase's transcript goes to `folder`/", read over
    the whole section: the folder each named transcript path is in, an exception anywhere near a
    transcript, the E2E or evidence, and the capture that writes elsewhere named beside it."""
    found = []
    named = [c for c in clauses(workflow) if any(p.startswith("evidence/") for p in backticked(c))]
    found += [] if named else ["it names no transcript folder"]
    found += [c for c in named if not {"transcript", "transcripts"} & set(words(c))]
    for path in [p for p in backticked(flat(workflow)) if p.startswith("evidence/")]:
        found += [] if path.replace("cc-N", "cc-0").startswith(f"{folder}/") else [path]
    for clause in clauses(workflow):
        said = words(clause)
        about = {"transcript", "transcripts", "e2e", "evidence"} & set(said)
        found += [clause] if about and any(has_run(said, m) for m in EXCEPTION_MARKS) else []
        found += [s for s in backticked(clause) if s in CAPTURE_NAMES]
    return found


def test_every_transcript_path_the_rule_files_name_is_the_folder_the_brief_writes_to() -> None:
    # every phase's transcript, the E2E's included, goes where the brief puts the ticket's folder
    sys.path.insert(0, str(ROOT / "scripts"))
    import brief

    # a key with no folder yet, as a new ticket's is: the brief's own answer, not a copy of it
    folder = brief.evidence_dir("CC-0")
    owed = brief.brief("final", "CC-0", ["api/src/ask.py"], folder)  # the E2E transcript too
    assert f" {folder}/e2e" in owed, owed
    named = backticked(RUN_SLICE_MD.read_text("utf-8"))
    paths = [p for p in named if p.startswith("evidence/") and p.endswith(".txt")]
    assert len(paths) >= 5 and any("e2e" in p for p in paths), paths
    for path in paths:
        assert path.replace("cc-N", "cc-0").startswith(f"{folder}/"), path
    # CLAUDE.md on its own: the transcript folder it names, with no phase set apart from it
    workflow = section(CLAUDE_MD.read_text("utf-8"), "## Slice workflow")
    assert transcript_folder_problems(workflow, folder) == [], workflow


RULE = "Every phase persists to git / the PR / **Jira** before the next; "
REST = "a fresh context rebuilds from the two status commands."


@pytest.mark.parametrize(
    ("said", "true"),
    [
        ("transcripts go to `evidence/cc-N/`; ", True),
        ("transcripts, the E2E's included, go to `evidence/cc-N/`; ", True),
        ("the final and implement phases' transcripts go to `evidence/cc-N/`; ", True),
        ("transcripts other than E2E's go to `evidence/cc-N/`; ", False),
        ("transcripts go to `evidence/cc-N/`; the E2E's is the one `make e2e` writes; ", False),
        ("transcripts go to `evidence/cc-N/`; the E2E's goes elsewhere; ", False),
        ("transcripts go to `evidence/slice-<N>/`; ", False),
        ("results go to `evidence/cc-N/`; ", False),
        ("", False),
    ],
)
def test_the_folder_check_reads_the_claim_across_clauses_not_a_phase_name(
    said: str, true: bool
) -> None:
    assert (transcript_folder_problems(RULE + said + REST, "evidence/cc-0") == []) is true


#: The files the few-shot rule is about: a leak in either biases the model's table choice.
LEAK_FILES = ("api/src/prompts.py", "api/src/tools.py")
REMOVAL_MARKS = (("removed",), ("deleted",), ("no", "longer"), ("none",), ("gone",))


def leak_claims(body: str) -> tuple[set[str], list[str]]:
    """The files the rule says a leak remains in, by repository path or file name, and the
    clauses that say so. A clause that says a leak was removed claims none remains."""
    claimed: set[str] = set()
    said: list[str] = []
    for clause in clauses(body):
        if any(has_run(words(clause), m) for m in REMOVAL_MARKS):
            continue
        spans = set(backticked(clause))
        files = {p for p in LEAK_FILES if p in spans or p.rsplit("/", 1)[1] in spans}
        claimed |= files
        said += [clause] if files else []
    return claimed, said


def leak_note_problems(body: str, baseline: list[str]) -> list[str]:
    """The rule against the baseline: each baselined prompt or tool leak is quoted, the rule says
    a leak remains in exactly the files the baseline lists, beside the baseline's name."""
    entries = [line.split("#", 1)[0].strip().split("|") for line in baseline]
    leaks = [e for e in entries if len(e) == 3 and e[2] in LEAK_FILES]
    found = [phrase for _, phrase, _ in leaks if phrase not in body.lower()]
    claimed, said = leak_claims(body)
    baselined = {path for _, _, path in leaks}
    found += [] if claimed == baselined else [f"claims {sorted(claimed)}, baseline {baselined}"]
    found += [c for c in said if "evals/leakage_baseline.txt" not in backticked(c)]
    return found


def test_the_few_shot_rule_names_every_baselined_prompt_or_tool_leak_and_the_check() -> None:
    # a leak the baseline still excuses in prompts.py or tools.py is named, with the baseline;
    # the check only stops new ones (a tripwire, as review-pr.md says)
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_invariants

    rule = (ROOT / ".cursor" / "rules" / "10-api-python.mdc").read_text("utf-8")
    body = flat(rule.split("**No few-shot examples.**", 1)[1].split("Budget:", 1)[0])
    baseline = (ROOT / "evals" / "leakage_baseline.txt").read_text("utf-8").splitlines()
    assert leak_note_problems(body, baseline) == [], body
    assert "only new" in body.lower(), body
    named = body.split('"', 2)[1]
    assert named == "eval phrasing in api/src" and named in dict(check_invariants.CHECKS), body


TOOLS_LEAK = "gram4|all counties in oregon|api/src/tools.py  # CC-116"
STOPS = ' the "eval phrasing" check stops only new phrasings.'


@pytest.mark.parametrize(
    ("note", "baseline", "true"),
    [
        ("'all counties in Oregon' remains in `{f}`, baselined in `{b}`;", [TOOLS_LEAK], True),
        ("'all counties in Oregon' is still in `{F}`, baselined in `{b}`;", [TOOLS_LEAK], True),
        ("CC-116 removed the last one, from `{f}`;", [], True),
        ("CC-116 removed it from `{F}`; nothing is baselined in `{b}`;", [], True),
        (
            "'all counties in Oregon' remains in `{f}` and `{P}`, baselined in `{b}`;",
            [TOOLS_LEAK],
            False,
        ),
        ("'all counties in Oregon' remains in `{f}`;", [TOOLS_LEAK], False),
        ("'all counties in Oregon' remains in `{f}`, baselined in `{b}`;", [], False),
        ("CC-103 removed the examples;", [TOOLS_LEAK], False),
    ],
)
def test_the_leak_check_reads_which_file_the_rule_says_a_leak_remains_in(
    note: str, baseline: list[str], true: bool
) -> None:
    paths = {"f": "tools.py", "F": "api/src/tools.py", "P": "api/src/prompts.py"}
    body = note.format(**paths, b="evals/leakage_baseline.txt")
    assert (leak_note_problems(body + STOPS, baseline) == []) is true


#: What negates a step in a sentence: "skips", "runs neither ... nor", "not the transcript".
SKIP_WORDS = {"skips", "skip", "without", "neither", "nor", "no", "not", "omits"}


def capture_problems(text: str, folder: str, skipped: set[str]) -> list[str]:
    """What a description of `make e2e` says against what it does: a separate capture into
    `folder` that runs none of `skipped`, and no transcript of the brief's."""
    low = flat(text).lower()
    found = [] if folder.lower() in low else [f"names no {folder}"]
    found += [] if "separate" in words(low) else ["does not call it separate"]
    for script in sorted(skipped):
        at = low.find(script)
        found += [] if at >= 0 and SKIP_WORDS & set(words(low[:at])[-6:]) else [f"runs {script}"]
    for at in [m.start() for m in re.finditer("transcript", low)]:
        found += [] if SKIP_WORDS & set(words(low[:at])[-6:]) else ["calls it a transcript"]
    return found


def make_e2e_run(root: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, set[str]]:
    """The folder `make e2e` writes and the scripts it runs: its recipe line, run against `root`
    with each step recorded instead of started (no network, no child process)."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import e2e_capture

    (line,) = recipe_lines("e2e:")
    line = line.replace("$(SLICE)", "7").replace("$(TICKET)", "CC-0").replace("$(PHASE)", "pre")
    argv = line.split()
    assert argv[:4] == ["uv", "run", "python", "scripts/e2e_capture.py"], argv
    ran: list[str] = []
    outs: set[Path] = set()

    def step(label: str, command: list[str], out: Path, *, quiet: bool) -> None:
        ran.extend(command)
        outs.add(out)

    def setup_check(where: Path, target: str) -> int:
        ran.append("scripts/e2e_setup.py")  # run in-process, before any step
        return 0

    monkeypatch.setattr(e2e_capture, "ROOT", root)
    monkeypatch.setattr(sys, "argv", argv[3:])
    monkeypatch.setattr(e2e_capture.e2e_setup, "check", setup_check)
    monkeypatch.setattr(e2e_capture, "_step", step)
    monkeypatch.setattr(e2e_capture, "_npm_ci", lambda npm, web, out, quiet: outs.add(out))
    for name in ("_git", "_cache", "index_hash"):
        monkeypatch.setattr(e2e_capture, name, lambda *args: "fixture")
    monkeypatch.setattr(e2e_capture, "_npm", lambda: "npm")
    assert e2e_capture.main() == 0
    (out,) = outs
    folder = out.parent.relative_to(root).as_posix().replace("slice-7", "slice-<N>") + "/"
    return folder, {Path(a).name for a in ran if a.endswith(".py")}


def recipe_lines(target: str) -> list[str]:
    makefile = (ROOT / "Makefile").read_text("utf-8").splitlines()
    body = makefile[makefile.index(target) + 1 :]
    return [line.strip() for line in body[: next(i for i, s in enumerate(body) if not s)]]


def test_every_description_of_make_e2e_names_its_folder_and_the_steps_it_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # make e2e is not section 6's transcript: another folder, no grid, no golden-place check
    folder, ran = make_e2e_run(tmp_path, monkeypatch)
    recipes = {Path(s).name for t in ("eval:", "demo:") for s in recipe_scripts(t)}
    skipped = recipes - ran
    assert skipped and "run_grid.py" in skipped, (recipes, ran)
    playbook = RUN_SLICE_MD.read_text("utf-8")
    six = [s for s in sentences(section(playbook, "## 6. ")) if "make e2e" in s]
    assert six, "section 6 does not describe make e2e"
    told = [s for s in sentences(playbook) if "make e2e" in s or "e2e_capture.py" in s]
    for sentence in told:
        assert capture_problems(sentence, folder, skipped) == [], sentence
    # README.md's command and docs/ARCHITECTURE.md's entry for the script say the same
    readme = (ROOT / "README.md").read_text("utf-8").splitlines()
    at = next(i for i, ln in enumerate(readme) if ln.startswith("uv run python scripts/e2e_capt"))
    above = list(itertools.takewhile(lambda ln: ln.startswith("#"), reversed(readme[:at])))
    entry = " ".join([*reversed(above), readme[at]])
    assert capture_problems(entry, folder, skipped) == [], entry
    arch = (ROOT / "docs" / "ARCHITECTURE.md").read_text("utf-8").splitlines()
    at = next(i for i, ln in enumerate(arch) if ln.startswith("scripts/e2e_capture.py"))
    rest = itertools.takewhile(lambda ln: ln.startswith(" "), arch[at + 1 :])
    entry = " ".join([arch[at], *rest])
    assert capture_problems(entry, folder, skipped) == [], entry


SKIPPED = {"run_grid.py", "verify_golden_places.py"}


@pytest.mark.parametrize(
    ("said", "true"),
    [
        (
            "`make e2e` is a separate capture into `evidence/slice-<N>/` that skips `run_grid.py`"
            " and `verify_golden_places.py`, so it is not this transcript.",
            True,
        ),
        (
            "`make e2e` writes a separate capture to `evidence/slice-<N>/` and runs neither"
            " `run_grid.py` nor `verify_golden_places.py`; it is not the pre-PR transcript.",
            True,
        ),
        ("`make e2e` is a separate capture into `evidence/cc-N/` and runs no grid.", False),
        ("`make e2e` is the same capture and runs the grid.", False),
        (
            "`make e2e` is a separate capture into `evidence/slice-<N>/` that runs `run_grid.py`"
            " and `verify_golden_places.py`.",
            False,
        ),
        (
            "`make e2e` is a separate capture into `evidence/slice-<N>/` that skips `run_grid.py`"
            " and `verify_golden_places.py`; it is the pre-PR transcript.",
            False,
        ),
        (
            "`make e2e` is a capture into `evidence/slice-<N>/` that skips `run_grid.py`"
            " and `verify_golden_places.py`.",
            False,
        ),
    ],
)
def test_the_make_e2e_check_reads_the_folder_and_the_skipped_steps(said: str, true: bool) -> None:
    assert (capture_problems(said, "evidence/slice-<N>/", SKIPPED) == []) is true


#: A closed ticket no rule file may hand open work to, and the stories its own mapping hands that
#: work to (Jira: CC-104 closed as superseded, 2026-11-30).
CLOSED_TICKET = "CC-104"
SUCCESSORS = {"CC-135", "CC-154", "CC-160", "CC-161", "CC-162", "CC-163", "CC-164", "CC-165"}


def statements(text: str) -> list[str]:
    """A rule file's table rows, one each, and its other lines' sentences and clauses."""
    lines = text.splitlines()
    rows = [ln for ln in lines if ln.lstrip().startswith("|")]
    return rows + clauses("\n".join(ln for ln in lines if not ln.lstrip().startswith("|")))


def closed_ticket_problems(docs: dict[str, str]) -> list[tuple[str, str]]:
    """Each statement that names CLOSED_TICKET without a story that took its work over, and
    DESIGN.md's CC-114 instruction pointed at a PLAN that holds no such instruction."""
    found = []
    for rel, text in sorted(docs.items()):
        for said in statements(text):
            named = set(re.findall(r"CC-\d+", said))
            found += [(rel, said)] if CLOSED_TICKET in named and not named & SUCCESSORS else []
            if rel == ".claude/DESIGN.md" and "CC-114" in named and re.search(r"\bPLAN\b", said):
                found += [(rel, said)]
    return found


def test_no_rule_file_hands_open_work_to_a_closed_ticket() -> None:
    assert closed_ticket_problems(prescriptive_docs()) == []


@pytest.mark.parametrize(
    ("rel", "text", "true"),
    [
        ("CLAUDE.md", "Migration and metric gates: PLAN, CC-154, CC-160–165, CC-129–133.", True),
        ("CLAUDE.md", "CC-104's work moved to CC-162 and CC-163.", True),
        ("CLAUDE.md", "Migration and metric gates: PLAN, CC-104/129–133.", False),
        (".claude/PLAN.md", "| CC-106 | >=95% new published level | CC-104 |", False),
        (".claude/PLAN.md", "| CC-106 | >=95% new published level | CC-154, CC-160–165 |", True),
        (".claude/DESIGN.md", "One loop. CC-104 follows the corrected intent boundary.", False),
        (".claude/DESIGN.md", "Per PLAN, remove/revert the prior CC-114 workaround.", False),
        (".claude/DESIGN.md", "Do not keep the prior CC-114 workaround as a contract.", True),
    ],
)
def test_the_closed_ticket_check_reads_whether_a_successor_is_named(
    rel: str, text: str, true: bool
) -> None:
    assert (closed_ticket_problems({rel: text}) == []) is true


def test_when_unsure_asks_in_the_phases_one_question_batch_as_the_playbook_does() -> None:
    rule = (ROOT / ".cursor" / "rules" / "00-guardrails.mdc").read_text("utf-8")
    body = flat(section(rule, "## When unsure")).lower()
    assert "stop and ask" not in body, body
    assert "one question batch" in body and "with a default" in body, body
    assert "otherwise proceed" in body, body
    assert "one question batch per phase" in playbook_section(
        "## Session rules for long reviews and multi-write sessions"
    ), body
    assert "do not invent a subsystem" in body, body


def test_each_catalog_hands_its_geography_gap_to_the_tickets_that_own_it() -> None:
    # the stop for an ambiguous place or unclear level, and the removal of the word-reading
    # paths, are two gaps with their own owners (owner, 2026-12-08)
    requirements = flat((ROOT / "docs" / "requirements.md").read_text("utf-8"))
    gap = requirements.split("a gap between them is a ticket's work", 1)[1].split(")", 1)[0]
    assert set(re.findall(r"CC-\d+", gap)) == {"CC-162", "CC-163", "CC-164", "CC-165"}, gap
    ask_path = flat((ROOT / "docs" / "ask-path.md").read_text("utf-8"))
    removal = [s for s in re.split(r"(?<=\.) ", ask_path) if "word-reading paths" in s]
    assert len(removal) == 1, removal
    assert set(re.findall(r"CC-\d+", removal[0])) == {"CC-162", "CC-163", "CC-165"}, removal


def test_the_route_budget_points_at_no_route_map_the_plan_does_not_hold() -> None:
    rule = (ROOT / ".cursor" / "rules" / "10-api-python.mdc").read_text("utf-8")
    body = flat(section(rule, "## Tools are not endpoints"))
    plan = (ROOT / ".claude" / "PLAN.md").read_text("utf-8").splitlines()
    route_map = [line for line in plan if line.startswith("#") and "route" in line.lower()]
    assert "route budget is **10**" in body, body
    assert ".claude/PLAN.md" not in body or route_map, body


def test_the_coordinators_long_run_is_the_named_exception_to_the_subagent_writing_evidence() -> (
    None
):
    body = playbook_section("## Delegating the phases")
    assert "the subagent writes" in body and "a long run the coordinator starts writes" in body


def test_the_cap_names_one_rule_for_which_files_count_the_one_closure_applies() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import closure

    body = section(RUN_SLICE_MD.read_text(encoding="utf-8"), "## 5. Fixes are new code")
    assert "closure.is_gate2_name" in body and callable(closure.is_gate2_name)
    assert not any(c.startswith("gate") and "*" in c for c in backticked(body)), body


#: The rule-file sections re-wrapped at 100 columns when the E2E-owed rule landed. The rest of
#: CLAUDE.md and the .mdc files predates the limit and still has wider lines, so it is not read.
NARROW_SECTIONS = {
    "CLAUDE.md": ("## Definition of done", "## Geography is level-complete", "## Slice workflow"),
    ".cursor/rules/00-guardrails.mdc": ("# census-concierge — guardrails", "## Definition of done"),
    ".cursor/rules/40-census-domain.mdc": ("## Geography",),
}


def test_the_playbook_and_the_rewrapped_rule_sections_keep_their_prose_within_100_columns() -> None:
    # Lines are the doc budget's unit; a wider wrap would fit more text under the same count.
    text = RUN_SLICE_MD.read_text("utf-8")
    clearance = section(text, "## AC/TC clearance").splitlines()
    for line in text.splitlines():
        if len(line) > 100 and not line.startswith("|") and line not in clearance:
            assert line.startswith("claim against the thing it names"), line
    for rel, headings in NARROW_SECTIONS.items():
        rule = (ROOT / rel).read_text("utf-8")
        for heading in headings:
            body = section(rule, heading)
            wide = [line for line in body.splitlines() if len(line) > 100]
            assert body.strip() and not wide, (rel, heading, wide)


def test_starting_a_long_run_in_the_background_is_part_of_coordinating() -> None:
    first = playbook_section("## 2. The coordinator, and implement").split(". ", 1)[0]
    assert "only coordinates" in first and "background" in first


def test_the_entry_point_runs_every_phase_implement_included_in_a_fresh_context() -> None:
    text = flat((ROOT / "AGENTS.md").read_text("utf-8")).lower()
    sentence = next(s for s in text.split(". ") if "fresh context" in s)
    assert "every phase" in sentence and "implement" in sentence


def bullet(text: str, marker: str) -> str:
    """The one top-level `- ` list item of `text` that contains `marker`, on one line."""
    found = [flat(item) for item in re.split(r"\n(?=- )", text) if marker in item]
    assert len(found) == 1, (marker, found)
    return found[0]


def test_every_rule_file_names_the_bug_pass_the_delegation_table_and_the_brief_name() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import brief

    claude_code = cells(table_rows(RUN_SLICE_MD.read_text("utf-8"), HOST_TABLE)[0])[1]
    agent = backticked(claude_code.split("bug pass", 1)[1])[0]
    assert agent == brief.COLD and (ROOT / ".claude" / "agents" / f"{agent}.md").is_file()
    gate2 = section(RUN_SLICE_MD.read_text("utf-8"), "## 4. Gate 2 - cold-context review")
    workflow = flat(section(CLAUDE_MD.read_text("utf-8"), "## Slice workflow"))
    skill = (ROOT / ".claude" / "skills" / "review-pr" / "SKILL.md").read_text("utf-8")
    template = (ROOT / ".github" / "pull_request_template.md").read_text("utf-8")
    sites = {
        "run-slice.md section 4": bullet(gate2, "**generic bugs**"),
        "CLAUDE.md Slice workflow": workflow.split("cold review:", 1)[1].split(")", 1)[0],
        "review-pr SKILL.md body": flat(skill.split("---", 2)[2]),
        "PR template Gate 2 item": bullet(template, "Gate 2 run"),
    }
    for site, text in sites.items():
        assert agent in backticked(text) and "/code-review" not in text, (site, text)
    assert f"`{agent}` in Claude Code" in sites["PR template Gate 2 item"], sites


def test_the_guardrail_on_ticket_state_excepts_the_closure_file_the_playbook_enforces() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import closure

    command = ["scripts/closure.py", "check"]
    enforced = {
        words[2]
        for span in backticked(RUN_SLICE_MD.read_text("utf-8"))
        if (words := span.split())[:2] == command and len(words) > 2
    }
    assert len(enforced) == 1, enforced
    tables = set(re.findall(r"^\s+\[\[(\w+)\]\]", closure.__doc__ or "", re.MULTILINE))
    assert "amendment" in tables and "approval" in tables, tables
    rule = (ROOT / ".cursor" / "rules" / "00-guardrails.mdc").read_text("utf-8")
    guard = bullet(rule, "ticket state")
    path = enforced.pop()
    assert path in backticked(guard) and "scripts/closure.py" in backticked(guard), guard
    for table in tables:
        assert re.search(rf"\b{table}s?\b", guard), (table, guard)


def test_the_selector_rule_names_the_pool_the_rerank_reads() -> None:
    rerank = (ROOT / "api" / "src" / "retrieval" / "rerank.py").read_text("utf-8")
    depth = re.findall(r"^POOL_DEPTH = (\d+)$", rerank, re.MULTILINE)
    assert len(depth) == 1, depth
    rule = (ROOT / ".cursor" / "rules" / "30-evals-and-tests.mdc").read_text("utf-8")
    selector = bullet(rule, "**selector `@1`**")
    assert f"`POOL_DEPTH` ({depth[0]})" in selector, selector


NUMBERED = "one county or place by its number"


def test_every_host_gives_a_numbered_place_the_minimum_needs_gives_a_numbered_county() -> None:
    from src.finish import _NEEDS

    assert _NEEDS[("county", True)] == _NEEDS[("place", True)] == ("state",), _NEEDS
    # Only the bare number: a county or place by name (or by a GEOID, which goes in `named`) needs
    # nothing from _NEEDS, so the rule files' "by its number" must not grow into "a place needs".
    assert ("county", False) not in _NEEDS and ("place", False) not in _NEEDS, _NEEDS
    census = (ROOT / ".cursor" / "rules" / "40-census-domain.mdc").read_text("utf-8")
    sites = {
        "CLAUDE.md": flat(section(claude_md(), "## Geography is level-complete")),
        "40-census-domain.mdc": bullet(section(census, "## Geography"), "level-complete"),
        "docs/requirements.md": flat((ROOT / "docs" / "requirements.md").read_text("utf-8")),
        "docs/ask-path.md": flat((ROOT / "docs" / "ask-path.md").read_text("utf-8")),
    }
    for site, text in sites.items():
        assert text.count(NUMBERED) == 1, (site, text)
        # The whole unit between two ";": nothing before the phrase, and the minimum after it.
        before, after = text.split(NUMBERED, 1)
        assert before.rsplit(";", 1)[-1].strip() == "", (site, before[-80:])
        needed = after.split(";", 1)[0]
        assert needed.removeprefix(" needs").removeprefix(",").strip() == "the state", (
            site,
            needed,
        )
        assert "county or place by number" not in text, (site, text)
    for rel, text in prescriptive_docs().items():
        assert "one county by number" not in flat(text).lower(), rel


# One rule at three sites, each a whole sentence, word for word: what owes the E2E, then what does
# not. The two rule files go on with the paths and what done is for the rest.
E2E_OWED = "E2E is owed by a change touching a path in `closure.E2E_PATHS`."
E2E_EXEMPTION = (
    "A change touching none of them owes neither the pre-PR E2E (`make eval` and `make demo`)"
    " nor the post-merge E2E."
)
E2E_PATHS_AND_DONE = (
    "Those paths: `api/src`, `evals/`, `web/`, the Makefile, the dependency pins, `data/`, the"
    " run-harness scripts; for any other change done is a green `make check` and"
    " `scripts/closure.py check`."
)
# The groups E2E_PATHS_AND_DONE names, beside the directories it lists in backticks.
E2E_GROUPS = ("the Makefile", "the dependency pins", "the run-harness scripts")
# Run by neither recipe nor imported by a script they run: it builds the index both recipes read.
HARNESS_BUILDS = {"scripts/build_index.py"}


def sentences(text: str) -> list[str]:
    parts = flat(text).split(". ")
    return [part + "." for part in parts[:-1]] + parts[-1:]


def recipe_scripts(target: str) -> set[str]:
    """The `scripts/` files the Makefile's `target` recipe runs (tab-indented, to a blank line)."""
    makefile = (ROOT / "Makefile").read_text("utf-8").splitlines()
    recipe = makefile[makefile.index(target) + 1 :]
    body = recipe[: next(i for i, line in enumerate(recipe) if not line.startswith("\t"))]
    return {w for line in body for w in line.split() if w.startswith("scripts/")}


def imported_scripts(roots: set[str]) -> set[str]:
    """`roots` and every `scripts/` module they import, at any depth, read with `ast`."""
    seen: set[str] = set()
    todo = sorted(roots)
    while todo:
        rel = todo.pop()
        if rel in seen:
            continue
        seen.add(rel)
        for node in ast.walk(ast.parse((ROOT / rel).read_text("utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            else:
                continue
            todo += [f"scripts/{n}.py" for n in names if (ROOT / "scripts" / f"{n}.py").is_file()]
    return seen


def test_every_host_owes_e2e_only_for_a_change_touching_a_path_closure_names() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import closure

    paths = {e.rstrip("/") for e in closure.E2E_PATHS}
    dirs = {e.rstrip("/") for e in closure.E2E_PATHS if e.endswith("/")}
    workspace = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["uv"]
    run = {target: recipe_scripts(target) for target in ("eval:", "demo:")}
    groups = {
        "the Makefile": {"Makefile"},
        # The uv workspace's pins: the lock, the root and each member's pyproject.toml.
        "the dependency pins": {"pyproject.toml", "uv.lock"}
        | {f"{member}/pyproject.toml" for member in workspace["workspace"]["members"]},
        "the run-harness scripts": imported_scripts(run["eval:"] | run["demo:"]) | HARNESS_BUILDS,
    }
    assert all(run.values()) and set(groups) == set(E2E_GROUPS) and all(groups.values()), groups
    # Both ways: closure's files are exactly the groups, each found here without reading closure.
    assert paths - dirs == set().union(*groups.values()), (paths - dirs) ^ set().union(
        *groups.values()
    )
    tracked = git("ls-files").stdout.split()
    assert all(p in tracked for p in paths - dirs), sorted(paths - dirs - set(tracked))
    listed = E2E_PATHS_AND_DONE.split(";", 1)[0]
    assert {p.rstrip("/") for p in backticked(listed)} == dirs, backticked(listed)
    assert all(group in listed for group in E2E_GROUPS), listed

    guardrails = (ROOT / ".cursor" / "rules" / "00-guardrails.mdc").read_text("utf-8")
    playbook = RUN_SLICE_MD.read_text("utf-8")
    sites = {
        "CLAUDE.md": sentences(section(claude_md(), "## Definition of done")),
        "00-guardrails.mdc": sentences(section(guardrails, "## Definition of done")),
        "run-slice.md": sentences(
            section(playbook, "## 6. E2E, before the PR and after the merge")
        ),
    }
    for site, said in sites.items():
        assert said.count(E2E_OWED) == 1 and said.count(E2E_EXEMPTION) == 1, (site, said)
        at = said.index(E2E_OWED)
        rule = [E2E_OWED, E2E_EXEMPTION] + [E2E_PATHS_AND_DONE] * (site != "run-slice.md")
        assert said[at : at + len(rule)] == rule, (site, said[at : at + len(rule)])
    workflow = flat(section(claude_md(), "## Slice workflow"))
    assert "**E2E** when owed" in workflow and "**E2E again** when owed" in workflow, workflow
    assert "post-merge E2E, when owed, precedes" in workflow, workflow
    rows = [
        line
        for line in section(playbook, "## The pipeline").splitlines()
        if line[:3] in ("6  ", "9  ")
    ]
    assert len(rows) == 2 and all("when owed" in line for line in rows), rows
    assert "E2E before and after merge when owed" in flat(guardrails)
    for rel, text in prescriptive_docs().items():
        assert "or run-harness file owes none" not in flat(text).lower(), rel
        assert "owes neither the pre-PR `make demo`" not in flat(text), rel


# The other sites that ask for an E2E, its scoreboard or the sealed-set gap, and what each asks it
# with. Every sentence holding one of these must make the demand conditional on the run being
# owed: "when owed", "a PR that owes E2E", ...
E2E_DEMANDS = {
    "CLAUDE.md": ("quote the scoreboard",),
    ".cursor/rules/00-guardrails.mdc": ("quote the printed scoreboard",),
    "docs/playbooks/review-pr.md": (
        "`make eval` and `make demo` scoreboard",
        "`make demo` output is",
        "post-merge E2E",
    ),
    ".claude/DESIGN.md": ("`make demo` is done", "post-merge E2E", "minus sealed is <= 10"),
    ".claude/PLAN.md": ("did not regress", "post-merge E2E"),
    ".cursor/rules/30-evals-and-tests.mdc": ("`make demo` output is", "minus sealed is <= 10"),
    "docs/playbooks/run-slice.md": (
        "has not been demonstrated",
        "(gates, E2E",
        "Refresh the matrix with",
        "carries the **close card**",
    ),
    ".github/pull_request_template.md": ("did not regress", "DEMO/MISSES scoreboard"),
}
# AC3's rule, the same sentence at each site that sets the sealed-set run at story close.
SEALED_EXEMPTION = (
    "A story whose changes touch none of `closure.E2E_PATHS` owes no sealed-set run at story close."
)


OWE_WORDS = {"owe", "owes", "owed"}
CONDITIONS = {"when", "if", "that"}  # "when owed", "a PR that owes E2E"; "unless owed" negates
EITHER_WAY = ("or not", "every change", "regardless", "either way")  # "owed or not"
# between the condition and the owe-word, these turn it around: "if not owed", "that every PR owes"
NOT_ONLY_WHEN_OWED = {"not", "no", "never", "none", "nothing", "neither"}
NOT_ONLY_WHEN_OWED |= {"every", "all", "each", "any"}
NEGATIONS = {"not", "no", "never"}  # within two words before the condition: "not only when owed"


def negates(words: list[str], within: set[str]) -> bool:
    return any(w in within or w.endswith(("n't", "n’t")) for w in words)  # "isn't"


def conditional_on_owed(sentence: str) -> bool:
    """Whether the demand depends on the run being owed: "owe", "owes" or "owed" as a word
    ("however" does not count) within three words after a condition, with no negation or
    universal between the two nor a negation just before the condition, and nothing saying it
    holds either way."""
    if any(phrase in " ".join(sentence.lower().split()) for phrase in EITHER_WAY):
        return False
    words = [w.strip("*`,.;:()[]").lower() for w in sentence.split()]
    return any(
        words[j] in CONDITIONS
        and not negates(words[j + 1 : i], NOT_ONLY_WHEN_OWED)
        and not negates(words[max(0, j - 2) : j], NEGATIONS)
        for i, word in enumerate(words)
        if word in OWE_WORDS
        for j in range(max(0, i - 3), i)
    )


def test_a_word_holding_owe_does_not_make_a_demand_conditional() -> None:
    assert conditional_on_owed("A PR that owes E2E (section 6) is not finished.")
    assert conditional_on_owed("Run the steps (gates, E2E when owed) without asking.")
    assert not conditional_on_owed("A PR not demonstrated is not finished, however good it looks.")


@pytest.mark.parametrize(
    "sentence",
    [
        "The post-merge E2E is owed by every change.",
        "`make demo` output is the evidence, owed or not.",
        "Whether or not owed, the post-merge E2E precedes Done.",
        "When owed or not, quote the scoreboard.",
        "The E2E is owed; run it before Done.",
        "Even when not owed, quote the scoreboard in the PR.",
        "If not owed, the post-merge E2E still precedes Done.",
        "Unless owed elsewhere, the post-merge E2E precedes Done for all work.",
        "Quote the scoreboard that every PR owes.",
        "The post-merge E2E, that all work owes, precedes Done.",
        "Even when none is owed, quote the scoreboard in the PR.",
        "When nothing is owed, the post-merge E2E still precedes Done.",
        "When neither is owed, quote the scoreboard anyway.",
        "Even if it isn't owed, quote the scoreboard.",
        "Not only when owed: quote the scoreboard in the PR.",
        "Required, never just if owed: the post-merge E2E precedes Done.",
        "When no change owes it, the post-merge E2E still precedes Done.",
        "If never owed, quote the scoreboard all the same.",
        "Quote the scoreboard that each PR owes.",
        "Quote the scoreboard that any PR owes.",
    ],
)
def test_an_unconditional_demand_holding_an_owe_word_is_not_conditional(sentence: str) -> None:
    assert not conditional_on_owed(sentence)


def test_every_site_that_asks_for_the_e2e_asks_for_it_only_when_owed() -> None:
    for rel, demands in E2E_DEMANDS.items():
        said = sentences((ROOT / rel).read_text("utf-8"))
        for demand in demands:
            holding = [s for s in said if demand in s]
            assert holding, (rel, demand)  # reworded: point this test at the new wording
            assert all(conditional_on_owed(s) for s in holding), (rel, holding)
    # The PR template restates the rule where the evidence goes, word for word.
    template = flat((ROOT / ".github" / "pull_request_template.md").read_text("utf-8"))
    evidence = template.split("## Evidence", 1)[1].split("## Checklist", 1)[0]
    assert E2E_OWED in evidence and E2E_EXEMPTION in evidence, evidence


def test_every_site_that_sets_the_sealed_set_run_exempts_a_story_owing_no_e2e() -> None:
    sites = {
        "CLAUDE.md": section(claude_md(), "## Traps"),
        ".claude/DESIGN.md": section(
            (ROOT / ".claude" / "DESIGN.md").read_text("utf-8"), "## 8. Anti-drift harness"
        ),
        ".cursor/rules/30-evals-and-tests.mdc": (
            ROOT / ".cursor" / "rules" / "30-evals-and-tests.mdc"
        ).read_text("utf-8"),
        "run-slice.md": section(
            RUN_SLICE_MD.read_text("utf-8"), "## 6. E2E, before the PR and after the merge"
        ),
        ".claude/PLAN.md": (ROOT / ".claude" / "PLAN.md").read_text("utf-8"),
    }
    for site, text in sites.items():
        said = sentences(text)
        assert said.count(SEALED_EXEMPTION) == 1, (site, said)
        # it follows the sentence that sets the run, so the two are read together
        assert "sealed" in said[said.index(SEALED_EXEMPTION) - 1], (site, said)


def test_an_empty_urls_list_after_a_limit_refusal_is_not_before_build_url() -> None:
    ask = (ROOT / "docs" / "ask-path.md").read_text("utf-8")
    requirements = (ROOT / "docs" / "requirements.md").read_text("utf-8")
    assert "stopped before `build_url`" not in ask
    sentence = ask.split("Empty `urls[]` means", 1)[1].split("##", 1)[0]
    assert "refused_urls[]" in sentence and "build_url" in sentence
    contract = ask.split("## Contract", 1)[1].split("## Years", 1)[0]
    assert "refused_urls[]" in contract and "build_url" in contract
    assert "refused_urls[]" in requirements and "would have sent it" in requirements


def test_prescriptive_doc_checks_stay_on_the_host_e2e_test() -> None:
    host = test_every_host_owes_e2e_only_for_a_change_touching_a_path_closure_names
    refusal = test_an_empty_urls_list_after_a_limit_refusal_is_not_before_build_url
    assert "prescriptive_docs()" in inspect.getsource(host)
    assert "prescriptive_docs()" not in inspect.getsource(refusal)
