"""make eval, make demo and make e2e stop before any API call when the index or the metadata cache
is missing, and a worktree is provisioned by copying a built one, never by scoring a stub.

Each test uses a temporary directory as the worktree root, with sockets and child processes
stubbed to record and raise, so a guard that lets a run through shows up as a recorded request.
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import closure  # noqa: E402
import e2e_capture  # noqa: E402
import e2e_setup  # noqa: E402
import metric_compare  # noqa: E402
import run_demo  # noqa: E402
import run_grid  # noqa: E402
from src.retrieval.bm25 import Bm25  # noqa: E402
from src.retrieval.index import index_hash  # noqa: E402
from src.retrieval.text import tokenize  # noqa: E402

INDEX = (
    "index_store/lexical.json.gz",
    "index_store/semantic.npz",
    "index_store/availability.json.gz",
)
CACHE = ("data/raw/acs5/", "data/raw/acs1/", "data/raw/census_ref/counties.zip")
PROVISION = "uv run python scripts/e2e_setup.py provision"


class Blocked(Exception):
    """Raised by every stubbed network or child-process call."""


@pytest.fixture(autouse=True)
def no_index_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app reads $INDEX_STORE when set; each test sets it only when that is what it tests.
    Set first so that teardown also removes a value a test's .env loads."""
    monkeypatch.setenv("INDEX_STORE", "")
    monkeypatch.delenv("INDEX_STORE")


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
    """A non-empty stand-in for each path: a file, or a directory holding one vintage's file."""
    for rel in rels:
        path = root / rel / "2023" / "groups.json.gz" if rel.endswith("/") else root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"fixture {rel}".encode())


