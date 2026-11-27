"""The Claude Code hook that keeps Gate 2's bug pass cold, and what sends work to that agent."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".claude" / "hooks"))

import gate2  # noqa: E402


def gate(
    capsys: pytest.CaptureFixture[str], call: Any, session: object = None
) -> dict[str, Any] | None:
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": call}
    gate2.agent_gate(payload | {"transcript_path": session})
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"] if out else None


def session_on(path: Path, *rows: dict[str, Any]) -> str:
    """A transcript whose rows are the given entries, oldest first."""
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in [{"type": "summary"}, *rows]), "utf-8"
    )
    return str(path)


def said(model: object, **entry: Any) -> dict[str, Any]:
    return {"message": {"model": model, "usage": {"input_tokens": 1}}, **entry}


OPUS, SONNET = "claude-opus-5-5", "claude-sonnet-5-5"
COLD = {"subagent_type": gate2.GATE2_AGENT, "description": "Gate 2 cold review", "prompt": "p"}


@pytest.mark.parametrize(
    ("agent", "label"),
    [
        ("general-purpose", "Gate 2 cold review, CC-1"),
        ("general-purpose", "gate2 re-run on fixes"),
        ("fork", "Gate-2 review"),
        (None, "GATE 2"),
        ("general-purpose", "Gate_2 review"),
        # the invariants pass goes through only when the label says nothing else
        ("general-purpose", "Gate 2 bug pass and invariants"),
        ("general-purpose", "Gate 2 cold review, then review-pr"),
        ("general-purpose", "Gate 2: review PR 151"),
        ("general-purpose", "Gate 2: /code-review then review-pr"),
        ("general-purpose", "Gate 2 code review, then invariants"),
        ("general-purpose", "Gate 2 full review incl. invariants"),
        ("general-purpose", "Gate 2 re-run on fixes (invariants too)"),
        ("general-purpose", "Gate 2 pass on the fixes"),
    ],
)
def test_a_gate_2_call_to_any_other_agent_is_denied_and_told_which_agent_to_use(
    capsys: pytest.CaptureFixture[str], agent: str | None, label: str
) -> None:
    decision = gate(capsys, {"subagent_type": agent, "description": label, "prompt": "p"})
    assert decision is not None and decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    assert gate2.GATE2_AGENT in decision["permissionDecisionReason"]


@pytest.mark.parametrize(
    ("agent", "label"),
    [
        (gate2.GATE2_AGENT, "Gate 2 cold review, CC-1"),
        ("general-purpose", "Gate 1 mutation check"),
        ("general-purpose", "Gate 2 invariants pass"),
        ("general-purpose", "Gate-2 review-pr invariants pass, CC-1"),
        ("general-purpose", "gate2 project invariants: re-run on the fix commit for slice 6"),
        ("general-purpose", "Read a file"),
        # "gate two" is also an ordinary verb and number
        ("general-purpose", "Gate two endpoints behind auth"),
        # "gate" then "2" only across a word edge: none of these names Gate 2
        ("general-purpose", "Investigate 2 failing tests"),
        ("general-purpose", "Aggregate 2 eval runs"),
        ("general-purpose", "Delegate 2 lookups"),
        ("general-purpose", "Gate 20 smoke"),
        ("general-purpose", "Gate 2nd look"),
    ],
)
def test_the_cold_agent_the_invariants_pass_and_other_work_go_through(
    capsys: pytest.CaptureFixture[str], agent: str, label: str
) -> None:
    call = {"subagent_type": agent, "description": label, "prompt": "Gate 2 is named here too"}
    assert gate(capsys, call) is None


@pytest.mark.parametrize("call", [None, "text", [], {}, {"description": None}])
def test_a_call_the_gate_cannot_read_goes_through_without_an_error(
    capsys: pytest.CaptureFixture[str], call: Any
) -> None:
    assert gate(capsys, call) is None


@pytest.mark.parametrize("override", [{"model": "fable"}, {"effort": "low"}])
def test_the_cold_agent_called_with_its_own_model_or_effort_is_denied(
    capsys: pytest.CaptureFixture[str], override: dict[str, str]
) -> None:
    # a `model` on the call beats the agent file's, so the review would run on the caller's choice
    call = {"subagent_type": gate2.GATE2_AGENT, "description": "Read a file", **override}
    decision = gate(capsys, call)
    assert decision is not None and decision["permissionDecision"] == "deny"


def test_a_session_on_the_reviewers_own_model_must_move_the_review_to_the_fallback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session = session_on(tmp_path / "t.jsonl", said(SONNET), said(OPUS))
    decision = gate(capsys, COLD, session)
    assert decision is not None and decision["permissionDecision"] == "deny"
    assert gate2.GATE2_FALLBACK in decision["permissionDecisionReason"]
    assert gate(capsys, COLD | {"model": gate2.GATE2_FALLBACK}, session) is None
    # not to any other model, not back to its own, and still at the agent file's effort
    for override in ({"model": "haiku"}, {"model": gate2.GATE2_MODEL}):
        assert gate(capsys, COLD | override, session) is not None
    assert (
        gate(capsys, COLD | {"model": gate2.GATE2_FALLBACK, "effort": "low"}, session) is not None
    )


def test_the_first_denial_already_names_the_fallback_to_a_session_that_needs_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    call = {"subagent_type": "general-purpose", "description": "Gate 2 review"}
    for model, named in ((OPUS, True), (SONNET, False)):
        decision = gate(capsys, call, session_on(tmp_path / "t.jsonl", said(model)))
        assert decision is not None
        assert (f"`{gate2.GATE2_FALLBACK}`" in decision["permissionDecisionReason"]) is named


@pytest.mark.parametrize("end", ["\n", ""])
def test_a_one_line_transcript_keeps_its_row_and_a_same_model_review_is_denied(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], end: str
) -> None:
    path = tmp_path / "t.jsonl"
    path.write_bytes((json.dumps(said(OPUS)) + end).encode())
    assert ctx.caller_model(str(path)) == OPUS
    decision = gate(capsys, COLD, str(path))
    assert decision is not None and decision["permissionDecision"] == "deny"


def tail_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[str], tail: int
) -> list[str]:
    """newest_rows of a transcript of these rows, oldest first, read with TAIL set to tail."""
    path = tmp_path / "t.jsonl"
    path.write_bytes("".join(row + "\n" for row in rows).encode())
    monkeypatch.setattr(ctx, "TAIL", tail)
    return ctx.newest_rows(str(path))


def test_a_transcript_of_exactly_tail_bytes_keeps_its_first_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, last = json.dumps(said(OPUS)), json.dumps({"type": "user"})
    rows = tail_of(tmp_path, monkeypatch, [first, last], len(first) + len(last) + 2)
    assert rows == ["", last, first]


@pytest.mark.parametrize(("over", "kept"), [(1, True), (2, False)])
def test_a_transcript_just_over_tail_drops_its_first_row_only_once_the_read_cuts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, over: int, kept: bool
) -> None:
    # one byte over: the read starts at byte 0, so the first row is whole; two over: it is cut
    first, last = json.dumps(said(SONNET)), json.dumps(said(OPUS))
    size = len(first) + len(last) + 2
    rows = tail_of(tmp_path, monkeypatch, [first, last], size - over)
    assert rows == (["", last, first] if kept else ["", last])


def test_a_window_that_starts_inside_a_row_drops_that_rows_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    older, newest = json.dumps(said(SONNET)), json.dumps(said(OPUS))
    # the window holds the last 5 bytes of the older row, its newline, and the newest row
    assert tail_of(tmp_path, monkeypatch, [older, newest], len(newest) + 7) == ["", newest]


def test_a_window_that_starts_on_a_row_keeps_that_whole_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    older, newest = json.dumps(said(SONNET)), json.dumps(said(OPUS))
    assert tail_of(tmp_path, monkeypatch, [older, newest], len(newest) + 1) == ["", newest]


def test_a_row_holding_a_unicode_line_separator_is_still_one_row(tmp_path: Path) -> None:
    newest = {"message": {"model": OPUS, "usage": {"input_tokens": 7}, "text": "a\u2028b\x85c"}}
    path = tmp_path / "t.jsonl"
    rows = [{"type": "summary"}, said(SONNET), newest]
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    assert gate2.caller_model(str(path)) == OPUS


def test_a_session_on_another_model_gets_the_agent_files_model_and_no_fallback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session = session_on(tmp_path / "t.jsonl", said(OPUS), said(SONNET))  # the newest decides
    assert gate(capsys, COLD, session) is None
    assert gate(capsys, COLD | {"model": gate2.GATE2_FALLBACK}, session) is not None


def test_the_callers_model_is_the_newest_main_thread_message_a_model_wrote(
    tmp_path: Path,
) -> None:
    rows = [said(SONNET), said("Claude-Opus-5-5"), said(SONNET, isSidechain=True)]
    rows += [said("<synthetic>"), said(None), said(7), {"message": "text"}, {"type": "user"}]
    assert gate2.caller_model(session_on(tmp_path / "t.jsonl", *rows)) == "claude-opus-5-5"


@pytest.mark.parametrize("session", [None, "", 7, "/no/such/file"])
def test_a_session_whose_model_cannot_be_read_gets_the_agent_files_model(
    capsys: pytest.CaptureFixture[str], session: object
) -> None:
    assert gate2.caller_model(session) is None
    assert gate(capsys, COLD, session) is None
    assert gate(capsys, COLD | {"model": gate2.GATE2_FALLBACK}, session) is not None


def test_the_caller_check_is_for_the_gate_2_agent_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session = session_on(tmp_path / "t.jsonl", said(OPUS))
    for call in (
        {"subagent_type": "general-purpose", "description": "Read a file", "model": "opus"},
        {"subagent_type": "general-purpose", "description": "Gate 2 invariants pass"},
        {"subagent_type": "general-purpose", "description": "Gate 1 mutation check"},
    ):
        assert gate(capsys, call, session) is None


def test_a_label_that_is_not_text_is_still_read(capsys: pytest.CaptureFixture[str]) -> None:
    assert gate(capsys, {"description": ["Gate 2"]}) is not None


def test_the_hook_command_denies_on_stdout_and_exits_zero() -> None:
    call = {"tool_input": {"subagent_type": "general-purpose", "description": "Gate 2 review"}}
    done = subprocess.run(
        [sys.executable, str(ROOT / ".claude" / "hooks" / "gate2.py"), "agent-gate"],
        input=json.dumps(call),
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_the_committed_settings_put_the_gate_before_every_agent_call() -> None:
    hooks = json.loads((ROOT / ".claude" / "settings.json").read_text("utf-8"))["hooks"]
    commands = [
        h["command"]
        for group in hooks["PreToolUse"]
        if "Agent" in group["matcher"].split("|")
        for h in group["hooks"]
    ]
    # `|| true`: a checkout without the script must not block every subagent with python's exit 2
    assert any(".claude/hooks/gate2.py" in c and c.endswith('gate2.py" || true') for c in commands)


def test_the_agent_the_gate_names_is_committed_and_names_its_own_model_and_effort() -> None:
    text = (ROOT / ".claude" / "agents" / f"{gate2.GATE2_AGENT}.md").read_text("utf-8")
    head = dict(
        line.split(": ", 1) for line in text.split("---")[1].strip().splitlines() if ": " in line
    )
    assert head["name"] == gate2.GATE2_AGENT
    # The hook compares the caller's model with this one, so the two must name the same model.
    assert head["model"] == gate2.GATE2_MODEL != gate2.GATE2_FALLBACK
    assert head["effort"]  # without one, the agent need not run at the session's level


@pytest.mark.parametrize("rel", ["docs/playbooks/run-slice.md", "scripts/brief.py"])
def test_everything_that_sends_gates_to_a_subagent_names_the_agent_the_gate_allows(
    rel: str,
) -> None:
    # Each one sends gates to a general-purpose subagent, which the gate denies for Gate 2.
    assert gate2.GATE2_AGENT in (ROOT / rel).read_text("utf-8")


def test_the_gate_2_brief_sends_the_bug_pass_to_the_cold_agent_and_no_other_phase_does() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import brief

    assert brief.COLD == gate2.GATE2_AGENT

    def handoff(phase: str) -> str:
        return " ".join(brief.brief(phase, "CC-9", [], "evidence/slice-9/cc-9").split())

    second = handoff("gate2")
    assert f"First the {gate2.GATE2_AGENT} agent" in second and "not fork" not in second
    # the cold transcript has a named file, and the second agent is told not to redo that pass
    assert second.count("gate2-cold.txt") == 2
    gate1 = handoff("gate1")
    assert gate2.GATE2_AGENT not in gate1 and "general-purpose subagent, not fork" in gate1


def test_the_gate_is_the_only_hook_and_it_runs_before_agent_calls_only() -> None:
    # The session-start reminder and the context warnings are gone (CC-146 AC6, as amended).
    hooks = json.loads((ROOT / ".claude" / "settings.json").read_text("utf-8"))["hooks"]
    assert list(hooks) == ["PreToolUse"]
    commands = [h["command"] for group in hooks["PreToolUse"] for h in group["hooks"]]
    assert len(commands) == 1
    tracked = subprocess.run(
        ["git", "ls-files", ".claude/hooks"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert tracked.stdout.split() == [".claude/hooks/gate2.py"]
