#!/usr/bin/env python3
# ============================================================================
# GBE payload hash check  (tests/hash_check.py)
#
# BYTE DEFINITION (exact):
#   * A message is raw bytes:  HEADER LINE + SEPARATOR + PAYLOAD BODY.
#   * The message is read in binary mode. No decoding, no newline translation,
#     no trimming anywhere.
#   * SEPARATOR = the first LF byte (0x0A) in the message.
#   * HEADER LINE = all bytes before that first LF. If the byte immediately
#     before that LF is CR (0x0D), that single CR is the CRLF line ending and is
#     NOT part of the header text. Any other CR stays in the header text.
#   * PAYLOAD BODY = every byte AFTER that first LF, exactly as received.
#     No newline normalization (CRLF stays CRLF), no trimming, no stripping of
#     a trailing newline, no BOM removal. A payload that begins with CR keeps it.
#   * HASH = SHA-256 over the PAYLOAD BODY bytes only. The header line and its
#     line ending are excluded. Output is lowercase hex.
#     [superseded 2026-12-14: the hash now covers the header line AND the body together
#      (see "REVISION 2026-12-14" below). The body-only definition above is kept as the
#      audit trail of what this script did before that date.]
#   * No LF in the message at all -> there is no separator, so the payload is
#     undefined -> FLAGGED_MALFORMED_HEADER.
#   * Writers must record the trusted hash the same way: SHA-256 of the bytes
#     after the header line's LF, raw.
#     [superseded 2026-12-14: writers must now record SHA-256 of the WHOLE message
#      (canonical header line + LF + body, defined below), e.g. via "hash_check.py hash FILE".]
#
# HEADER: the header line (UTF-8 decoded, strict) split on "|" must give exactly
#   five non-empty fields:
#   task ID | sender -> recipient | commit hash | task name | return type
#   Otherwise -> FLAGGED_MALFORMED_HEADER.
#
# STATUSES: ACCEPTED, HELD, FLAGGED_MISMATCH, FLAGGED_MALFORMED_HEADER, EXPIRED.
#   [added 2026-12-14: FLAGGED_FOR_RICHARD is not a new status; it is a flag carried on HELD
#    results (result key "flag", plus "needs_decision": "Richard") and recorded in the state
#    file under "conflicts". See "REVISION 2026-12-14" below.]
#
# This script was self-tested only on in-memory synthetic fixtures.
# It has NOT been run against live messages.
#
# REVISION 2026-12-14 (Richard's follow-up; rule five of tests/task_template.txt at 73902c7)
#   AUDIT NOTE: before this revision this file contained NO sender-confirmation comments or
#   code (the only "sender" text is the header field name "sender -> recipient"). No comment
#   or docstring line has been deleted in this revision; superseded lines stay in place with
#   a dated "superseded 2026-12-14" note beside them.
#   1. WHAT IS HASHED (exact bytes). SHA-256 over the WHOLE MESSAGE:
#        hash input = HEADER LINE bytes (all five fields, the commit field included; a single
#                     CR that is part of a CRLF line ending removed) + 0x0A + PAYLOAD BODY bytes
#                     exactly as received (no trimming, no newline translation, no BOM removal).
#      For a message that uses an LF line ending this is exactly the file's bytes
#      ("sha256sum FILE" gives the same value). Only a CRLF header line ending is normalised
#      to LF (the old "CRLF tolerated as a line ending only" rule is kept). So two messages
#      with identical text but different commits (or any different header field) now have
#      different hashes. "hash" and the trusted-hash ledger use this same value.
#   2. HASH MATCH IS RECOMMEND-ONLY. If one task ID has copies with different whole-message
#      hashes, EVERY copy stays HELD and none is ever ACCEPTED or applied; all are flagged for
#      Richard's decision (flag FLAGGED_FOR_RICHARD, needs_decision "Richard"). A copy whose hash
#      equals the trusted hash is only RECORDED as "recommended" (naming the hash), still not
#      applied. Arrival order and clock time never decide anything.
#   3. LONE MESSAGE (no conflict seen): unchanged except for a settle window. No trusted hash ->
#      HELD, then EXPIRED after --timeout (as before). Trusted hash differs -> FLAGGED_MISMATCH
#      (as before). Trusted hash matches -> previously ACCEPTED at once; now HELD (recommended)
#      for the --timeout window, and ACCEPTED only when it is checked again after that window and
#      no differing copy of the same ID has appeared. Reason: accepting at first sight would
#      bless whichever copy arrived first, which rule five/six forbid. Old behaviour: --timeout 0.
#   4. COMPATIBILITY: trusted hashes recorded over the body only no longer match. The committed
#      tests/trusted_hashes.json was empty ({"trusted_hashes": {}}), so nothing is invalidated.
# ============================================================================
"""GBE payload hash check.

Message layout and hash scope
-----------------------------
message = header line + separator + payload body.
* Read as raw bytes (binary); nothing is decoded or normalized.
* The separator is the FIRST LF (0x0A). The header line is everything before
  it, minus one immediately preceding CR if present (CRLF tolerated as a line
  ending only).
* The payload body is every byte after that first LF, exactly as received:
  no newline normalization, no trimming, no trailing-newline stripping.
* SHA-256 is computed over the payload body bytes only; header excluded.
  [superseded 2026-12-14: SHA-256 is now computed over the whole message: the header line
  (five fields, commit included; a CRLF line ending's CR removed) + LF + the payload body, raw.]
* No LF at all -> FLAGGED_MALFORMED_HEADER (payload cannot be located).

Header
------
UTF-8 decoded header text split on "|" must yield exactly five non-empty
fields (task ID, sender->recipient, commit hash, task name, return type);
otherwise FLAGGED_MALFORMED_HEADER. The task ID is the first field, stripped
of surrounding spaces, used exactly (so "#14" and "14" are different keys).

Trusted-hash ledger (in the repo: tests/trusted_hashes.json)
-----------------------------------------------------------
Default ledger: tests/trusted_hashes.json, i.e. "trusted_hashes.json" in the
same directory as this script (resolved from the script's own location, not
the current directory). Override with --ledger PATH.
JSON object:  {"trusted_hashes": {"#14": "<64 hex sha256 of payload body>"}}
  [superseded 2026-12-14: the value is the 64-hex SHA-256 of the WHOLE message (header line + LF +
  body, see above); a body-only hash recorded earlier will not match. The file format is unchanged.]
The committed tests/trusted_hashes.json starts as {"trusted_hashes": {}}.
A missing ledger file, or a ledger that is "{}", means "no trusted hashes
recorded" (everything holds).
A ledger that is unreadable/invalid JSON is an error (exit 3), never a guess.

Ledger integrity ("nobody can quietly edit")
-------------------------------------------
When the ledger is inside a git checkout, only its COMMITTED version (HEAD) is
trusted:
* The committed bytes are read with "git show HEAD:<path>".
* "git status --porcelain --untracked-files=all -- <ledger>" must be empty.
  If it shows the ledger modified, staged, deleted or untracked, the ledger is
  treated as UNTRUSTED: it is ignored, messages whose ID would be looked up
  stay HELD (they expire normally after the timeout), and a warning is printed
  to stderr.
* If the ledger is not in HEAD (never committed), it is UNTRUSTED the same way.
* Every committed change to the ledger is visible in git history
  (git log -- tests/trusted_hashes.json). Anyone who can push can still commit
  a change; branch protection on main would be the remaining guard against
  that. This script does not change any repo or GitHub settings.
If the ledger is NOT inside a git checkout, git cannot vouch for it: a warning
is printed and the file on disk is used as-is (fallback).
If git is not installed or a git command fails, a warning is printed and the
ledger is treated as UNTRUSTED (messages stay HELD) - fallback fails closed.
--ledger-trust {auto,committed,disk} controls this: auto (default) as above;
committed = always require the committed version; disk = skip the git check
and use the file on disk (prints a warning).

State file (--state, optional but needed across runs)
----------------------------------------------------
JSON: {"held": {"<task id>": {"<payload sha256>": <first_held_epoch>}},
       "accepted": {"<task id>": {"payload_sha256": "...", "commit": "..."}},
       "expired": {"<task id>": ["<payload sha256>", ...]}}
  [added 2026-12-14: the hashes in "held", "accepted" and "expired" are whole-message hashes (the
  accepted record key is "message_sha256"; the old key "payload_sha256" is no longer written).
  New keys: "copies": {"<task id>": {"<message sha256>": {"commit": ..., "first_seen": epoch}}} and
  "conflicts": {"<task id>": {"flag": "FLAGGED_FOR_RICHARD", "needs_decision": "Richard",
  "hashes": [...], "commits": {...}, "recommended": "<hash>"|null, "recommended_applied": false,
  "tiebreaker": "hash match"|null, "accepted_before_conflict": "<hash>"|null}}]
Without --state, state lives only for this process.

Rules
-----
* First-arrival: task ID has no trusted hash yet -> HELD (not accepted).
  The hold is timed from when this script first saw that (task ID, payload).
  If the trusted hash appears before the timeout, the held payload is judged
  normally on its next check. If --timeout seconds pass first -> EXPIRED;
  an expired (task ID, payload) is never accepted afterwards, even if the
  trusted hash appears later. Default timeout: 30 s (decided by Richard:
  holds are short, seconds not minutes); override with --timeout SECONDS.
  The timeout only expires holds; it is never a tiebreaker.
  A hold only expires when the message is checked again; the script does not
  run a timer by itself.
  [superseded 2026-12-14 for the trusted-hash case: a lone copy whose hash matches the trusted hash
  is no longer accepted at first sight; see the 2026-12-14 rules below. A conflicting ID is never
  expired: its flag stays until Richard decides.]
* Trusted hash present: payload hash == trusted -> ACCEPTED (recorded as the
  last accepted record for that ID). Payload hash != trusted ->
  FLAGGED_MISMATCH, not applied; the last accepted record is kept unchanged.
  Clock and arrival order never decide anything.
  [superseded 2026-12-14: hash == trusted is no longer applied at once, and a differing copy of the
  same ID is no longer judged one message at a time; see the 2026-12-14 rules below.]
* Same payload re-delivered with the same ID is judged the same way (hash
  match), so duplicates are idempotent.

Rules revised 2026-12-14 (these override the bullets above where they differ)
-----------------------------------------------------------------------------
* Deciding hash = SHA-256 of the whole message: header line (commit field included, CRLF's CR
  removed) + LF + body, raw. Identical text with a different commit is a different message.
* Same task ID, different whole-message hashes ("conflict"): ALL copies are HELD; none is ever
  ACCEPTED or applied. Each result carries "flag": "FLAGGED_FOR_RICHARD" and
  "needs_decision": "Richard", and the state file records the conflict under "conflicts".
  If a copy's hash equals the trusted hash it is recorded as "recommended" (naming the hash) with
  "recommended_applied": false; hash match is recommend-only. No trusted hash -> no recommendation.
  Arrival order and clock time never matter; the outcome is the same in either order. Conflict
  holds do not expire. Nothing asks anyone else to confirm; the decision is Richard's.
* Lone message (no differing copy seen): no trusted hash -> HELD, EXPIRED after --timeout; hash
  differs from trusted -> FLAGGED_MISMATCH; hash equals trusted -> HELD (recommended) for the
  --timeout window, then ACCEPTED on the next check if no differing copy appeared (--timeout 0
  accepts immediately). A differing copy arriving after such an ACCEPTED is held and flagged, and
  the conflict record notes "accepted_before_conflict"; the earlier acceptance is not undone.

CLI
---
  python3 hash_check.py check MESSAGE_FILE [--ledger LEDGER] [--state STATE]
                              [--timeout SECONDS] [--now EPOCH]
                              [--ledger-trust auto|committed|disk]
  (default ledger: trusted_hashes.json next to this script)
  python3 hash_check.py hash MESSAGE_FILE        (print payload SHA-256 only)
  python3 hash_check.py --self-test              (in-memory synthetic fixtures)
Exit code: 0 ACCEPTED, 1 HELD, 2 FLAGGED_* or EXPIRED, 3 usage/IO/ledger error.
  [added 2026-12-14: a HELD copy that is part of a conflict also exits 1; read the "flag" field.]
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

DEFAULT_TIMEOUT = 30  # seconds; decided by Richard (holds are seconds, not minutes)
DEFAULT_LEDGER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trusted_hashes.json")

ACCEPTED = "ACCEPTED"
HELD = "HELD"
FLAGGED_MISMATCH = "FLAGGED_MISMATCH"
FLAGGED_MALFORMED_HEADER = "FLAGGED_MALFORMED_HEADER"
EXPIRED = "EXPIRED"

EXIT = {ACCEPTED: 0, HELD: 1, FLAGGED_MISMATCH: 2, FLAGGED_MALFORMED_HEADER: 2, EXPIRED: 2}

# Added 2026-12-14: flag carried on HELD results (and in state["conflicts"]) when one task ID has
# copies with different whole-message hashes. Not a status; exit code stays that of HELD (1).
FLAG_FOR_RICHARD = "FLAGGED_FOR_RICHARD"
NEEDS_DECISION = "Richard"


class LedgerError(Exception):
    pass


def split_message(data: bytes):
    """Return (header_bytes, payload_bytes) or (None, None) if there is no LF."""
    i = data.find(b"\n")
    if i < 0:
        return None, None
    header = data[:i]
    if header.endswith(b"\r"):
        header = header[:-1]
    return header, data[i + 1:]


def payload_sha256(payload: bytes) -> str:
    # Since 2026-12-14 this body-only hash is informational only (printed as "payload_sha256");
    # decisions use message_sha256() below.
    return hashlib.sha256(payload).hexdigest()


def message_sha256(data: bytes) -> str:
    """Added 2026-12-14. SHA-256 over the WHOLE message: header line bytes (all five fields,
    commit included; a single CR that is part of a CRLF line ending removed) + 0x0A + payload
    body bytes exactly as received. For an LF-terminated header this equals sha256 of the raw
    file. Returns None if there is no LF (no header/body split is possible)."""
    header, payload = split_message(data)
    if header is None:
        return None
    return hashlib.sha256(header + b"\n" + payload).hexdigest()


def parse_header(header: bytes):
    """Return (task_id, commit_field, None) or (None, None, reason)."""
    try:
        text = header.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None, None, "header is not valid UTF-8"
    fields = text.split("|")
    if len(fields) != 5:
        return None, None, "expected 5 fields separated by '|', found %d" % len(fields)
    fields = [f.strip() for f in fields]
    empty = [n + 1 for n, f in enumerate(fields) if not f]
    if empty:
        return None, None, "empty field(s): %s" % ", ".join(map(str, empty))
    return fields[0], fields[2], None


def _is_hex64(s) -> bool:
    return isinstance(s, str) and len(s) == 64 and all(c in "0123456789abcdefABCDEF" for c in s)


def parse_ledger_text(text, path):
    try:
        obj = json.loads(text)
    except ValueError as e:
        raise LedgerError("cannot parse ledger %s: %s" % (path, e))
    # "{}" is a valid ledger with no trusted hashes recorded yet.
    th = obj.get("trusted_hashes", {}) if isinstance(obj, dict) else None
    if not isinstance(th, dict):
        raise LedgerError("ledger must be {\"trusted_hashes\": {task_id: sha256}}")
    out = {}
    for k, v in th.items():
        if not _is_hex64(v):
            raise LedgerError("ledger entry for %r is not a 64-hex SHA-256" % k)
        out[str(k).strip()] = v.lower()
    return out


def load_ledger(path):
    if path is None or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        raise LedgerError("cannot read ledger %s: %s" % (path, e))
    return parse_ledger_text(text, path)


def _git(args, cwd):
    return subprocess.run(["git"] + args, cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=20)


def ledger_trust(path, mode="auto"):
    """Decide which ledger bytes may be trusted.

    Returns (ledger_dict, trusted_bool, note). trusted_bool False means the
    ledger must be ignored (treated as empty -> messages stay HELD).
    """
    disk_exists = os.path.exists(path)
    if mode == "disk":
        return load_ledger(path), True, "WARNING: --ledger-trust disk: git check skipped; using %s on disk as-is" % path
    if shutil.which("git") is None:
        return {}, False, "WARNING: git not found; cannot verify the ledger is committed; ledger treated as UNTRUSTED (messages stay HELD)"
    folder = os.path.dirname(os.path.abspath(path))
    while not os.path.isdir(folder) and os.path.dirname(folder) != folder:
        folder = os.path.dirname(folder)
    try:
        r = _git(["rev-parse", "--show-toplevel"], folder)
    except (OSError, subprocess.SubprocessError) as e:
        return {}, False, "WARNING: git failed (%s); ledger treated as UNTRUSTED (messages stay HELD)" % e
    if r.returncode != 0:
        if mode == "committed":
            return {}, False, "WARNING: %s is not inside a git checkout; committed version required; ledger treated as UNTRUSTED (messages stay HELD)" % path
        return load_ledger(path), True, "WARNING: %s is not inside a git checkout; cannot verify it is committed; using the file on disk as-is (fallback)" % path
    top = r.stdout.decode("utf-8", "replace").strip()
    rel = os.path.relpath(os.path.abspath(path), top).replace(os.sep, "/")
    try:
        st = _git(["status", "--porcelain", "--untracked-files=all", "--", rel], top)
        head = _git(["show", "HEAD:" + rel], top)
    except (OSError, subprocess.SubprocessError) as e:
        return {}, False, "WARNING: git failed (%s); ledger treated as UNTRUSTED (messages stay HELD)" % e
    if st.returncode != 0:
        return {}, False, "WARNING: git status failed; ledger treated as UNTRUSTED (messages stay HELD)"
    dirty = st.stdout.decode("utf-8", "replace").strip()
    if dirty:
        return {}, False, "WARNING: ledger %s is modified/uncommitted (%s); untrusted, ignored; messages stay HELD" % (rel, dirty.replace("\n", "; "))
    if head.returncode != 0:
        if not disk_exists:
            return {}, True, "ledger %s does not exist (committed or on disk); no trusted hashes" % rel
        return {}, False, "WARNING: ledger %s is not committed in HEAD; untrusted; messages stay HELD" % rel
    return parse_ledger_text(head.stdout.decode("utf-8"), "HEAD:" + rel), True, "ledger %s: using committed version (HEAD), clean" % rel


def empty_state():
    # 2026-12-14: added "copies" and "conflicts" (see docstring); old state files still load.
    return {"held": {}, "accepted": {}, "expired": {}, "copies": {}, "conflicts": {}}


def load_state(path):
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            st = json.load(fh)
        for k in ("held", "accepted", "expired", "copies", "conflicts"):
            st.setdefault(k, {})
        return st
    return empty_state()


def save_state(path, st):
    if not path:
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


def check(data: bytes, ledger: dict, state: dict, now: float, timeout: float = DEFAULT_TIMEOUT):
    """Judge one message. Mutates state. Returns a result dict."""
    # REVISED 2026-12-14 (see "REVISION 2026-12-14" at the top): the deciding hash is the
    # WHOLE-MESSAGE hash; a task ID with copies of different hashes is a conflict: every copy is
    # HELD, flagged for Richard, and a trusted-hash match is only RECOMMENDED, never applied.
    res = {"status": None, "task_id": None, "message_sha256": None, "payload_sha256": None,
           "trusted_sha256": None, "reason": "", "last_accepted": None}
    header, payload = split_message(data)
    if header is None:
        res.update(status=FLAGGED_MALFORMED_HEADER, reason="no LF separator; payload cannot be located")
        return res
    task_id, commit, err = parse_header(header)
    if err:
        res.update(status=FLAGGED_MALFORMED_HEADER, reason=err)
        return res
    ph = payload_sha256(payload)      # body only; informational since 2026-12-14
    mh = message_sha256(data)         # deciding hash since 2026-12-14
    for k in ("held", "accepted", "expired", "copies", "conflicts"):
        state.setdefault(k, {})
    res.update(task_id=task_id, message_sha256=mh, payload_sha256=ph, last_accepted=state["accepted"].get(task_id))
    trusted = ledger.get(task_id)
    res["trusted_sha256"] = trusted

    # Remember every distinct whole-message hash seen for this ID, in whatever order it arrives.
    copies = state["copies"].setdefault(task_id, {})
    copies.setdefault(mh, {"commit": commit, "first_seen": now})

    if mh in state["expired"].get(task_id, []):
        res.update(status=EXPIRED, reason="this message already expired while held; never accepted")
        return res

    expired = state["expired"].get(task_id, [])
    live = [h for h in copies if h not in expired]
    acc = state["accepted"].get(task_id)
    acc_hash = acc.get("message_sha256") if isinstance(acc, dict) else None
    conflict = (any(h != mh for h in live)
                or (acc_hash is not None and acc_hash != mh)
                or task_id in state["conflicts"])

    if not conflict and acc_hash == mh:
        res.update(status=ACCEPTED, reason="same message already accepted (idempotent)")
        return res

    if conflict:
        # Same task ID, different whole-message hashes: hold everything, flag Richard, recommend only.
        holds = state["held"].setdefault(task_id, {})
        for h in live:
            if h != acc_hash:
                holds.setdefault(h, copies[h]["first_seen"])
        hashes = sorted(set(live) | ({acc_hash} if acc_hash else set()))
        prev = state["conflicts"].get(task_id, {})
        recommended = trusted if trusted in hashes else prev.get("recommended")
        commits = {h: (copies.get(h) or {}).get("commit") for h in hashes}
        if acc_hash and commits.get(acc_hash) is None:
            commits[acc_hash] = acc.get("commit")
        state["conflicts"][task_id] = {
            "flag": FLAG_FOR_RICHARD, "needs_decision": NEEDS_DECISION, "task_id": task_id,
            "hashes": hashes, "commits": commits, "recommended": recommended,
            "recommended_applied": False, "tiebreaker": "hash match" if recommended else None,
            "accepted_before_conflict": acc_hash}
        if recommended:
            why = ("hash match with the trusted hash RECOMMENDS copy %s (recommend-only; not applied)" % recommended)
        else:
            why = "no copy matches a trusted hash; no recommendation"
        res.update(status=ACCEPTED if mh == acc_hash else HELD,
                   flag=FLAG_FOR_RICHARD, needs_decision=NEEDS_DECISION,
                   conflict_hashes=hashes, recommended=recommended, recommended_applied=False,
                   this_copy_recommended=(recommended == mh),
                   tiebreaker="hash match" if recommended else None,
                   reason=("same task ID %s with different whole-message hashes: all copies HELD, none applied; "
                           "flagged for Richard's decision; %s" % (task_id, why))
                   + ("; this copy was already accepted before the conflicting copy arrived" if mh == acc_hash else ""))
        return res

    if trusted is None:
        holds = state["held"].setdefault(task_id, {})
        first = holds.setdefault(mh, now)
        waited = now - first
        if waited >= timeout:
            del holds[mh]
            if not holds:
                del state["held"][task_id]
            state["expired"].setdefault(task_id, []).append(mh)
            res.update(status=EXPIRED, reason="no trusted hash after %.0f s (timeout %.0f s)" % (waited, timeout))
        else:
            res.update(status=HELD, reason="no trusted hash recorded for %s yet; held %.0f s of %.0f s"
                       % (task_id, waited, timeout))
        return res

    # Trusted hash exists: any hold for this payload is resolved.
    # (2026-12-14: for a MATCHING lone copy the hold is kept for the settle window instead; see below.)
    if mh != trusted:
        holds = state["held"].get(task_id)
        if holds and mh in holds:
            del holds[mh]
            if not holds:
                del state["held"][task_id]
        res.update(status=FLAGGED_MISMATCH,
                   reason="message hash does not match trusted hash; not applied; last accepted record kept")
        return res

    # Lone copy whose whole-message hash matches the trusted hash. It is held for the --timeout
    # settle window so that a differing copy of the same ID can still arrive and make this a
    # conflict (otherwise arrival order would decide). Accepted only when checked again after it.
    holds = state["held"].setdefault(task_id, {})
    first = holds.setdefault(mh, now)
    waited = now - first
    if waited < timeout:
        res.update(status=HELD, recommended=mh, recommended_applied=False,
                   reason="message hash matches trusted hash (recommended); held %.0f s of %.0f s settle window "
                          "so a differing copy of %s can still arrive; not applied yet" % (waited, timeout, task_id))
        return res
    del holds[mh]
    if not holds:
        del state["held"][task_id]
    state["accepted"][task_id] = {"message_sha256": mh, "commit": commit}
    res.update(status=ACCEPTED, reason="message hash matches trusted hash; no differing copy seen in the settle window",
               last_accepted=state["accepted"][task_id])
    return res


# ---------------------------------------------------------------- self-test
def settled_status(msg, lg, t0):
    """Added 2026-12-14. Status a caller ends up with for a lone message: ACCEPTED if it is accepted
    when checked again after the settle window, otherwise the status at first sight."""
    st = empty_state()
    first = check(msg, lg, st, t0)["status"]
    later = check(msg, lg, st, t0 + DEFAULT_TIMEOUT)["status"]
    return ACCEPTED if later == ACCEPTED else first


def self_test() -> int:
    H = b"#14 | Lenovo \xe2\x86\x92 Claude | commit abc123 | task: review | need: findings only"
    P_GOOD = b"findings: line one\r\nline two\r\n"      # CRLF payload, kept raw
    P_BAD = b"findings: line one\nline two\n"           # same text, LF only -> different bytes
    g = payload_sha256(P_GOOD)
    gm = message_sha256(H + b"\n" + P_GOOD)   # added 2026-12-14: whole-message hash = the deciding/trusted hash
    results = []

    def expect(name, got, want):
        ok = got == want
        results.append(ok)
        print("%s  %-58s got=%s want=%s" % ("PASS" if ok else "FAIL", name, got, want))

    # byte definition
    h, p = split_message(H + b"\n" + P_GOOD)
    expect("LF header: payload is raw bytes after LF", p == P_GOOD, True)
    h, p = split_message(H + b"\r\n" + P_GOOD)
    expect("CRLF header: CR removed from header only", (h, p) == (H, P_GOOD), True)
    h, p = split_message(H + b"\n\r\n" + b"x")
    expect("payload starting with CRLF keeps the CR", p == b"\r\nx", True)
    expect("CRLF vs LF payload hash differently", payload_sha256(P_GOOD) != payload_sha256(P_BAD), True)
    expect("header bytes excluded from hash", payload_sha256(split_message(b"other|h|e|a|d\n" + P_GOOD)[1]) == g, True)
    expect("no LF -> no split", split_message(H), (None, None))

    # superseded 2026-12-14: was  ledger = {"#14": g}  (body-only hash). The ledger now holds the whole-message hash.
    ledger = {"#14": gm}
    t0 = 1_000_000.0

    # --- 2026-12-14 rewrite of the next block. Old expectations (kept here as the audit trail):
    #   "match -> ACCEPTED" at t0; "accepted record stored" == payload_sha256 g;
    #   "same payload again -> ACCEPTED (idempotent)"; "same ID, different payload -> FLAGGED_MISMATCH";
    #   "mismatch keeps last accepted record".
    # New behaviour: a lone match is HELD for the settle window then ACCEPTED; a differing copy of the
    # same ID is HELD and flagged for Richard (the earlier acceptance is kept and noted).
    st = empty_state()
    expect("match -> HELD (recommended, settle window)", check(H + b"\r\n" + P_GOOD, ledger, st, t0)["status"], HELD)
    expect("match, after settle window -> ACCEPTED (LF vs CRLF header: same hash)",
           check(H + b"\n" + P_GOOD, ledger, st, t0 + DEFAULT_TIMEOUT)["status"], ACCEPTED)
    expect("accepted record stored (message hash)", st["accepted"]["#14"]["message_sha256"], gm)
    expect("same message again -> ACCEPTED (idempotent)", check(H + b"\n" + P_GOOD, ledger, st, t0 + 35)["status"], ACCEPTED)

    r = check(H + b"\n" + P_BAD, ledger, st, t0 + 40)
    expect("same ID, different payload after acceptance -> HELD + FLAGGED_FOR_RICHARD", (r["status"], r.get("flag")), (HELD, FLAG_FOR_RICHARD))
    expect("conflict keeps last accepted record", st["accepted"]["#14"]["message_sha256"], gm)
    expect("conflict notes accepted_before_conflict", st["conflicts"]["#14"]["accepted_before_conflict"], gm)

    # arrival order must not matter: mismatch first, then match
    st2 = empty_state()
    expect("mismatch arriving first -> FLAGGED_MISMATCH", check(H + b"\n" + P_BAD, ledger, st2, t0)["status"], FLAGGED_MISMATCH)
    expect("no accepted record created by mismatch", "#14" in st2["accepted"], False)
    # superseded 2026-12-14: was expect("match arriving later -> ACCEPTED", ... ACCEPTED). Now a conflict:
    r2 = check(H + b"\n" + P_GOOD, ledger, st2, t0 + 1)
    expect("match arriving later -> HELD + FLAGGED_FOR_RICHARD (recommend-only)", (r2["status"], r2.get("flag")), (HELD, FLAG_FOR_RICHARD))
    expect("match arriving later is recommended, not applied", (r2["recommended"], r2["recommended_applied"], "#14" in st2["accepted"]), (gm, False, False))

    # first arrival
    st3 = empty_state()
    expect("no trusted hash -> HELD", check(H + b"\n" + P_GOOD, {}, st3, t0)["status"], HELD)
    expect("still no trusted hash, within 30 s timeout -> HELD", check(H + b"\n" + P_GOOD, {}, st3, t0 + 10)["status"], HELD)
    # superseded 2026-12-14: was expect("trusted hash appears before timeout -> ACCEPTED", ... t0 + 20 ..., ACCEPTED)
    expect("trusted hash appears before timeout -> HELD (settle window from first sight)", check(H + b"\n" + P_GOOD, ledger, st3, t0 + 20)["status"], HELD)
    expect("settle window over -> ACCEPTED", check(H + b"\n" + P_GOOD, ledger, st3, t0 + 30)["status"], ACCEPTED)
    expect("hold cleared after resolution", st3["held"], {})

    st4 = empty_state()
    check(H + b"\n" + P_BAD, {}, st4, t0)
    expect("held mismatch, hash appears -> FLAGGED_MISMATCH", check(H + b"\n" + P_BAD, ledger, st4, t0 + 5)["status"], FLAGGED_MISMATCH)

    st5 = empty_state()
    check(H + b"\n" + P_GOOD, {}, st5, t0)
    expect("held past timeout -> EXPIRED", check(H + b"\n" + P_GOOD, {}, st5, t0 + DEFAULT_TIMEOUT)["status"], EXPIRED)
    expect("expired payload, hash appears later -> still EXPIRED",
           check(H + b"\n" + P_GOOD, ledger, st5, t0 + DEFAULT_TIMEOUT + 1)["status"], EXPIRED)
    expect("expired never accepted", "#14" in st5["accepted"], False)
    st6 = empty_state()
    check(H + b"\n" + P_GOOD, {}, st6, t0)
    expect("custom timeout 10 s, 11 s later -> EXPIRED",
           check(H + b"\n" + P_GOOD, {}, st6, t0 + 11, timeout=10)["status"], EXPIRED)

    expect("default timeout is 30 s", DEFAULT_TIMEOUT, 30)
    st8 = empty_state()
    check(H + b"\n" + P_GOOD, {}, st8, t0)
    expect("default: held 29 s -> HELD", check(H + b"\n" + P_GOOD, {}, st8, t0 + 29)["status"], HELD)
    expect("default: held 30 s -> EXPIRED", check(H + b"\n" + P_GOOD, {}, st8, t0 + 30)["status"], EXPIRED)
    expect("default ledger is trusted_hashes.json beside script",
           os.path.basename(DEFAULT_LEDGER) == "trusted_hashes.json"
           and os.path.dirname(DEFAULT_LEDGER) == os.path.dirname(os.path.abspath(__file__)), True)

    # ---- added 2026-12-14: whole-message hash, conflicts, recommend-only, order independence
    H2 = H.replace(b"commit abc123", b"commit def456")
    expect("commit is part of the hash: same text, different commit -> different hash",
           message_sha256(H2 + b"\n" + P_GOOD) != gm, True)
    expect("(old gap) body-only hash is identical for those two", payload_sha256(P_GOOD) == payload_sha256(split_message(H2 + b"\n" + P_GOOD)[1]), True)
    expect("hash input is header+LF+body (equals sha256 of the LF file)", gm, hashlib.sha256(H + b"\n" + P_GOOD).hexdigest())
    expect("CRLF header line ending hashes like LF", message_sha256(H + b"\r\n" + P_GOOD), gm)
    expect("no LF -> message_sha256 is None", message_sha256(H), None)

    def conflict_run(msgs, led):
        s_ = empty_state()
        out_ = [check(m, led, s_, t0 + i) for i, m in enumerate(msgs)]
        out_ += [check(m, led, s_, t0 + 10 + i) for i, m in enumerate(msgs)]   # re-check inside the window
        return s_, out_

    for label, (mA, mB) in (("different text", (H + b"\n" + P_GOOD, H + b"\n" + P_BAD)),
                            ("different commit", (H + b"\n" + P_GOOD, H2 + b"\n" + P_GOOD))):
        hA, hB = message_sha256(mA), message_sha256(mB)
        for lname, led in (("trusted=A", {"#14": hA}), ("trusted=B", {"#14": hB}), ("no trusted hash", {})):
            want_rec = led.get("#14")
            s_ab, o_ab = conflict_run([mA, mB], led)
            s_ba, o_ba = conflict_run([mB, mA], led)
            tag = "%s / %s" % (label, lname)
            expect("conflict %s: both copies HELD, none accepted (A,B)" % tag,
                   ([o["status"] for o in o_ab[2:]], s_ab["accepted"]), ([HELD, HELD], {}))
            expect("conflict %s: both copies HELD, none accepted (B,A)" % tag,
                   ([o["status"] for o in o_ba[2:]], s_ba["accepted"]), ([HELD, HELD], {}))
            expect("conflict %s: both flagged for Richard" % tag,
                   all(o.get("flag") == FLAG_FOR_RICHARD and o.get("needs_decision") == "Richard" for o in o_ab[2:] + o_ba[2:]), True)
            expect("conflict %s: recommended == trusted copy, never applied" % tag,
                   (s_ab["conflicts"]["#14"]["recommended"], s_ab["conflicts"]["#14"]["recommended_applied"]), (want_rec, False))
            expect("conflict %s: same state in both arrival orders" % tag,
                   (s_ab["conflicts"], sorted(s_ab["held"]["#14"])), (s_ba["conflicts"], sorted(s_ba["held"]["#14"])))
    s_x, o_x = conflict_run([H + b"\n" + P_GOOD, H + b"\n" + P_BAD], {"#14": gm})
    later = check(H + b"\n" + P_BAD, {"#14": gm}, s_x, t0 + 100000)
    expect("conflict hold never expires, never accepted", (later["status"], later.get("flag"), s_x["accepted"]), (HELD, FLAG_FOR_RICHARD, {}))
    expect("--timeout 0 accepts a lone matching copy at once (old behaviour)",
           check(H + b"\n" + P_GOOD, ledger, empty_state(), t0, timeout=0)["status"], ACCEPTED)

    # ledger git-trust checks in temporary synthetic git repos (deleted afterwards)
    git_trust_tests(expect, H, P_GOOD, ledger, t0)

    # malformed headers
    st7 = empty_state()
    expect("4 fields -> FLAGGED_MALFORMED_HEADER",
           check(b"#14 | Lenovo -> Claude | commit abc123 | task: review\n" + P_GOOD, ledger, st7, t0)["status"],
           FLAGGED_MALFORMED_HEADER)
    expect("empty field -> FLAGGED_MALFORMED_HEADER",
           check(b"#14 |  | commit abc123 | task: review | need: findings only\n" + P_GOOD, ledger, st7, t0)["status"],
           FLAGGED_MALFORMED_HEADER)
    expect("6 fields -> FLAGGED_MALFORMED_HEADER",
           check(H + b" | extra\n" + P_GOOD, ledger, st7, t0)["status"], FLAGGED_MALFORMED_HEADER)
    expect("no LF -> FLAGGED_MALFORMED_HEADER", check(H, ledger, st7, t0)["status"], FLAGGED_MALFORMED_HEADER)
    expect("invalid UTF-8 header -> FLAGGED_MALFORMED_HEADER",
           check(b"\xff\xfe | a | b | c | d\n" + P_GOOD, ledger, st7, t0)["status"], FLAGGED_MALFORMED_HEADER)
    expect("malformed messages change no state", st7, empty_state())

    # example ledger format (synthetic fixture, in memory only)
    fixture = json.loads('{"trusted_hashes": {"#14": "%s"}}' % g)
    expect("ledger fixture keyed by task ID", fixture["trusted_hashes"]["#14"], g)

    n_ok = sum(results)
    print("\nself-test: %d/%d passed" % (n_ok, len(results)))
    return 0 if n_ok == len(results) else 1


def git_trust_tests(expect, H, P_GOOD, ledger, t0):
    import tempfile
    if shutil.which("git") is None:
        print("SKIP  git not installed; ledger git-trust tests skipped")
        return
    g = ledger["#14"]
    tmp = tempfile.mkdtemp(prefix="hash_check_selftest_")
    try:
        repo = os.path.join(tmp, "repo")
        os.makedirs(os.path.join(repo, "tests"))
        env_args = ["-c", "user.name=selftest", "-c", "user.email=selftest@example.invalid", "-c", "commit.gpgsign=false"]
        _git(["init", "-q"], repo)
        led = os.path.join(repo, "tests", "trusted_hashes.json")
        with open(led, "w") as fh:
            fh.write('{"trusted_hashes": {}}\n')
        _git(["add", "tests/trusted_hashes.json"], repo)
        _git(env_args + ["commit", "-q", "-m", "empty ledger"], repo)

        def judge(path, mode="auto"):
            lg, ok, note = ledger_trust(path, mode)
            # superseded 2026-12-14: was  return check(H + b"\n" + P_GOOD, lg, empty_state(), t0)["status"], ok
            return settled_status(H + b"\n" + P_GOOD, lg, t0), ok

        expect("git: committed empty ledger, clean -> HELD", judge(led), (HELD, True))
        with open(led, "w") as fh:
            fh.write('{"trusted_hashes": {"#14": "%s"}}\n' % g)
        expect("git: ledger edited, uncommitted -> HELD (untrusted)", judge(led), (HELD, False))
        _git(["add", "tests/trusted_hashes.json"], repo)
        expect("git: ledger staged, not committed -> HELD (untrusted)", judge(led), (HELD, False))
        _git(env_args + ["commit", "-q", "-m", "record hash"], repo)
        expect("git: committed ledger with hash, clean -> ACCEPTED", judge(led), (ACCEPTED, True))
        with open(led, "w") as fh:
            fh.write('{"trusted_hashes": {}}\n')
        expect("git: committed hash, then edited away uncommitted -> HELD", judge(led), (HELD, False))
        _git(["checkout", "--", "tests/trusted_hashes.json"], repo)
        expect("git: edit reverted -> ACCEPTED", judge(led), (ACCEPTED, True))
        os.remove(led)
        expect("git: ledger deleted, uncommitted -> HELD (untrusted)", judge(led), (HELD, False))
        _git(["checkout", "--", "tests/trusted_hashes.json"], repo)
        untracked = os.path.join(repo, "tests", "other_ledger.json")
        with open(untracked, "w") as fh:
            fh.write('{"trusted_hashes": {"#14": "%s"}}\n' % g)
        expect("git: untracked ledger file -> HELD (untrusted)", judge(untracked), (HELD, False))
        expect("git: untracked ledger with --ledger-trust disk -> ACCEPTED", judge(untracked, "disk"), (ACCEPTED, True))

        outside = os.path.join(tmp, "nogit")
        os.makedirs(outside)
        oled = os.path.join(outside, "trusted_hashes.json")
        with open(oled, "w") as fh:
            fh.write('{"trusted_hashes": {"#14": "%s"}}\n' % g)
        lg, ok, note = ledger_trust(oled, "auto")
        if "not inside a git checkout" in note:
            expect("no git checkout, auto -> fallback to disk, ACCEPTED", (settled_status(H + b"\n" + P_GOOD, lg, t0), ok), (ACCEPTED, True))
            # (2026-12-14: was check(...)["status"] at t0; settled_status adds the settle-window re-check)
            expect("no git checkout, committed required -> HELD", judge(oled, "committed"), (HELD, False))
        else:
            print("NOTE  temp dir is inside a git checkout (%s); no-checkout fallback not exercised" % note)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    # superseded 2026-12-14: description was "GBE payload hash check (payload body bytes only)."
    ap = argparse.ArgumentParser(description="GBE message hash check (whole message: header line + body).")
    ap.add_argument("--self-test", action="store_true", help="run in-memory synthetic self-test")
    ap.add_argument("command", nargs="?", choices=["check", "hash"])
    ap.add_argument("message_file", nargs="?")
    ap.add_argument("--ledger", default=None,
                    help="trusted-hash ledger JSON path (default: trusted_hashes.json next to this script)")
    ap.add_argument("--ledger-trust", choices=["auto", "committed", "disk"], default="auto",
                    help="auto: committed git version if in a checkout, else disk with warning (default)")
    ap.add_argument("--state", help="state JSON path (holds, accepted, expired)")
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                    help="seconds a hold may wait for its trusted hash (default %d)" % DEFAULT_TIMEOUT)
    ap.add_argument("--now", type=float, default=None, help="override current epoch seconds (testing)")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()
    if not a.command or not a.message_file:
        ap.print_help()
        return 3
    try:
        with open(a.message_file, "rb") as fh:
            data = fh.read()
    except OSError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 3
    if a.command == "hash":
        _, payload = split_message(data)
        if payload is None:
            print("ERROR: no LF separator; payload cannot be located", file=sys.stderr)
            return 3
        # superseded 2026-12-14: was print(payload_sha256(payload)) (body only).
        print(message_sha256(data))
        return 0
    if a.timeout < 0:
        print("ERROR: --timeout must be >= 0", file=sys.stderr)
        return 3
    ledger_path = a.ledger if a.ledger else DEFAULT_LEDGER
    try:
        ledger, trusted, note = ledger_trust(ledger_path, a.ledger_trust)
        if note.startswith("WARNING"):
            print(note, file=sys.stderr)
        state = load_state(a.state)
    except (LedgerError, OSError, ValueError) as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 3
    now = a.now if a.now is not None else time.time()
    res = check(data, ledger, state, now, a.timeout)
    save_state(a.state, state)
    res["ledger"] = ledger_path
    res["ledger_trusted"] = trusted
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return EXIT[res["status"]]


if __name__ == "__main__":
    sys.exit(main())