def every_file(root: Path) -> dict[str, bytes]:
    """Every file under `root` and its bytes, by relative path: leftovers show up too."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def link(target: Path, at: Path) -> None:
    """A directory link: a symlink, or on Windows without that privilege, a junction."""
    at.parent.mkdir(parents=True, exist_ok=True)
    try:
        at.symlink_to(target, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        import _winapi

        _winapi.CreateJunction(str(target), str(at))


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


def capture(root: Path, monkeypatch: pytest.MonkeyPatch, *extra: str) -> int:
    monkeypatch.setattr(e2e_capture, "ROOT", root)
    argv = ["e2e_capture.py", "--slice", "6", "--ticket", "CC-1", "--phase", "pre", *extra]
    monkeypatch.setattr(sys, "argv", argv)
    return e2e_capture.main()


def built_store(store: Path, *, semantic: bool = True) -> None:
    """A loadable index of two tables; without `semantic`, the BM25-only one a cut copy leaves."""
    store.mkdir(parents=True, exist_ok=True)
    titles = ["Total population", "Median household income"]
    payload = {
        "tables": ["B01003", "B19013"],
        "titles": titles,
        "universes": ["Total population", "Households"],
        "members": [[], []],
        "bm25": Bm25.build([tokenize(t) for t in titles]).to_dict(),
        "meta": {},
    }
    with gzip.open(store / "lexical.json.gz", "wt", encoding="utf-8") as handle:
        json.dump(payload, handle)
    (store / "availability.json.gz").write_bytes(b"fixture availability")
    if semantic:
        np.savez(store / "semantic.npz", vectors=np.zeros((2, 3), dtype=np.float32))


def eval_tree(root: Path) -> Path:
    """eval_retrieval.py and what it imports beside it, under `root`; returns the scoreboard."""
    (root / "scripts").mkdir(parents=True)
    for name in ("eval_retrieval.py", "e2e_setup.py"):
        shutil.copy2(ROOT / "scripts" / name, root / "scripts")
    (root / "evals").mkdir()
    shutil.copy2(ROOT / "evals" / "golden_questions.toml", root / "evals")
    (root / "evidence").mkdir()
    scoreboard = root / "evidence" / "latest.json"
    scoreboard.write_bytes(b'{"retrieval_at_10": 0.95}')
    return scoreboard


def run_eval(root: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY") and k != "INDEX_STORE"}
    env["INDEX_STORE"] = str(root / "index_store")
    return subprocess.run(
        [sys.executable, str(root / "scripts" / "eval_retrieval.py"), *argv],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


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
    assert any(line.startswith("# metadata cache: ") for line in head), head


@pytest.mark.parametrize("store", ["absent", "empty", "bm25-only"])
def test_eval_retrieval_without_the_whole_index_exits_non_zero_and_leaves_the_scoreboard(
    store: str, tmp_path: Path
) -> None:
    scoreboard = eval_tree(tmp_path)
    if store == "empty":
        (tmp_path / "index_store").mkdir()
    if store == "bm25-only":  # scores without keys and exits 0 when nothing refuses it
        built_store(tmp_path / "index_store", semantic=False)
    for argv in (["--verbose"], ["--tier", "long_tail", "--rerank"]):
        done = run_eval(tmp_path, *argv)
        said = (done.stdout + done.stderr).replace(str(tmp_path), "<worktree>")
        assert done.returncode != 0, said
        assert "stub" not in said and "RETRIEVAL" not in said, said
        assert PROVISION in said, said
        assert scoreboard.read_bytes() == b'{"retrieval_at_10": 0.95}'


def test_eval_retrieval_names_a_missing_questions_file_not_a_missing_index(tmp_path: Path) -> None:
    scoreboard = eval_tree(tmp_path)
    built_store(tmp_path / "index_store")
    (tmp_path / "evals" / "golden_questions.toml").unlink()
    done = run_eval(tmp_path, "--verbose")
    said = (done.stdout + done.stderr).replace(str(tmp_path), "<worktree>")
    assert done.returncode != 0, said
    assert "golden_questions.toml" in said and PROVISION not in said, said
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
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: expected)
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    assert e2e_setup.main(["provision", "--from", str(source)]) == 0
    assert capsys.readouterr().out.split() == ["index_hash", expected]
    copied = sorted(p.relative_to(source) for p in source.rglob("*") if p.is_file())
    assert copied == sorted(p.relative_to(worktree) for p in worktree.rglob("*") if p.is_file())
    assert all((worktree / rel).read_bytes() == (source / rel).read_bytes() for rel in copied)


def test_provision_refuses_a_source_missing_part_of_the_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "built"
    fill(source, *INDEX, *CACHE[:2])
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", tmp_path / "fresh")
    assert e2e_setup.main(["provision", "--from", str(source)]) != 0
    assert not (tmp_path / "fresh").exists()
    said = capsys.readouterr().err  # where the bytes come from, not only what is missing
    expected = index_hash(source / "index_store")
    assert CACHE[2] in said and ".e2e-reference/" in said and expected in said


def test_the_setup_check_is_an_e2e_path_so_changing_it_owes_the_e2e() -> None:
    assert "scripts/e2e_setup.py" in closure.E2E_PATHS


def test_the_playbook_e2e_section_names_the_provision_command() -> None:
    text = (ROOT / "docs" / "playbooks" / "run-slice.md").read_text("utf-8")
    section = text.split("## 6.", 1)[1].split("\n## ", 1)[0]
    assert PROVISION in section


def git(cwd: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


@pytest.mark.parametrize("run_from", ["linked-worktree", "main-checkout"])
def test_provision_with_no_source_copies_the_main_checkouts_reference_from_any_worktree(
    run_from: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(name)
    main, linked = tmp_path / "main", tmp_path / "elsewhere" / "e2e-wt"
    main.mkdir()
    git(main, "init", "-q")
    git(
        main,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "c",
    )
    git(main, "worktree", "add", "-q", "--detach", str(linked))
    reference = main / ".e2e-reference"
    fill(reference, *INDEX, *CACHE)
    expected = index_hash(reference / "index_store")
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: expected)
    root = linked if run_from == "linked-worktree" else main
    monkeypatch.setattr(e2e_setup, "ROOT", root)
    assert e2e_setup.main(["provision"]) == 0, capsys.readouterr().err
    assert capsys.readouterr().out.split() == ["index_hash", expected]
    assert e2e_setup.missing(root, "demo") == []
    assert e2e_setup.digests(root) == e2e_setup.digests(reference)


def test_provision_empties_the_destination_first_so_a_stale_vintage_does_not_survive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE)
    stale = worktree / "data" / "raw" / "acs5" / "2031" / "geography.json.gz"
    old_index = worktree / "index_store" / "old.bin"
    for path in (stale, old_index):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"stale")
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    assert e2e_setup.main(["provision", "--from", str(source)]) == 0
    assert not stale.exists() and not old_index.exists()
    assert e2e_setup.digests(worktree) == e2e_setup.digests(source)


def test_provision_fails_when_a_copied_file_differs_from_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE)
    old = tmp_path / "old"
    fill(old, *INDEX, *CACHE[:2])  # the destination before: an older, incomplete copy
    shutil.copytree(old, worktree)
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    copy = shutil.copytree

    def damaging(src: Path, dst: Path, *args: Any, **kwargs: Any) -> Any:
        done = copy(src, dst, *args, **kwargs)  # copytree recurses through this name too
        zipped = Path(dst) / "census_ref" / "counties.zip"
        if zipped.exists():  # a cut copy: the index hash cannot see it
            zipped.write_bytes(zipped.read_bytes()[:-1])
        return done

    monkeypatch.setattr(e2e_setup.shutil, "copytree", damaging)
    assert e2e_setup.main(["provision", "--from", str(source)]) != 0
    assert "data/raw/census_ref/counties.zip" in capsys.readouterr().err
    # The rejected copy is gone and the old destination is as it was, so `check` still stops.
    assert every_file(worktree) == every_file(old)
    assert e2e_setup.check(worktree, "demo") != 0


def test_provision_refuses_an_incomplete_source_before_touching_the_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE[:1], *CACHE[2:])  # no data/raw/acs1/
    fill(worktree, *INDEX, *CACHE)
    before = e2e_setup.digests(worktree)
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    assert e2e_setup.main(["provision", "--from", str(source)]) != 0
    assert e2e_setup.digests(worktree) == before


def test_the_reference_hash_is_the_index_the_anchor_run_l_was_scored_on() -> None:
    """Read from the real evidence/metrics/references.json: L, the anchor every comparison is judged
    against (metric_compare.anchored). No literal hash: a re-anchor must not turn this red."""

    def hashes(node: Any) -> list[str]:
        if isinstance(node, dict):
            own = [node["index_hash"]] if "index_hash" in node else []
            return own + [h for v in node.values() for h in hashes(v)]
        return [h for v in node for h in hashes(v)] if isinstance(node, list) else []

    assert metric_compare.anchored([])[0] == "L"
    anchor = metric_compare.load_refs()["L"]
    runs = [ROOT / item["run"] for item in metric_compare.entry_runs(anchor)]
    found = {h for run in runs for h in hashes(json.loads(run.read_text("utf-8")))}
    assert runs and found == {e2e_setup.reference_hash()}, found


def references(metrics: Path, runs: dict[str, list[str]]) -> None:
    """A references.json under `metrics` naming, per reference, run files carrying these hashes."""
    entries: dict[str, Any] = {}
    for name, carried in runs.items():
        files = []
        for i, carried_hash in enumerate(carried):
            run = metrics / "runs" / f"{name}-{i}.json"
            run.parent.mkdir(parents=True, exist_ok=True)
            demo = {"repeat": 1, "answered_rate": 1.0, "p95_latency_seconds": 1.0, "trials": []}
            run.write_text(json.dumps({"demo": demo | {"index_hash": carried_hash}}), "utf-8")
            files.append({"run": str(run), "run_sha256": ""})
        entries[name] = {"label": name, "runs": files}
    (metrics / "references.json").write_text(json.dumps(entries), "utf-8")


@pytest.mark.parametrize("matches", [True, False], ids=["L-matches", "L-differs"])
def test_provision_requires_the_hash_of_anchor_l_runs_read_from_references_json(
    matches: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, worktree, metrics = tmp_path / "built", tmp_path / "fresh", tmp_path / "metrics"
    fill(source, *INDEX, *CACHE)
    built = index_hash(source / "index_store")
    anchor = built if matches else "0123456789ab"
    references(metrics, {"A": [built], "L": [anchor, anchor]})  # only L decides
    monkeypatch.setattr(metric_compare, "METRICS", metrics)
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    done = e2e_setup.main(["provision", "--from", str(source)])
    said = capsys.readouterr()
    if matches:
        assert done == 0 and said.out.split() == ["index_hash", built], said.err
        assert e2e_setup.digests(worktree) == e2e_setup.digests(source)
    else:
        assert done != 0 and built in said.err and anchor in said.err
        assert not worktree.exists()


@pytest.mark.parametrize(
    "runs",
    [{"L": ["{built}", "0123456789ab"]}, {"A": ["{built}"]}, {"L": [""]}],
    ids=["L-runs-disagree", "no-L", "L-run-without-hash"],
)
def test_provision_refuses_when_anchor_l_does_not_give_one_index_hash(
    runs: dict[str, list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, worktree, metrics = tmp_path / "built", tmp_path / "fresh", tmp_path / "metrics"
    fill(source, *INDEX, *CACHE)
    built = index_hash(source / "index_store")
    references(metrics, {k: [h.format(built=built) for h in v] for k, v in runs.items()})
    monkeypatch.setattr(metric_compare, "METRICS", metrics)
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    assert e2e_setup.main(["provision", "--from", str(source)]) != 0
    assert "no reference index_hash" in capsys.readouterr().err  # refused before any comparison
    assert not worktree.exists()


@pytest.mark.parametrize("script", [run_demo, run_grid], ids=["run_demo", "run_grid"])
def test_run_demo_and_run_grid_stop_before_any_request_when_run_without_make(
    script: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requests: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    fill(tmp_path, *INDEX)  # the index, and no metadata cache: the demo would answer nothing
    for key in ("OPENAI_API_KEY", "CENSUS_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(script, "ROOT", tmp_path)
    if script is run_grid:  # never the real grid log, whatever the guard does
        monkeypatch.setattr(run_grid, "LOG", tmp_path / "grid-trials.jsonl")
        monkeypatch.setattr(run_grid, "OUT", tmp_path / "grid-latest.json")
    argv = ["--repeat", "1"] + (
        ["--grid", str(tmp_path / "absent.toml")] if script is run_grid else []
    )
    monkeypatch.setattr(sys, "argv", [f"{script.__name__}.py", *argv])
    assert script.main() == 1
    said = capsys.readouterr().err
    assert all(rel in said for rel in CACHE) and PROVISION in said, said
    assert requests == []


def test_the_check_reads_the_index_where_the_app_does_when_index_store_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """$INDEX_STORE moves lexical and semantic (index.STORE); availability stays in the
    repository's index_store/ (availability.ARTIFACT), where build_index.py writes it too."""
    elsewhere = tmp_path / "elsewhere"
    fill(tmp_path, *INDEX)
    monkeypatch.setenv("INDEX_STORE", str(elsewhere))
    assert first_step("eval", tmp_path, monkeypatch) != 0  # the app would load an empty store
    said = capsys.readouterr().err
    assert f"{elsewhere.as_posix()}/semantic.npz" in said and "availability" not in said, said

    # What build_index.py leaves: lexical and semantic in $INDEX_STORE, availability in the repo.
    built = tmp_path / "built"
    fill(built, *(Path(rel).name for rel in INDEX[:2]))
    monkeypatch.setenv("INDEX_STORE", str(built))
    assert first_step("eval", tmp_path, monkeypatch) == 0, capsys.readouterr().err

    # A shared store holding all three does not stand in for the repository's availability file.
    shared, root = tmp_path / "shared", tmp_path / "fresh"
    fill(shared, *(Path(rel).name for rel in INDEX))
    fill(root, *CACHE)
    monkeypatch.setenv("INDEX_STORE", str(shared))
    for target in ("eval", "demo"):
        assert first_step(target, root, monkeypatch) != 0
        said = capsys.readouterr().err
        assert "missing or empty: index_store/availability.json.gz" in said, said
        assert "lexical" not in said and "semantic" not in said, said


