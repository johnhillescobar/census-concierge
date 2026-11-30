"""make eval, make demo and make e2e stop before any API call when the index or the metadata cache
is missing, and a worktree is provisioned by copying a built one, never by scoring a stub.

Each test uses a temporary directory as the worktree root, with sockets and child processes
stubbed to record and raise, so a guard that lets a run through shows up as a recorded request.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import closure  # noqa: E402
import e2e_capture  # noqa: E402
import e2e_setup  # noqa: E402
from src.retrieval.index import index_hash  # noqa: E402

INDEX = (
    "index_store/lexical.json.gz",
    "index_store/semantic.npz",
    "index_store/availability.json.gz",
)
CACHE = ("data/raw/acs5/", "data/raw/acs1/", "data/raw/census_ref/counties.zip")
PROVISION = "uv run python scripts/e2e_setup.py provision"


class Blocked(Exception):
    """Raised by every stubbed network or child-process call."""


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    made: list[Any] = []

    def block(kind: str):
        def call(*args: Any, **kwargs: Any) -> Any:
            made.append((kind, args[0] if args else kwargs))
            raise Blocked(kind)

        return call

    monkeypatch.setattr(socket.socket, "connect", block("connect"))
    monkeypatch.setattr(socket, "create_connection", block("create_connection"))
    monkeypatch.setattr(socket, "getaddrinfo", block("getaddrinfo"))
    monkeypatch.setattr(subprocess, "Popen", block("Popen"))
    monkeypatch.setattr(subprocess, "run", block("run"))
    return made


def fill(root: Path, *rels: str) -> None:
    """A non-empty stand-in for each path: a file, or a directory holding one file."""
    for rel in rels:
        path = root / rel / "2023.json" if rel.endswith("/") else root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"fixture {rel}".encode())


def recipe(target: str) -> list[str]:
    lines = (ROOT / "Makefile").read_text("utf-8").splitlines()
    body = lines[lines.index(f"{target}:") + 1 :]
    return [line.strip() for line in body[: next(i for i, s in enumerate(body) if not s)]]


def first_step(target: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """Run the recipe's first line in-process against `root` as the worktree."""
    words = recipe(target)[0].split()
    assert words[:4] == ["uv", "run", "python", "scripts/e2e_setup.py"], words
    monkeypatch.setattr(e2e_setup, "ROOT", root)
    return e2e_setup.main(words[4:])


def capture(root: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(e2e_capture, "ROOT", root)
    monkeypatch.setattr(
        sys, "argv", ["e2e_capture.py", "--slice", "6", "--ticket", "CC-1", "--phase", "pre"]
    )
    return e2e_capture.main()


def test_the_setup_check_is_the_first_line_of_make_eval_and_make_demo() -> None:
    assert recipe("eval")[0] == "uv run python scripts/e2e_setup.py check --for eval"
    assert recipe("demo")[0] == "uv run python scripts/e2e_setup.py check --for demo"
    # What follows it is the run as it was: the check adds a step, it changes none.
    assert recipe("eval")[1:] == [
        "uv run python scripts/eval_retrieval.py --verbose",
        "uv run python scripts/eval_retrieval.py --tier long_tail --rerank",
        "uv run python scripts/score_synthetic.py",
    ]
    assert recipe("demo")[1] == "uv run python scripts/verify_golden_places.py"
    assert recipe("demo")[2] == "npm --prefix web ci"


@pytest.mark.parametrize(("target", "needed"), [("eval", INDEX), ("demo", INDEX + CACHE)])
def test_an_empty_worktree_stops_each_recipe_at_its_first_step_with_no_request(
    target: str,
    needed: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requests: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "index_store").mkdir()  # present but empty, as in the main checkout
    assert first_step(target, tmp_path, monkeypatch) != 0
    said = capsys.readouterr().err
    assert all(rel in said for rel in needed), said
    assert PROVISION in said, said
    assert requests == []


def test_zero_byte_files_and_empty_directories_count_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for rel in INDEX + CACHE:
        if rel.endswith("/"):
            (tmp_path / rel).mkdir(parents=True)
        else:
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / rel).write_bytes(b"")
    assert first_step("demo", tmp_path, monkeypatch) != 0
    said = capsys.readouterr().err
    assert all(rel in said for rel in INDEX + CACHE), said


def test_an_empty_worktree_stops_make_e2e_before_its_first_step(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requests: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "index_store").mkdir()
    assert capture(tmp_path, monkeypatch) != 0
    said = capsys.readouterr().err
    assert all(rel in said for rel in INDEX + CACHE) and PROVISION in said, said
    assert requests == []
    assert not (tmp_path / "evidence").exists()


