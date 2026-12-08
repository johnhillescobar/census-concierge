#!/usr/bin/env python3
"""Print the brief for one phase of a ticket. See docs/playbooks/run-slice.md.

    uv run python scripts/brief.py <phase> CC-N [--base origin/main] [--after-merge]

    phase   preflight | implement | gate1 | gate2 | final

Every brief opens with the two status commands. No brief starts, or writes to Jira, when the
account the scripts sign in as is JIRA_OWNER_ACCOUNT_ID or that id is unset (jira_fetch
.signed_in_problems). Before it prints, the live Jira criteria are
compared with the ones approved at pre-flight (`approved_ids` and `approved_sha256` in
evidence/closure/CC-N.toml). A difference stops the phase unless an [[amendment]] row names the
new fingerprint as `criteria_sha256`. Every phase also stops when the description was last edited
(Jira's changelog, else the issue's creator) by any account but JIRA_OWNER_ACCOUNT_ID. The
implement brief also needs the owner's approval: an [[approval]] row (date, owner,
criteria_sha256) and a comment beginning "Approved:" by the owner's account, written after the
last description edit and edited by nobody else. When it may not start it posts one Blocked
comment on the ticket per criteria text and reason, so a different block posts its own. A record
key of the wrong type stops the phase with a reason. The final brief prescribes make eval and make
demo only for a change touching closure.E2E_PATHS, or one git cannot list; after the merge that
run is the fallback should git fetch not help (CLAUDE.md, Definition of done). An empty branch
diff before the merge, and a base or checkout that cannot yet show the merge after it, prescribe a
fix and no run. It prints a prompt; it launches nothing.
The gate2 brief reads a round's reviewed head from its bug-pass file's first line only:
"Reviewed-head: " then a full sha in base..HEAD; asking for a bug pass, it prints that line with
HEAD's sha for the caller to hand on. It never names an existing file as an output: a bug-pass
file that is not UTF-8, empty, a directory or without that line stops it, and the owner decides:
rename it to an unused <name>.orig (not counted) and print it again. A name right but for letter
case stops it until renamed, or set aside when the right name is there too; a file that cannot be
read (held open) stops it until closed; a base git cannot list stops it until fetched.
The phase's evidence is written by the agent that runs it, never by the caller.
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import textwrap
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

import check_budgets
import closure
import jira_fetch
import jira_transition

ROOT = Path(__file__).resolve().parent.parent
PHASES = ("preflight", "implement", "gate1", "gate2", "final")
COLD = "gate2-cold"  # .claude/agents/gate2-cold.md; .claude/hooks/gate2.py holds the name too


def status_commands(key: str, *, closed: bool = False) -> list[str]:
    """The ticket, then its closure record. An open ticket's record is judged on this checkout,
    before the merge. A closed ticket stays closed: its record is read as it closed (whole, PASS,
    evidence intact), never as stale against work that came after it."""
    check = f"uv run python scripts/closure.py check evidence/closure/{key}.toml"
    return [
        f"uv run python scripts/jira_fetch.py issue {key} --md",
        f"{check} --closed" if closed else f"{check} --pre-merge",
    ]


def is_closed(fields: dict[str, Any]) -> bool:
    """Jira files the status under Done (Done, Won't Do, ...): no phase starts on it."""
    category = ((fields.get("status") or {}).get("statusCategory") or {}).get("key")
    return category == "done"


def record_on(key: str, base: str) -> bool | None:
    """Whether `base` holds the ticket's closure file; None when git cannot read `base`."""
    known = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if known.returncode:
        return None
    found = subprocess.run(
        ["git", "cat-file", "-e", f"{base}:evidence/closure/{key}.toml"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    return found.returncode == 0


def closed_status(key: str, status: str, base: str, on_main: bool | None) -> str:
    first, second = status_commands(key, closed=True)
    record = {
        True: f"  {second}",
        False: f"  (no closure file on {base}: Jira's close comment is the record)",
        None: f"  (git cannot read {base}; fetch it, then run: {second})",
    }[on_main]
    lines = [
        f"{key} is {status} in Jira and stays closed: no phase may start on it. Its status comes",
        "from these two commands, never from chat or memory. Run the second from a checkout of",
        f"{base} (`git worktree add --detach <dir> {base}`):",
        f"  {first}",
        record,
        "From them state: the approved criteria and decisions, the commit tested, and what, if",
        "anything, is left for the owner. A regression in what it shipped is caught by its tests",
        "in `make check`; the change that caused it fixes it.",
    ]
    return "\n".join(lines) + "\n"


def compare(manifest: dict[str, Any] | None, description: object, phase: str) -> list[str]:
    """Why the live criteria may not be worked on: they differ from the approved ones with no
    owner amendment for the new text, or (after pre-flight) nothing was approved. `description`
    is the Jira document (or plain text, line by line)."""
    ids = closure.required_ids(closure.adf_text(description))
    sha = closure.criteria_fingerprint(description)
    approved = (manifest or {}).get("approved_ids")
    approved_sha = (manifest or {}).get("approved_sha256")
    if not isinstance(approved, list) or not approved_sha:
        if phase == "preflight":
            return []
        return ["no criteria were approved at pre-flight: run the preflight brief first"]
    if ids == approved and sha == approved_sha:
        return []
    amendments = [a for a in (manifest or {}).get("amendment") or [] if isinstance(a, dict)]
    whole = [a for a in amendments if not closure.amendment_problems(a)]  # dated, owned, reasoned
    if any(a.get("criteria_sha256") == sha and a.get("approved_ids") == ids for a in whole):
        return []  # the owner re-approved exactly these criteria, and closure requires their rows
    out = [f"criterion {i} is in Jira but was not approved" for i in ids if i not in approved]
    out += [f"criterion {i} was approved but is gone from Jira" for i in approved if i not in ids]
    if not out and ids != approved:
        out.append(f"the criteria are in a different order: {ids} (approved {approved})")
    if not out:
        was = str(approved_sha)[:12]
        out.append(f"the criteria text changed with the same ids ({sha[:12]}, approved {was})")
    listed = ", ".join(f'"{i}"' for i in ids)
    out.append(
        f'no [[amendment]] row has criteria_sha256 = "{sha}" and approved_ids = [{listed}]; '
        "only the owner amends a ticket"
    )
    return out


SHAPES = {
    "approved_ids": list,
    "approved_sha256": str,
    "approval": list,
    "amendment": list,
    "row": list,
}


def wrong_shapes(manifest: dict[str, Any] | None) -> list[str]:
    """The record keys read here that hold the wrong type, one reason each, so a slip in the TOML
    stops the phase with a reason instead of a traceback. An absent key is not wrong here."""
    out = []
    for key, kind in SHAPES.items():
        value = (manifest or {}).get(key)
        if value is None:
            continue
        if not isinstance(value, kind):
            wanted = "a list" if kind is list else "a string"
            out.append(f"{key} in the closure record must be {wanted}, not {type(value).__name__}")
        elif kind is list and key != "approved_ids" and not all(isinstance(r, dict) for r in value):
            out.append(f"every {key} entry in the closure record must be a [[{key}]] table")
    rows = (manifest or {}).get("row")
    ids = [r.get("id") for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    out += [
        f"every row id in the closure record must be a string, not {type(i).__name__}"
        for i in ids
        if i is not None and not isinstance(i, str)
    ][:1]
    return out


def all_comments(key: str) -> list[dict[str, Any]]:
    """Every comment on the ticket, oldest first. Jira returns one page per call, so this reads
    page after page until it has `total` or a page comes back empty."""
    out: list[dict[str, Any]] = []
    start = 0
    while True:
        page = jira_fetch._api("GET", f"/issue/{key}/comment?startAt={start}&maxResults=100")
        rows = page.get("comments")
        if not isinstance(rows, list) or not rows:
            return out
        out += [c for c in rows if isinstance(c, dict)]
        start += len(rows)
        total = page.get("total")
        if not isinstance(total, int) or start >= total:
            return out


def approved_by_owner(manifest: dict[str, Any] | None, sha: str) -> bool:
    """A whole [[approval]] row names the criteria approved at pre-flight, or the live ones. The
    pre-flight agent writes `approved_sha256` itself, so that alone approves nothing. A change
    after the approval is `compare`'s business: it needs the owner's amendment."""
    covered = {sha, (manifest or {}).get("approved_sha256")}
    rows = (manifest or {}).get("approval") or []
    return isinstance(rows, list) and any(
        isinstance(a, dict)
        and not closure.approval_problems(a)
        and isinstance(a.get("criteria_sha256"), str)  # a list would not even hash
        and a.get("criteria_sha256") in covered
        for a in rows
    )


APPROVED = "Approved:"  # how the owner's approval comment on the ticket begins


def jira_time(value: object) -> datetime | None:
    """A Jira timestamp (2026-11-29T13:54:50.352-0600) as an aware datetime, else None."""
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return when if when.tzinfo else None


def description_editor(key: str, fields: dict[str, Any]) -> tuple[str, str, datetime | None]:
    """(account id, display name, time) of the description's last edit: the newest changelog entry
    that changes the description, read page by page, else the issue's creator at its creation,
    since a description never edited has no entry. The time is None when any such edit has no
    readable time: which edit is the last cannot then be told."""
    newest: tuple[datetime, dict[str, Any]] | None = None
    untimed = False
    start = 0
    while True:
        page = jira_fetch._api("GET", f"/issue/{key}/changelog?startAt={start}&maxResults=100")
        rows = page.get("values")
        if not isinstance(rows, list) or not rows:
            break
        for entry in (r for r in rows if isinstance(r, dict)):
            items = entry.get("items") if isinstance(entry.get("items"), list) else []
            if any(jira_fetch.is_description(i) for i in items):
                when = jira_time(entry.get("created"))
                untimed = untimed or when is None
                if when and (newest is None or when >= newest[0]):
                    newest = (when, entry.get("author") or {})
        start += len(rows)
        total = page.get("total")
        if page.get("isLast") is True or (isinstance(total, int) and start >= total):
            break
    when, who = newest or (jira_time(fields.get("created")), fields.get("creator") or {})
    who = who if isinstance(who, dict) else {}
    return (
        str(who.get("accountId") or ""),
        str(who.get("displayName") or "?"),
        (None if untimed else when),
    )


TEXT_BLOCKS = {"paragraph", "heading"}  # a block whose own text can open a comment
LISTS = {"bulletList", "orderedList", "listItem"}  # read through to their first text block


def _blank(block: dict[str, Any]) -> bool:
    """A text block holding nothing but spaces and line breaks."""
    nodes = block.get("content") if isinstance(block.get("content"), list) else []
    return all(
        isinstance(n, dict)
        and n.get("type") in ("text", "hardBreak")
        and not str(n.get("text") or "").strip()
        for n in nodes
    )


def _first_text(blocks: object) -> str | None:
    """The text of the first non-blank block: a paragraph or heading, or the first one inside a
    list, struck-through text left out; "" when another block with text (a quote, a panel)
    comes first; None when there is no such block."""
    for block in blocks if isinstance(blocks, list) else []:
        kind = block.get("type") if isinstance(block, dict) else None
        if kind in LISTS:
            found = _first_text(block.get("content"))
        elif kind in TEXT_BLOCKS:
            found = None if _blank(block) else _inline(block)
        else:
            found = "" if closure.adf_text(block).strip() else None
        if found is not None:
            return found
    return None


def _inline(block: dict[str, Any]) -> str:
    nodes = block.get("content") if isinstance(block.get("content"), list) else []
    return "".join(
        str(n.get("text") or "")
        for n in nodes
        if isinstance(n, dict)
        and n.get("type") == "text"
        and not any(isinstance(m, dict) and m.get("type") == "strike" for m in n.get("marks") or [])
    )


def opening(body: object) -> str:
    """The text a comment opens with: its first non-blank paragraph, heading or list item,
    struck-through text left out, so a quote of another comment or a retracted line approves
    nothing."""
    if not isinstance(body, dict):
        return closure.adf_text(body)
    return _first_text(body.get("content")) or ""


def misplaced_approval(comments: list[dict[str, Any]], owner: str) -> bool:
    """An owner's comment that holds "Approved:" but does not open with it."""
    return any(
        account(c.get("author")) == owner
        and APPROVED in closure.adf_text(c.get("body"))
        and not opening(c.get("body")).lstrip().startswith(APPROVED)
        for c in comments
    )


def account(person: object) -> object:
    """The account id of a Jira user object, else None."""
    return person.get("accountId") if isinstance(person, dict) else None


def owner_approved(comments: list[dict[str, Any]], owner: str, since: datetime) -> bool:
    """A comment beginning "Approved:", written by the owner's account after `since` (the last
    description edit) and edited by nobody else since."""
    for comment in comments:
        author = account(comment.get("author"))
        edited = comment.get("updateAuthor")
        editor = author if edited is None else account(edited)  # one with no id is nobody's
        created = jira_time(comment.get("created"))
        if (
            opening(comment.get("body")).lstrip().startswith(APPROVED)
            and author == owner
            and editor == owner
            and created is not None
            and created > since
        ):
            return True
    return False


def who_edited(key: str, fields: dict[str, Any], owner: str) -> tuple[list[str], datetime | None]:
    """Why the description's last editor stops the phase (none when it is the owner's account),
    and the time of that edit when it was the owner's. `owner` is set: main checks it first."""
    editor, name, when = description_editor(key, fields)
    if when is None:
        return [
            "a description edit in Jira's history has no readable time: its last editor "
            "cannot be told"
        ], None
    if editor != owner:
        return [f"the description was last edited by {name}, not the owner's account"], None
    return [], when


def report_blocked(key: str, sha: str, why: list[str]) -> None:
    """One Blocked comment per ticket, criteria text and reason: every comment is read first, so
    a second run of the same block posts nothing, and a different block posts its own. An
    unreachable Jira exits non-zero, as every Jira call here does."""
    reason = hashlib.sha256("; ".join(why).encode()).hexdigest()[:12]
    marker = f"Blocked: {key} implement brief, criteria {sha[:12]}, reason {reason}."
    if any(marker in closure.adf_text(c.get("body")) for c in all_comments(key)):
        print(f"  {key} already carries this Blocked comment; none posted", file=sys.stderr)
        return
    jira_transition._add_comment(key, f"{marker} {'; '.join(why)}. Posted by scripts/brief.py.")
    print(f"  Blocked comment posted on {key}", file=sys.stderr)


def changed_files(base: str) -> list[str] | None:
    """The paths this branch changes against `base`, or None when git cannot say. Renames are
    split into a deletion and an addition, so a rule file moved out of the rule set is seen."""
    done = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", f"{base}...HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",  # git writes paths as UTF-8 under -z; Windows would read cp1252
        errors="replace",
        check=False,
    )
    return [p for p in done.stdout.split("\0") if p] if done.returncode == 0 else None


def passed_heads(manifest: dict[str, Any] | None) -> list[str]:
    """The tested heads of the record's PASS rows: the work its merges carried."""
    rows = [r for r in (manifest or {}).get("row") or [] if isinstance(r, dict)]
    return sorted({str(r.get("tested_head")) for r in rows if r.get("status") == "PASS"})


def not_landed(key: str, manifest: dict[str, Any] | None, base: str) -> tuple[str, bool]:
    """Why `base` cannot yet show what the ticket merged ("" when it can), and whether that is a
    fix the reader makes first (True) rather than git failing, which leaves the run owed."""
    if (on_base := record_on(key, base)) is None:
        return f"git cannot read {base}", False  # brief() says to fetch, the run the fallback
    again = f"if its PR merged, bring {base} up to date (git fetch)"
    record = f"evidence/closure/{key}.toml"
    if not on_base:
        return f"{base} does not hold {record}; {again}", True
    # the rows are read from this checkout, the history from base: a checkout lacking a row or PASS
    # head base's record holds would judge less than merged; one that only adds to it is judged
    shown = closure._git(ROOT, "show", f"{base}:{record}")
    try:
        theirs = None if shown.returncode else tomllib.loads(shown.stdout)
    except ValueError:  # tomllib.TOMLDecodeError
        theirs = None
    if theirs is None or wrong_shapes(theirs):
        return f"{record} on {base} cannot be read as a closure record; fix it on {base}", True
    rows = [r for r in (manifest or {}).get("row") or [] if isinstance(r, dict)]
    ids = {str(r.get("id")) for r in rows}
    lacks = [f"row {i}" for i in sorted({str(r.get("id")) for r in theirs.get("row") or []} - ids)]
    heads = sorted(set(passed_heads(theirs)) - set(passed_heads(manifest)))
    lacks += [f"PASS tested head {h[:7]}" for h in heads]
    if lacks:
        return (
            f"this checkout's {record} lacks {', '.join(lacks)}, which the one on {base} holds; "
            f"reconcile it with {base}'s, keeping this checkout's additions",
            True,
        )
    for row in (r for r in rows if r.get("status") == "PASS"):
        tested = row.get("tested_head")
        if not closure._is_commit_hash(tested):
            return (
                f"PASS row {row.get('id')} has no commit hash as its tested_head ({tested!r}); "
                "fix the record, the closure check above names the row",
                True,
            )
        tested = str(tested)
        code = closure._git(ROOT, "merge-base", "--is-ancestor", tested, base).returncode
        if code == 1:
            return f"{base} does not hold {tested[:7]}, a PASS row's tested head; {again}", True
        if code:  # 128: git knows no such commit, a mistyped hash or one this clone never saw
            return (
                f"git knows no commit {tested[:7]}, a PASS row's tested head; correct the row "
                "(the closure check above names it) or git fetch",
                True,
            )
    return "", False


def merged_files(
    key: str, manifest: dict[str, Any] | None, base: str
) -> tuple[list[str] | None, str, bool]:
    """The paths under closure.E2E_PATHS that the ticket's merges changed on `base`, read as the
    closure check reads them, or None when they cannot be read; then not_landed's reason and
    whether it is a fix to make first. Once merged, the branch's diff against `base` is empty,
    so it cannot answer."""
    why, fix = not_landed(key, manifest, base)
    if why:
        return None, why, fix
    record = f"evidence/closure/{key}.toml"
    heads = passed_heads(manifest)
    return closure.merged_e2e_paths(ROOT, record, heads, base, closure._git), "", False


def branch_commits(*revs: str) -> list[str] | None:
    """The commits `revs` select (base..HEAD, or HEAD ^a ^b), newest first, each as "sha subject"
    with the full sha; None when git cannot list them."""
    done = subprocess.run(
        ["git", "rev-list", "--no-commit-header", "--format=%H %s", *revs],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if done.returncode:
        return None
    out = done.stdout.decode("utf-8", errors="replace")  # bytes: no newline translation
    return [line for line in out.split("\n") if line]  # git ends a record with LF only


def visible(text: str) -> str:
    """`text` with each character that is not printable (a carriage return, ESC) shown as its
    repr escape, so it prints as one visible line."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def short(commit: str) -> str:
    """A "sha subject" line with its sha cut to 7 characters and its subject made visible()."""
    sha, _, subject = commit.partition(" ")
    return f"{sha[:7]} {visible(subject)}"


HEAD_LINE = "Reviewed-head: "  # a bug-pass transcript's first line: this, then the full sha
HEX = set("0123456789abcdef")


ECHO = 80  # the most of a refused first line a STOP repeats


def bug_pass(path: Path, commits: list[str], base: str) -> tuple[str | None, str]:
    """A bug-pass file's reviewed head, or None and why it does not count as done. The head is
    read from the file's first line only (it ends at LF, an optional CR before it), HEAD_LINE
    then a full lowercase sha in `commits`; a sha named anywhere else in the file changes
    nothing. A file that cannot be read (held open, denied) raises OSError: it is not at fault."""
    if path.is_dir():
        return None, "is a directory, not a file, so it cannot be read"
    raw = path.read_bytes()
    try:
        text: str | None = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is None or "\0" in text:  # BOM-less UTF-16 of ASCII decodes, with NULs
        return None, "is not UTF-8 text (UTF-16 or another encoding), so it cannot be read"
    text = text.removeprefix("\ufeff")  # a UTF-8 BOM, as an escape so no editor drops it
    if not text.strip():
        return None, "is empty"
    first = text.split("\n", 1)[0].removesuffix("\r")
    if not first.startswith(HEAD_LINE):
        return None, f'does not open with the line "{HEAD_LINE}<full 40-character commit sha>"'
    sha = first[len(HEAD_LINE) :]
    if len(sha) != 40 or not set(sha) <= HEX:
        shown = visible(first[:ECHO]) + ("..." if len(first) > ECHO else "")
        return None, f'opens with "{shown}", which names no full 40-character lowercase sha'
    for commit in commits:
        if commit.partition(" ")[0] == sha:
            return commit, ""
    return None, f"names {sha[:7]} as its reviewed head, which is not in {base}..HEAD (rebased?)"


def case_variants(names: set[str], name: str) -> list[str]:
    """The names in a folder that are `name` only when letter case is ignored."""
    return sorted(n for n in names if n != name and n.lower() == name.lower())


def set_aside(names: set[str], name: str) -> str | None:
    """The first of `name`.orig, `name`.2.orig ... `name`.99.orig that no file in the folder
    holds, letter case ignored, so a second set-aside file never replaces the first; None when
    every one is held."""
    held = {n.lower() for n in names}
    spares = (f"{name}{s}.orig" for s in ("", *(f".{n}" for n in range(2, 100))))
    return next((spare for spare in spares if spare.lower() not in held), None)


def set_aside_past(folder: str, names: set[str], name: str) -> str:
    """The way past a bug-pass file at fault: the owner renames it to an unused .orig name."""
    spare = set_aside(names, name)
    if spare is None:
        return (
            f"every set-aside name from {name}.orig to {name}.99.orig is taken in {folder}; the"
            " owner moves them elsewhere and prints this brief again"
        )
    return (
        f"the owner renames {folder}/{name} to {folder}/{spare} (kept, not counted against"
        " GATE2_CAP) and prints this brief again; any other gate2 name counts against it"
    )


def round_of(name: str, taken: set[str]) -> str:
    """The suffix of the first round whose `name` file is not taken: "", -r2, -r3 ..."""
    rounds = ("", *(f"-r{n}" for n in range(2, 100)))  # a re-run never overwrites a round
    return next(s for s in rounds if f"{name}{s}.txt" not in taken)


def evidence_dir(key: str) -> str:
    found = sorted(p for p in (ROOT / "evidence").glob(f"*/{key.lower()}") if p.is_dir())
    return found[0].relative_to(ROOT).as_posix() if len(found) == 1 else f"evidence/{key.lower()}"


def brief(
    phase: str,
    key: str,
    changed: list[str] | None,
    folder: str,
    *,
    after_merge: bool = False,
    approve: tuple[list[str], str] | None = None,
    existing: set[str] | None = None,
    unknown: str = "git could not list the change",
    wait: str = "",
    base: str = "origin/main",
    unread: list[str] | None = None,
    reviewed: str = "",
    tip: str = "",
) -> str:
    """The phase's prompt for a fresh agent. `changed` is the branch's diff, or after the merge
    the E2E paths the ticket merged; None is unknown, and `unknown` says why. `wait` is a fix
    the reader makes before the E2E can be judged, so no run is prescribed until it is made.
    `existing` names the files already in the evidence folder, so a re-run gets -r2, -r3 ...
    `unread` lists, newest first, the commits after `reviewed`, the head this round's bug pass
    reviewed (git rev-list reviewed..HEAD). `tip` is HEAD's full sha, the head a new bug pass
    reviews and names on its first line."""
    first, second = status_commands(key)
    empty = phase == "final" and not after_merge and changed == []
    again = f"uv run python scripts/brief.py final {key} --after-merge"
    again += "" if base == "origin/main" else f" --base {base}"
    if empty:  # a merged branch shows the same empty diff as one that changed nothing: unknown
        changed, wait = None, "the branch shows no change against its base (merged already?)"
    e2e = None if changed is None else [p for p in changed if closure.is_e2e_path(p)]
    # the not-owed final runs the checks, and the one with a fix to make first runs nothing
    stem = "check" if e2e == [] else "wait" if wait and e2e is None else "e2e"
    name = f"{stem}-{'post' if after_merge else 'pre'}" if phase == "final" else phase
    taken = existing or set()
    # a gate2 round ends with its invariants transcript: a bug-pass file alone is that round's
    suffix = round_of(name, taken)
    out_file, cold = f"{folder}/{name}{suffix}.txt", f"{folder}/gate2-cold{suffix}.txt"
    cold_done = cold.rsplit("/", 1)[1] in taken
    lines = [
        f"{key} {name} brief. Status comes from these two commands, never from chat or memory:",
        f"  {first}",
        f"  {second}",
        "From them state: the approved criteria and decisions, the commit tested, which evidence",
        "is stale or missing, and the next permitted step. Then read AGENTS.md and",
        "docs/playbooks/run-slice.md, and the catalogs matching the touched paths.",
        "",
    ]
    if phase == "preflight":
        lines += [
            "Run every technical claim in the ticket against the thing it names before any code.",
            f"Facts and their commands go to {folder}/preflight.txt; decisions go to a Jira",
            "comment, each tagged owner or default. Ask one question batch, each with a default.",
            f"Record in evidence/closure/{key}.toml the approved criteria and one NOT RUN row per",
            "criterion, each naming the command that proves it.",
        ]
        if approve:
            ids = ", ".join(f'"{i}"' for i in approve[0])  # TOML, ready to paste
            lines += [f"  approved_ids = [{ids}]", f'  approved_sha256 = "{approve[1]}"']
        lines += [
            "Only after the owner approves them, add the row the implement brief needs:",
            "[[approval]] with date, owner and criteria_sha256. It also needs the owner's own",
            f'Jira comment beginning "{APPROVED}", written after the last description edit.',
        ]
    elif phase == "implement":
        lines += [
            "Hand to a fresh agent through the host's delegation tool, with normal approvals",
            "and no permission bypass. Implement against the approved criteria. End at one",
            "commit. Gate 1 and Gate 2 go to other fresh agents with their own briefs.",
        ]
    elif phase == "gate1":
        lines += [
            "Hand to a fresh general-purpose subagent, not fork (Cursor: a fresh Task; Codex:",
            "fork_context false). Tests for the adversarial matrix; mutation-check every new test",
            "one behaviour at a time, GOOD/BAD labels above the real failure counts.",
            f"Capture raw output to {out_file}. Report back only the path and a one-line verdict.",
        ]
    elif phase == "gate2":
        bug = (
            [f"The bug pass is done ({cold} exists); do not run it again."]
            if cold_done
            else [
                f"First the {COLD} agent for the bug pass, on every host: give it the repo path,",
                "the review base, the review head as its full 40-character sha, and these two",
                "lines word for word (the evidence path is in them); the first line alone names",
                "the reviewed head:",
                f"  Write {cold} as UTF-8. Its first line is exactly this, nothing before it:",
                f"  {HEAD_LINE}{tip or '<full 40-character sha of the head you review>'}",
            ]
        )
        lines += bug
        if cold_done and unread is not None:
            rest = [f"  and {len(unread) - 5} more"] if len(unread) > 5 else []
            listed = [f"  {c}" for c in unread[:5]] + rest if unread else ["  none"]
            if reviewed:
                lines += [f"Reviewed head (the file's first line): {reviewed}"]
            lines += ["Commits after the head it reviewed, which it did not read:", *listed]
        lines += [
            "Then a general-purpose agent described as",
            "'Gate 2 invariants pass' runs docs/playbooks/review-pr.md; it names",
            f"{cold} and does not repeat that pass. Other hosts: a fresh session, code only first.",
            f"Capture raw output to {out_file}. Report the path, a verdict and the findings.",
        ]
        rules = (
            None if changed is None else [p for p in changed if check_budgets.is_prescriptive(p)]
        )
        if rules is None or rules:
            touched = "git could not list the change" if rules is None else ", ".join(rules)
            lines += [
                f"This change touches a prescriptive rule file ({touched}). Read every file in",
                "check_budgets.DOC_PATTERNS and list each contradiction between them, or 'none'.",
            ]
    elif e2e == []:
        # CLAUDE.md, Definition of done: a change touching no E2E path owes neither run
        lines += (
            [
                "No E2E is owed: the ticket's merges touch none of closure.E2E_PATHS, so run",
                "neither make eval nor make demo against merged main. Done for it is a green",
                "make check and the closure check above without --pre-merge.",
            ]
            if after_merge
            else [
                "No E2E is owed before the PR: this branch touches none of closure.E2E_PATHS, so",
                "run neither make eval nor make demo for it. Whether the ticket owes the",
                f"post-merge E2E is for the brief after the merge: final {key} --after-merge.",
                "Done for this PR is a green make check and the closure check above.",
            ]
        )
        lines += [
            f"Redirect both commands' output to {out_file} (no tee). Report only the path,",
            "the two exit codes and a verdict; a non-zero exit blocks Done.",
        ]
    elif wait and e2e is None:
        # a remedy comes first: a run now would be spent on a base that cannot judge the ticket
        lines += textwrap.wrap(f"The E2E cannot be judged yet: {wait}.", 99)
        lines += (
            ["If its PR merged, print the brief after the merge:", f"  {again}"]
            + ["If not, commit the change and print this brief again."]
            if empty
            else ["Do that first, then print this brief again:", f"  {again}"]
        )
        lines += ["Run neither make eval nor make demo until a brief prescribes them."]
    else:
        reason = unknown
        if e2e is not None:  # bounded as the closure check bounds it: a data regen is thousands
            more = f" and {len(e2e) - 1} more" if len(e2e) > 1 else ""
            reason = f"the change touches closure.E2E_PATHS ({e2e[0]}{more})"
        if after_merge and e2e is None:  # one instruction; the fail-safe run is its fallback
            judged = f"The E2E cannot be judged yet: {reason}. Run git fetch, then:"
            lines += textwrap.wrap(judged, 99)
            lines += [
                f"  {again}",
                "Only if it still cannot be judged is the E2E owed (fail safe):",
            ]
        else:
            lines += textwrap.wrap(f"The E2E is owed: {reason}.", 99)
        if e2e and not after_merge:  # a squash merge leaves the branch's diff as it was
            lines += [
                "A squash-merged branch still shows its change here. If its PR was squash-merged,",
                "this brief cannot tell, and the one after the merge waits while a PASS row's",
                "tested head is not on the base (a squash leaves it off): take it to the owner and",
                "run nothing.",
            ]
        # the transcript is the file make e2e (scripts/e2e_capture.py) writes, in the slice folder;
        # a ticket folder under evidence/slice-<N>/ names the slice, any other leaves <N> to fill
        parent = folder.rpartition("/")[0]
        n = parent.removeprefix("evidence/slice-")
        n = n if n != parent and n.isdigit() else "<N>"
        stage = "post" if after_merge else "pre"
        out_file = f"evidence/slice-{n}/{key.lower()}-e2e-{stage}.txt"
        lines += [
            "Run make eval and make demo (repeat 3 is in the recipe) in an isolated worktree with",
            f"  make e2e SLICE={n} TICKET={key} PHASE={stage}",
            f"which writes {out_file} and records HEAD at the start;",
            "record HEAD at the end. Never Read the transcript.",
        ]
        if n == "<N>":
            lines += ["<N> is the slice the ticket belongs to (docs/slices.md)."]
        lines += [
            "make e2e overwrites an earlier run's file there: commit that file before a re-run."
        ]
        if after_merge:
            lines += [
                "Against merged main. Then metric_compare.py compare evidence/latest.json --record",
                "and the closure check above without --pre-merge; a non-zero exit blocks Done.",
            ]
        lines += [
            f"Append every other command's output to {out_file} (>>, no tee). Report only the",
            "path, a verdict and the gated keys plus demo.misses from evidence/latest.json.",
        ]
    return "\n".join(lines) + "\n"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):  # a piped Windows stdout is cp1252; subjects are not
        sys.stdout.reconfigure(encoding="utf-8", errors=sys.stdout.errors)  # keep its handler
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("phase", choices=PHASES)
    parser.add_argument("key")
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--after-merge", action="store_true", help="final: the post-merge run")
    args = parser.parse_args()
    if args.after_merge and args.phase != "final":
        parser.error("--after-merge belongs to the final phase only")
    key = args.key.upper()
    path = ROOT / "evidence" / "closure" / f"{key}.toml"
    try:
        manifest = closure.load(path) if path.is_file() else None
    except (OSError, ValueError) as exc:  # tomllib.TOMLDecodeError is a ValueError
        print(f"  STOP  {path.name} cannot be read: {exc}", file=sys.stderr)
        return 1
    jira_fetch.load_env()
    setup = jira_fetch.signed_in_problems()  # this machine's setup: stops, and posts nothing
    if setup:
        for line in setup:
            print(f"  STOP  {line}", file=sys.stderr)
        print(f"{key}: this phase may not start: {setup[0]}.")
        return 1
    fields = jira_fetch._issue(key).get("fields") or {}
    description = fields.get("description")
    if is_closed(fields):
        status = str((fields.get("status") or {}).get("name") or "closed")
        print(closed_status(key, status, args.base, record_on(key, args.base)), end="")
        return 1
    ids = closure.required_ids(closure.adf_text(description))
    sha = closure.criteria_fingerprint(description)
    shapes = wrong_shapes(manifest)
    problems = shapes or compare(manifest, description, args.phase)
    owner = jira_fetch.owner_account_id()
    edited, since = who_edited(key, fields, owner)
    problems += edited
    if args.phase == "implement" and not shapes and not approved_by_owner(manifest, sha):
        problems.append(
            f'no [[approval]] row (date, owner, criteria_sha256 = "{sha}") approves these '
            "criteria; only the owner approves"
        )
    comments = all_comments(key) if args.phase == "implement" and since else []
    if args.phase == "implement" and since and not owner_approved(comments, owner, since):
        problems.append(
            f'no comment beginning "{APPROVED}" by the owner\'s account follows the last '
            f"description edit ({since.isoformat(timespec='seconds')}); any edit of the "
            "description voids an earlier one, even an edit outside the criteria; only the owner "
            "approves"
        )
        if misplaced_approval(comments, owner):
            problems.append(
                f'an owner comment holds "{APPROVED}" but not as the text of its first '
                "paragraph, heading or list item, where the approval is read"
            )
    if problems:
        for line in problems:
            print(f"  STOP  {line}", file=sys.stderr)
        print(f"{key}: this phase may not start: {problems[0]}.")
        if not (manifest or {}).get("approved_sha256"):  # a record from before CC-145
            record = f"evidence/closure/{key}.toml"
            print(f"Once the owner approves the live criteria, record in {record}:")
            print("  approved_ids = [" + ", ".join(f'"{i}"' for i in ids) + "]")
            print(f'  approved_sha256 = "{sha}"')
        if args.phase == "implement":
            sys.stdout.flush()
            report_blocked(key, sha, problems)
        return 1
    approve = (ids, sha) if args.phase == "preflight" else None
    changed: list[str] | None = []
    unknown, wait = "git could not list the change", ""
    if args.phase == "gate2" or (args.phase == "final" and not args.after_merge):
        changed = changed_files(args.base)
    elif args.phase == "final":
        changed, why, fix = merged_files(key, manifest, args.base)
        wait, unknown = (why, unknown) if fix else ("", why or unknown)
    folder = evidence_dir(key)
    existing = {p.name for p in (ROOT / folder).glob("*.txt")}
    unread, reviewed = None, ""
    cold = f"{folder}/{COLD}{round_of('gate2', existing)}.txt"
    # the names as the folder holds them: on a case-insensitive disk is_file() matches any case
    names = {p.name for p in (ROOT / folder).iterdir()} if (ROOT / folder).is_dir() else set()
    name = cold.rsplit("/", 1)[1]
    cased = case_variants(names, name)
    tip = ""
    if args.phase == "gate2" and (cased or name in names):
        head: str | None = None
        commits = None if cased else branch_commits(f"{args.base}..HEAD")
        # only a file at fault is set aside; a base git cannot read keeps the review
        fetch = f"fetch {args.base}, or pass a --base git can list, and print this brief again"
        if cased:  # never judged, and never named as an output while it exists
            why = "matches this round's bug-pass name only when letter case is ignored"
            past = f"the owner renames {folder}/{cased[0]} to {cold} and prints this brief again"
            if name in names:  # a case-sensitive disk holds both: never rename onto the round's
                past = set_aside_past(folder, names, cased[0])
            cold = f"{folder}/{cased[0]}"
        elif commits is None:
            why, past = f"cannot be judged: git cannot list {args.base}..HEAD", fetch
        else:
            try:
                head, why = bug_pass(ROOT / cold, commits, args.base)
                past = set_aside_past(folder, names, name)
            except OSError as exc:  # held open or denied: the file is not at fault, so kept
                why = f"cannot be read ({exc.strerror})"
                past = "the owner closes what holds it open and prints this brief again"
        # unread: in HEAD, in neither the reviewed head nor --base (a merged base is not unread)
        seen = "" if head is None else head.partition(" ")[0]
        after = None if head is None else branch_commits("HEAD", f"^{seen}", f"^{args.base}")
        if head is not None and after is None:
            why, past = f"cannot be judged: git cannot list HEAD ^{head[:7]} ^{args.base}", fetch
        if head is None or after is None:  # an existing file is never an output; owner decides
            stop = f"{cold} {why}, so it does not count as done; the next step is the owner's"
            print(f"  STOP  {stop}", file=sys.stderr)
            print(f"{key}: this phase may not start: {stop}.")
            print(f"The way past: {past}.")
            return 1
        unread, reviewed = [short(c) for c in after], short(head)
    elif args.phase == "gate2":  # a new bug pass: it reviews HEAD and names it on line 1
        newest = branch_commits("--max-count=1", "HEAD") or [""]
        tip = newest[0].partition(" ")[0]
    text = brief(
        args.phase,
        key,
        changed,
        folder,
        after_merge=args.after_merge,
        approve=approve,
        existing=existing,
        unknown=unknown,
        wait=wait,
        base=args.base,
        unread=unread,
        reviewed=reviewed,
        tip=tip,
    )
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