def test_the_e2e_header_hashes_the_index_store_the_run_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requests: list[Any]
) -> None:
    fill(tmp_path, *INDEX, *CACHE)
    elsewhere = tmp_path / "elsewhere"
    fill(elsewhere, *(Path(rel).name for rel in INDEX))
    (elsewhere / "semantic.npz").write_bytes(b"another index")
    assert index_hash(elsewhere) != index_hash(tmp_path / "index_store")
    monkeypatch.setenv("INDEX_STORE", str(elsewhere))
    monkeypatch.setattr(e2e_capture, "_git", lambda *args: "fixture")
    monkeypatch.setattr(e2e_capture, "_npm", lambda: "npm")
    with pytest.raises(Blocked):
        capture(tmp_path, monkeypatch)
    head = (tmp_path / "evidence" / "slice-6" / "cc-1-e2e-pre.txt").read_text("utf-8")
    line = head.splitlines()[4]
    # Inside the repository the store is named relative to it: no home directory in evidence.
    assert line == f"# index_hash: {index_hash(elsewhere)} (INDEX_STORE=elsewhere)", head


def test_the_e2e_header_records_the_vintages_and_files_the_cache_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requests: list[Any]
) -> None:
    fill(tmp_path, *INDEX, *CACHE)
    for rel in ("data/raw/acs5/2019/groups.json.gz", "data/raw/acs5/2019/geography.json.gz"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"fixture")
    zipped = (tmp_path / CACHE[2]).stat().st_size
    monkeypatch.setattr(e2e_capture, "_git", lambda *args: "fixture")
    monkeypatch.setattr(e2e_capture, "_npm", lambda: "npm")
    with pytest.raises(Blocked):
        capture(tmp_path, monkeypatch)
    head = (tmp_path / "evidence" / "slice-6" / "cc-1-e2e-pre.txt").read_text("utf-8")
    line = next(x for x in head.splitlines()[:12] if x.startswith("# metadata cache: "))
    assert "data/raw/acs5/ vintages 2019,2023 (3 files)" in line, line
    assert "data/raw/acs1/ vintages 2023 (1 files)" in line, line
    assert f"data/raw/census_ref/counties.zip {zipped} bytes" in line, line