@pytest.mark.parametrize(
    ("present", "gone"),
    [(INDEX, CACHE), (INDEX + CACHE[:2], CACHE[2:])],
    ids=["no-data-raw", "no-counties-zip"],
)
def test_an_index_without_the_metadata_cache_stops_demo_and_e2e_but_not_eval(
    present: tuple[str, ...],
    gone: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requests: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    fill(tmp_path, *present)
    assert first_step("eval", tmp_path, monkeypatch) == 0
    assert first_step("demo", tmp_path, monkeypatch) != 0
    said = capsys.readouterr().err
    assert all(rel in said for rel in gone) and not any(rel in said for rel in present), said
    assert capture(tmp_path, monkeypatch) != 0
    assert requests == []


def test_a_provisioned_worktree_passes_silently_and_make_e2e_runs_its_steps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requests: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    fill(tmp_path, *INDEX, *CACHE)
    for target in ("eval", "demo"):
        assert first_step(target, tmp_path, monkeypatch) == 0
        assert capsys.readouterr() == ("", "")
    assert requests == []

    monkeypatch.setattr(e2e_capture, "_git", lambda *args: "fixture")
    monkeypatch.setattr(e2e_capture, "_npm", lambda: "npm")
    with pytest.raises(Blocked):
        capture(tmp_path, monkeypatch)
    # The first request is the first step's, unchanged: the plain eval.
    kind, argv = requests[0]
    assert kind == "Popen" and [Path(argv[-2]).name, argv[-1]] == ["eval_retrieval.py", "--verbose"]
    header = (tmp_path / "evidence" / "slice-6" / "cc-1-e2e-pre.txt").read_text("utf-8")
    head = header.splitlines()[:12]
    assert f"# index_hash: {index_hash(tmp_path / 'index_store')}" in head, head
    assert any(all(f"{rel} present" in line for rel in CACHE) for line in head), head


@pytest.mark.parametrize("store", ["absent", "empty"])
def test_eval_retrieval_without_an_index_exits_non_zero_and_leaves_the_scoreboard(
    store: str, tmp_path: Path
) -> None:
    (tmp_path / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts" / "eval_retrieval.py", tmp_path / "scripts")
    (tmp_path / "evals").mkdir()
    shutil.copy2(ROOT / "evals" / "golden_questions.toml", tmp_path / "evals")
    (tmp_path / "evidence").mkdir()
    scoreboard = tmp_path / "evidence" / "latest.json"
    scoreboard.write_bytes(b'{"retrieval_at_10": 0.95}')
    if store == "empty":
        (tmp_path / "index_store").mkdir()
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY") and k != "INDEX_STORE"}
    env["INDEX_STORE"] = str(tmp_path / "index_store")
    for argv in (["--verbose"], ["--tier", "long_tail", "--rerank"]):
        done = subprocess.run(
            [sys.executable, str(tmp_path / "scripts" / "eval_retrieval.py"), *argv],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert done.returncode != 0, done.stdout
        assert "stub" not in done.stdout + done.stderr
        assert PROVISION in done.stdout, done.stdout
        assert scoreboard.read_bytes() == b'{"retrieval_at_10": 0.95}'


def test_provision_refuses_a_source_whose_index_is_not_the_reference_and_copies_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE)
    worktree.mkdir()
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    assert e2e_setup.main(["provision", "--from", str(source)]) != 0
    assert index_hash(source / "index_store") in capsys.readouterr().err
    assert not (worktree / "index_store").exists() and not (worktree / "data").exists()


def test_provision_copies_the_index_and_cache_byte_for_byte_and_prints_the_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE)
    (worktree / "index_store").mkdir(parents=True)
    expected = index_hash(source / "index_store")
    monkeypatch.setattr(e2e_setup, "REFERENCE_HASH", expected)
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    assert e2e_setup.main(["provision", "--from", str(source)]) == 0
    assert capsys.readouterr().out.split() == ["index_hash", expected]
    copied = sorted(p.relative_to(source) for p in source.rglob("*") if p.is_file())
    assert copied == sorted(p.relative_to(worktree) for p in worktree.rglob("*") if p.is_file())
    assert all((worktree / rel).read_bytes() == (source / rel).read_bytes() for rel in copied)


def test_provision_refuses_a_source_missing_part_of_the_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "built"
    fill(source, *INDEX, *CACHE[:2])
    monkeypatch.setattr(e2e_setup, "REFERENCE_HASH", index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", tmp_path / "fresh")
    assert e2e_setup.main(["provision", "--from", str(source)]) != 0
    assert not (tmp_path / "fresh").exists()


def test_provision_with_no_source_copies_from_the_cc_104_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / ".worktrees" / "cc-104"
    fill(source, *INDEX, *CACHE)
    expected = index_hash(source / "index_store")
    monkeypatch.setattr(e2e_setup, "REFERENCE_HASH", expected)
    monkeypatch.setattr(e2e_setup, "ROOT", tmp_path)
    assert e2e_setup.main(["provision"]) == 0
    assert capsys.readouterr().out.split() == ["index_hash", expected]
    assert e2e_setup.missing(tmp_path, "demo") == []


def test_the_setup_check_is_an_e2e_path_so_changing_it_owes_the_e2e() -> None:
    assert "scripts/e2e_setup.py" in closure.E2E_PATHS


def test_the_playbook_e2e_section_names_the_provision_command() -> None:
    text = (ROOT / "docs" / "playbooks" / "run-slice.md").read_text("utf-8")
    section = text.split("## 6.", 1)[1].split("\n## ", 1)[0]
    assert PROVISION in section
