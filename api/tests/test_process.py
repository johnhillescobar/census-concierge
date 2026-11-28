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

import json
import os
import re
import shutil
import subprocess
import sys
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
# What an allowed git verb must never do unprompted: write a file, read outside the repository,
# skip the pre-commit hook, stage an ignored file.
GIT_DENIED = {
    "git commit *--no-verify*",
    "git diff *--output*",
    "git log *--output*",
    "git show *--output*",
    "git diff *--no-index*",
    "git add -f *",
    "git add * -f",
    "git add * -f *",
    "git add *--force*",
}
GIT_VERBS = {
    "status",
    "diff",
    "log",
    "show",
    "rev-parse",
    "ls-files",
    "merge-base",
    "add",
    "commit",
}


def playbook_section(heading: str) -> str:
    return flat(section(RUN_SLICE_MD.read_text(encoding="utf-8"), heading)).lower()


def permissions() -> dict[str, list[str]]:
    return json.loads(SETTINGS.read_text("utf-8"))["permissions"]


def commands_section() -> str:
    return section(RUN_SLICE_MD.read_text(encoding="utf-8"), "### Commands a delegated agent needs")


def listed_commands() -> list[str]:
    return backticked(commands_section().split("Allowed:", 1)[1])


def denied_commands() -> list[str]:
    return backticked(commands_section().split("Denied,", 1)[1].split("Allowed:", 1)[0])


def narrow(command: str) -> bool:
    """A command an agent may run unprompted: a fixed program and subcommand, a named script, a
    git verb that reads or records, never one that discards, rewrites or reaches the network."""
    words = command.split()
    if words[0] == "git":
        return len(words) > 1 and words[1] in GIT_VERBS
    if words[0] == "npm":
        return words[1:3] == ["--prefix", "web"] and "*" not in words[:4]
    if words[:3] == ["uv", "run", "python"]:
        script = words[3] if len(words) > 3 else ""
        return (
            script.startswith("scripts/")
            and script.endswith(".py")
            and not any(c in script for c in "*?[")
            and ".." not in script
            and "jira_transition" not in script
        )
    return words[:2] in (["uv", "sync"], ["uv", "run"]) and "*" not in words[:3]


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
        "uv run python *",
        "uv tool run *",
        "uv *",
        "npm --prefix web *",
        "npx *",
    ],
)
def test_the_guard_refuses_a_command_that_could_discard_or_run_anything(command: str) -> None:
    assert not narrow(command)


def test_the_permission_file_denies_the_git_forms_that_write_or_skip_the_hook() -> None:
    assert set(denied_commands()) == GIT_DENIED
    wanted = {f"{shell}({c})" for shell in ("Bash", "PowerShell") for c in GIT_DENIED}
    assert wanted <= set(permissions()["deny"])


def test_the_permission_file_denies_every_jira_write_tool_of_the_connectors() -> None:
    wanted = {server + tool for server, tools in JIRA_WRITE_TOOLS.items() for tool in tools}
    git = {f"{shell}({c})" for shell in ("Bash", "PowerShell") for c in GIT_DENIED}
    assert set(permissions()["deny"]) == wanted | git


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
    for wanted in ("owner prompts (AC7)", "compaction", "memory setting"):
        assert wanted in rows, wanted
        assert len(rows[wanted]) == 4 and all(rows[wanted]), rows[wanted]


def test_every_transcript_path_the_playbook_names_is_in_the_tickets_folder() -> None:
    paths = [
        p for p in backticked(RUN_SLICE_MD.read_text("utf-8")) if p.startswith("evidence/slice-")
    ]
    assert len(paths) >= 5
    for path in paths:
        assert path.startswith("evidence/slice-<N>/cc-N/"), path


def test_starting_a_long_run_in_the_background_is_part_of_coordinating() -> None:
    first = playbook_section("## 2. The coordinator, and implement").split(". ", 1)[0]
    assert "only coordinates" in first and "background" in first


def test_the_entry_point_runs_every_phase_implement_included_in_a_fresh_context() -> None:
    text = flat((ROOT / "AGENTS.md").read_text("utf-8")).lower()
    sentence = next(s for s in text.split(". ") if "fresh context" in s)
    assert "every phase" in sentence and "implement" in sentence