def test_a_resumed_capture_records_the_index_the_resumed_steps_run_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requests: list[Any]
) -> None:
    fill(tmp_path, *INDEX, *CACHE)
    monkeypatch.setattr(e2e_capture, "_git", lambda *args: "fixture")
    monkeypatch.setattr(e2e_capture, "_npm", lambda: "npm")
    with pytest.raises(Blocked):
        capture(tmp_path, monkeypatch)
    (tmp_path / INDEX[1]).write_bytes(b"re-provisioned index")
    with pytest.raises(Blocked):
        capture(tmp_path, monkeypatch, "--from", "demo")
    text = (tmp_path / "evidence" / "slice-6" / "cc-1-e2e-pre.txt").read_text("utf-8")
    resumed = text.split("# resumed ", 1)[1]
    assert f"# index_hash: {index_hash(tmp_path / 'index_store')}" in resumed, resumed


def test_a_resumed_capture_records_the_head_and_branch_the_resumed_steps_run_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requests: list[Any]
) -> None:
    fill(tmp_path, *INDEX, *CACHE)
    run = {"n": "first"}
    monkeypatch.setattr(
        e2e_capture, "_git", lambda *a: f"{run['n']}-{'branch' if '--abbrev-ref' in a else 'head'}"
    )
    monkeypatch.setattr(e2e_capture, "_npm", lambda: "npm")
    with pytest.raises(Blocked):
        capture(tmp_path, monkeypatch)
    run["n"] = "second"  # a commit or a checkout between the two runs
    with pytest.raises(Blocked):
        capture(tmp_path, monkeypatch, "--from", "demo")
    text = (tmp_path / "evidence" / "slice-6" / "cc-1-e2e-pre.txt").read_text("utf-8")
    first, resumed = text.split("# resumed ", 1)
    assert "# HEAD: first-head" in first and "# branch: first-branch" in first, first
    assert "# HEAD: second-head" in resumed and "# branch: second-branch" in resumed, resumed


