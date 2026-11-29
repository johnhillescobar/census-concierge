"""The ticket reader: a ticket and its last comments, all or nothing, from any checkout."""

from __future__ import annotations

import os
import subprocess
import sys
import urllib.error
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import jira_fetch as jf  # noqa: E402
import jira_transition as jt  # noqa: E402

ISSUE = {
    "key": "CC-9",
    "fields": {
        "summary": "A ticket",
        "status": {"name": "In Progress"},
        "issuetype": {"name": "Story"},
        "description": {
            "type": "doc",
            "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": "AC1. it works"}]}
            ],
        },
    },
}


def comment(when: str, text: str) -> dict[str, Any]:
    body = {
        "type": "doc",
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
    }
    return {"created": when, "author": {"displayName": "Owner"}, "body": body}


def run(monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    monkeypatch.setattr(jf, "load_env", lambda root=jf.ROOT: None)
    monkeypatch.setenv("ATLASSIAN_AGENT_EMAIL", "agent@example.com")
    monkeypatch.setenv("ATLASSIAN_AGENT_API_TOKEN", "t")
    monkeypatch.setattr(sys, "argv", ["jira_fetch.py", *argv])
    return jf.main()


def test_md_prints_the_description_then_the_last_comments_oldest_first(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # bodies the header cannot contain: it says "oldest first", so "first" would match it
    newest_first = [comment("2026-11-26", "body-two"), comment("2026-11-25", "body-one")]
    asked: list[str] = []

    def api(method: str, path: str, body: Any = None) -> dict[str, Any]:
        asked.append(path)
        return {"comments": newest_first} if "/comment" in path else ISSUE

    monkeypatch.setattr(jf, "_api", api)
    assert run(monkeypatch, "issue", "cc-9", "--md", "--comments", "2") == 0
    out = capsys.readouterr().out
    assert "AC1. it works" in out
    assert out.index("AC1. it works") < out.index("body-one") < out.index("body-two")
    assert any("orderBy=-created" in p and "maxResults=2" in p for p in asked)


@pytest.mark.parametrize("error", [urllib.error.URLError("no route"), TimeoutError("timed out")])
@pytest.mark.parametrize("failing_call", [1, 2])  # the issue itself, or its comments after it
def test_an_unreachable_jira_exits_non_zero_and_prints_no_ticket_text(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
    failing_call: int,
) -> None:
    calls: list[str] = []
    real_api = jf._api

    def urlopen(request: Any, timeout: float) -> Any:
        calls.append(request.full_url)
        if len(calls) == failing_call:
            raise error

        class Response:
            def __enter__(self) -> Response:
                return self

            def __exit__(self, *exc: object) -> None:
                return None

            def read(self) -> bytes:
                import json

                return json.dumps(ISSUE).encode()

        return Response()

    monkeypatch.setattr(jf.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(jf, "_api", real_api)
    with pytest.raises(SystemExit) as stopped:
        run(monkeypatch, "issue", "CC-9", "--md")
    assert stopped.value.code != 0
    assert capsys.readouterr().out == ""
    assert len(calls) == failing_call


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)


@pytest.fixture
def main_and_worktree(tmp_path: Path) -> tuple[Path, Path]:
    main = tmp_path / "main"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    git(
        main,
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "x",
    )
    (main / ".env").write_text("JIRA_FETCH_TEST_VALUE=from-main\n", encoding="utf-8")
    worktree = tmp_path / "wt"
    git(main, "worktree", "add", "-q", "-b", "side", str(worktree))
    return main, worktree


def test_a_worktree_with_no_env_reads_the_main_checkouts(
    main_and_worktree: tuple[Path, Path],
) -> None:
    main, worktree = main_and_worktree
    assert not (worktree / ".env").exists()
    assert jf.env_file(worktree).resolve() == (main / ".env").resolve()


def test_a_checkouts_own_env_comes_first(main_and_worktree: tuple[Path, Path]) -> None:
    _, worktree = main_and_worktree
    (worktree / ".env").write_text("X=1\n", encoding="utf-8")
    assert jf.env_file(worktree) == worktree / ".env"


def test_no_env_anywhere_is_none(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    assert jf.env_file(tmp_path) is None


def test_the_transition_script_loads_the_main_checkouts_env_from_a_worktree(
    monkeypatch: pytest.MonkeyPatch, main_and_worktree: tuple[Path, Path]
) -> None:
    _, worktree = main_and_worktree
    monkeypatch.setenv("JIRA_FETCH_TEST_VALUE", "unset")
    monkeypatch.delenv("JIRA_FETCH_TEST_VALUE")
    monkeypatch.setattr(jt, "ROOT", worktree)
    jt._load_env()
    assert os.environ.get("JIRA_FETCH_TEST_VALUE") == "from-main"


def node(kind: str, *content: dict[str, Any], **attrs: Any) -> dict[str, Any]:
    return {"type": kind, "content": list(content), "attrs": attrs}


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


@pytest.mark.parametrize(
    ("body", "shown"),
    [
        (node("doc", node("codeBlock", text("make check"))), "make check"),
        (
            node("doc", node("taskList", node("taskItem", text("rerun AC4"), state="TODO"))),
            "rerun AC4",
        ),
        (
            node("doc", node("decisionList", node("decisionItem", text("keep the waiver")))),
            "keep the waiver",
        ),
        (node("doc", node("paragraph", text("ask "), node("mention", text="@Owner"))), "@Owner"),
        (
            node("doc", node("paragraph", node("inlineCard", url="https://example.com/pr/1"))),
            "https://example.com/pr/1",
        ),
        (node("doc", node("paragraph", node("emoji", shortName=":x:", text=":x:"))), ":x:"),
        (node("doc", node("paragraph", node("date", timestamp="1764115200000"))), "2025-11-26"),
        (
            node("doc", node("blockCard", url="https://example.com/pr/2")),
            "https://example.com/pr/2",
        ),
        (node("doc", node("paragraph", node("emoji", shortName=":tada:"))), ":tada:"),
        (node("doc", node("paragraph", node("status", text="BLOCKED", color="red"))), "BLOCKED"),
    ],
)
def test_a_comment_keeps_text_that_is_not_a_plain_paragraph(
    body: dict[str, Any], shown: str
) -> None:
    out = jf.issue_markdown(ISSUE, [{"created": "2026-11-26", "author": {}, "body": body}])
    assert shown in out and "(empty)" not in out


# --------------------------------------------------------------------------
# The account the scripts sign in as


def test_the_scripts_sign_in_with_the_agent_pair_and_never_fall_back_to_the_owners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64

    monkeypatch.setenv("ATLASSIAN_EMAIL", "owner@example.com")
    monkeypatch.setenv("ATLASSIAN_API_TOKEN", "owner-token")
    monkeypatch.setenv("ATLASSIAN_AGENT_EMAIL", "agent@example.com")
    monkeypatch.setenv("ATLASSIAN_AGENT_API_TOKEN", "agent-token")
    for header in (jf._auth_header(), jt._auth_header()):
        sent = base64.b64decode(header["Authorization"].removeprefix("Basic ")).decode()
        assert sent == "agent@example.com:agent-token"
    monkeypatch.delenv("ATLASSIAN_AGENT_API_TOKEN")
    for auth in (jf._auth_header, jt._auth_header):
        with pytest.raises(SystemExit) as stopped:
            auth()
        assert stopped.value.code != 0


def me_api(account: str, permitted: object = None) -> Any:
    """Jira's /myself and /mypermissions, faked at the HTTP call."""

    def api(method: str, path: str, body: Any = None) -> dict[str, Any]:
        assert method == "GET", path
        if path == "/myself":
            return {"accountId": account, "displayName": f"Name of {account}"}
        assert path.startswith("/mypermissions?") and "issueKey=CC-9" in path, path
        assert "permissions=EDIT_ISSUES" in path, path
        held = {"EDIT_ISSUES": {"havePermission": permitted}} if permitted is not None else {}
        return {"permissions": held}

    return api


@pytest.mark.parametrize(("account", "code"), [("agent-id", 0), ("owner-id", 1)])
def test_whoami_prints_the_signed_in_name_and_fails_when_it_is_the_owners(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], account: str, code: int
) -> None:
    monkeypatch.setenv("JIRA_OWNER_ACCOUNT_ID", "owner-id")
    monkeypatch.setattr(jf, "_api", me_api(account))
    assert run(monkeypatch, "whoami") == code
    assert capsys.readouterr().out.strip() == f"Name of {account}"


@pytest.mark.parametrize(
    ("permitted", "shown"), [(True, "yes"), (False, "no"), (None, "no"), ("true", "no")]
)
def test_can_edit_prints_whether_the_account_holds_edit_issues(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    permitted: object,
    shown: str,
) -> None:
    monkeypatch.setattr(jf, "_api", me_api("agent-id", permitted))
    assert run(monkeypatch, "can-edit", "cc-9") == 0
    assert capsys.readouterr().out.strip() == shown


def test_env_example_names_the_agent_pair_and_the_owner_id_and_holds_no_value() -> None:
    settings = {}
    for line in (ROOT / ".env.example").read_text("utf-8").splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.partition("=")
            settings[name.strip()] = value.strip()
    for name in ("ATLASSIAN_AGENT_EMAIL", "ATLASSIAN_AGENT_API_TOKEN", "JIRA_OWNER_ACCOUNT_ID"):
        assert name in settings, name
    jira = {k: v for k, v in settings.items() if k.startswith(("ATLASSIAN_", "JIRA_"))}
    assert all(value == "" for value in jira.values()), sorted(jira)


def test_whoami_fails_when_the_owners_account_id_is_not_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("JIRA_OWNER_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(jf, "_api", me_api("owner-id"))  # nothing to compare it with
    assert run(monkeypatch, "whoami") == 1
    assert "JIRA_OWNER_ACCOUNT_ID" in capsys.readouterr().err


@pytest.mark.parametrize(
    "reply",
    [{}, {"displayName": "x"}, {"accountId": None}, []],
    ids=["empty", "name", "null", "list"],
)
def test_a_myself_reply_that_names_no_account_cannot_be_checked(
    monkeypatch: pytest.MonkeyPatch, reply: Any
) -> None:
    monkeypatch.setenv("JIRA_OWNER_ACCOUNT_ID", "owner-id")
    monkeypatch.setattr(jf, "_api", lambda method, path, body=None: reply)
    assert len(jf.signed_in_problems()) == 1  # refused, as an unset owner id is
    assert run(monkeypatch, "whoami") == 1


class Sent:
    """urlopen, faked: every request the transition script sends, with whose pair it was sent."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []

    def urlopen(self, request: Any, timeout: float) -> Any:
        import base64
        import io

        auth = str(request.get_header("Authorization")).removeprefix("Basic ")
        self.requests.append((request.get_method(), base64.b64decode(auth).decode()))
        return io.BytesIO(b"{}")


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    found = Sent()
    monkeypatch.setattr(jt.urllib.request, "urlopen", found.urlopen)
    monkeypatch.setenv("ATLASSIAN_AGENT_EMAIL", "agent@example.com")
    monkeypatch.setenv("ATLASSIAN_AGENT_API_TOKEN", "agent-token")
    monkeypatch.setenv("ATLASSIAN_EMAIL", "owner@example.com")
    monkeypatch.setenv("ATLASSIAN_API_TOKEN", "owner-token")
    monkeypatch.setenv("JIRA_OWNER_ACCOUNT_ID", "owner-id")
    return found


@pytest.mark.parametrize(
    ("signed_in", "owner_id", "refused"),
    [("agent-id", "owner-id", False), ("owner-id", "owner-id", True), ("agent-id", "", True)],
    ids=["the-agent", "the-owners-account", "no-owner-id"],
)
def test_a_write_as_the_agent_is_refused_when_it_would_read_as_the_owners(
    monkeypatch: pytest.MonkeyPatch, sent: Sent, signed_in: str, owner_id: str, refused: bool
) -> None:
    monkeypatch.setenv("JIRA_OWNER_ACCOUNT_ID", owner_id)
    monkeypatch.setattr(jf, "_api", me_api(signed_in))
    if refused:
        with pytest.raises(SystemExit) as stopped:
            jt._add_comment("CC-9", "Approved: as written.")
        assert stopped.value.code == 1 and sent.requests == []
    else:
        jt._add_comment("CC-9", "Blocked: ...")
        assert sent.requests == [("POST", "agent@example.com:agent-token")]
    jt._api("GET", "/issue/CC-9")  # a read is never refused
    assert sent.requests[-1] == ("GET", "agent@example.com:agent-token")


def test_only_the_owner_only_path_signs_in_with_the_owners_pair(
    monkeypatch: pytest.MonkeyPatch, sent: Sent
) -> None:
    monkeypatch.setattr(jf, "_api", me_api("owner-id"))  # what the owner's pair answers
    jt._api("PUT", "/issue/CC-9", {"fields": {}}, owner=True)
    assert sent.requests == [("PUT", "owner@example.com:owner-token")]


def test_missing_credentials_name_the_setting_and_where_to_get_a_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ATLASSIAN_AGENT_API_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        jf._auth_header()
    err = capsys.readouterr().err
    assert "ATLASSIAN_AGENT_API_TOKEN" in err and jf.TOKENS in err