def test_the_cache_line_tells_apart_two_caches_that_differ_only_in_their_bytes(
    tmp_path: Path,
) -> None:
    same, other = tmp_path / "same", tmp_path / "other"
    fill(same, *CACHE)
    fill(other, *CACHE)
    changed = other / CACHE[0] / "2023" / "groups.json.gz"
    changed.write_bytes(changed.read_bytes()[:-1] + b"|")  # same name, size and vintages
    assert e2e_capture._cache(same) != e2e_capture._cache(other)
    assert e2e_capture._cache(same) == e2e_capture._cache(same)


def test_the_check_reads_index_store_from_dotenv_as_the_scripts_it_guards_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    fill(tmp_path, *INDEX)  # the repository's own store is full; the run reads `elsewhere`
    (tmp_path / ".env").write_text(f"INDEX_STORE={elsewhere.as_posix()}\n", "utf-8")
    assert first_step("eval", tmp_path, monkeypatch) != 0
    assert f"{elsewhere.as_posix()}/lexical.json.gz" in capsys.readouterr().err


def test_provision_refuses_while_index_store_is_set_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE)
    fill(worktree, *INDEX[:1])
    before = every_file(worktree)
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    monkeypatch.setenv("INDEX_STORE", str(tmp_path / "elsewhere"))
    assert e2e_setup.main(["provision", "--from", str(source)]) != 0
    assert "INDEX_STORE" in capsys.readouterr().err
    assert every_file(worktree) == before


@pytest.mark.parametrize("linked", ["index_store", "data/raw"])
def test_provision_refuses_a_source_linked_to_the_destination_and_deletes_nothing(
    linked: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    main = tmp_path / "main"
    fill(main, *INDEX, *CACHE)
    before = every_file(main)
    reference = main / ".e2e-reference"
    for rel in e2e_setup.COPIED:  # one of the two linked to save a second copy, the other copied
        if rel == linked:
            link(main / rel, reference / rel)
        else:
            shutil.copytree(main / rel, reference / rel)
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(main / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", main)
    assert e2e_setup.main(["provision", "--from", str(reference)]) != 0
    assert "overlaps" in capsys.readouterr().err
    after = {k: v for k, v in every_file(main).items() if not k.startswith(".e2e-reference/")}
    assert after == before


def test_provision_refuses_a_destination_that_is_a_link_and_leaves_its_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, worktree, target = tmp_path / "built", tmp_path / "fresh", tmp_path / "shared"
    fill(source, *INDEX, *CACHE)
    fill(target, "old.bin")
    link(target, worktree / "index_store")
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    assert e2e_setup.main(["provision", "--from", str(source)]) != 0
    assert "link" in capsys.readouterr().err
    assert every_file(target) == {"old.bin": b"fixture old.bin"}
    assert sorted(p.name for p in worktree.iterdir()) == ["index_store"]


def old_worktree(root: Path) -> dict[str, bytes]:
    """A provisioned destination whose every file differs from what `fill` writes."""
    fill(root, *INDEX, *CACHE)
    for path in root.rglob("*"):
        if path.is_file():
            path.write_bytes(b"old " + path.read_bytes())
    return every_file(root)


def test_a_copy_that_fails_part_way_leaves_the_old_destination_and_no_partial_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE)
    before = old_worktree(worktree)
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    copy = shutil.copytree

    def locked(src: Path, dst: Path, *args: Any, **kwargs: Any) -> Any:
        if Path(src) == source / "data" / "raw":  # the second of the two copies
            raise PermissionError("[WinError 32] the file is in use")
        return copy(src, dst, *args, **kwargs)

    monkeypatch.setattr(e2e_setup.shutil, "copytree", locked)
    assert e2e_setup.main(["provision", "--from", str(source)]) != 0  # a message, no traceback
    assert "in use" in capsys.readouterr().err
    assert every_file(worktree) == before


def test_a_swap_that_fails_part_way_puts_the_old_destination_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE)
    before = old_worktree(worktree)
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    rename = Path.rename

    def locked(self: Path, target: Any) -> Any:
        if self == worktree / "data" / "raw":  # moved aside after index_store already was
            raise PermissionError("[WinError 32] the file is in use")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", locked)
    monkeypatch.setattr(e2e_setup, "sleep", lambda seconds: None)
    assert e2e_setup.main(["provision", "--from", str(source)]) != 0
    assert "in use" in capsys.readouterr().err
    assert every_file(worktree) == before


def locked_swap(
    worktree: Path, monkeypatch: pytest.MonkeyPatch, error: OSError, times: int
) -> tuple[list[Path], list[float]]:
    """The staged data/raw cannot be renamed into place `times` times, as Dropbox holds it."""
    calls: list[Path] = []
    waits: list[float] = []
    rename = Path.rename

    def locked(self: Path, target: Any) -> Any:
        if Path(target) == worktree / "data" / "raw" and self.name == ".raw.provisioning":
            calls.append(self)
            if len(calls) <= times:
                raise error
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", locked)
    monkeypatch.setattr(e2e_setup, "sleep", waits.append)
    return calls, waits


def test_a_swap_rename_locked_twice_is_retried_and_the_provision_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE)
    old_worktree(worktree)
    expected = index_hash(source / "index_store")
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: expected)
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    denied = PermissionError(13, "[WinError 5] Access is denied")
    calls, waits = locked_swap(worktree, monkeypatch, denied, 2)
    assert e2e_setup.main(["provision", "--from", str(source)]) == 0
    assert capsys.readouterr().out.split() == ["index_hash", expected]
    assert len(calls) == 3 and len(waits) == 2
    assert every_file(worktree) == every_file(source)


def test_a_swap_rename_locked_on_every_attempt_fails_closed_after_a_bounded_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE)
    before = old_worktree(worktree)
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    denied = PermissionError(13, "[WinError 5] Access is denied")
    calls, waits = locked_swap(worktree, monkeypatch, denied, 10**6)
    assert e2e_setup.main(["provision", "--from", str(source)]) == 1
    assert "Access is denied" in capsys.readouterr().err
    assert 1 < len(calls) <= 20 and sum(waits) <= 20
    assert every_file(worktree) == before  # no staged or set-aside copy is left either


def test_a_swap_rename_failing_for_another_reason_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, worktree = tmp_path / "built", tmp_path / "fresh"
    fill(source, *INDEX, *CACHE)
    before = old_worktree(worktree)
    monkeypatch.setattr(e2e_setup, "reference_hash", lambda: index_hash(source / "index_store"))
    monkeypatch.setattr(e2e_setup, "ROOT", worktree)
    calls, waits = locked_swap(worktree, monkeypatch, OSError(18, "cross-device link"), 10**6)
    assert e2e_setup.main(["provision", "--from", str(source)]) == 1
    assert "cross-device" in capsys.readouterr().err
    assert len(calls) == 1 and waits == []
    assert every_file(worktree) == before


def test_main_checkout_reads_a_non_ascii_repository_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(name)
    repo = tmp_path / "répo-ñandú"
    repo.mkdir()
    git(repo, "init", "-q")
    found = e2e_setup.main_checkout(repo)
    assert found is not None and found.resolve() == repo.resolve(), found


def test_provision_outside_a_repository_says_to_pass_from_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "plain"
    root.mkdir()
    monkeypatch.setattr(e2e_setup, "ROOT", root)
    assert e2e_setup.main(["provision"]) == 1
    assert "--from PATH" in capsys.readouterr().err
    assert list(root.iterdir()) == []
