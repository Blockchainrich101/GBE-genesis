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
#   * No LF in the message at all -> there is no separator, so the payload is
#     undefined -> FLAGGED_MALFORMED_HEADER.
#   * Writers must record the trusted hash the same way: SHA-256 of the bytes
#     after the header line's LF, raw.
#
# HEADER: the header line (UTF-8 decoded, strict) split on "|" must give exactly
#   five non-empty fields:
#   task ID | sender -> recipient | commit hash | task name | return type
#   Otherwise -> FLAGGED_MALFORMED_HEADER.
#
# STATUSES: ACCEPTED, HELD, FLAGGED_MISMATCH, FLAGGED_MALFORMED_HEADER, EXPIRED.
#
# This script was self-tested only on in-memory synthetic fixtures.
# It has NOT been run against live messages.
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
* No LF at all -> FLAGGED_MALFORMED_HEADER (payload cannot be located).

Header
------
UTF-8 decoded header text split on "|" must yield exactly five non-empty
fields (task ID, sender->recipient, commit hash, task name, return type);
otherwise FLAGGED_MALFORMED_HEADER. The task ID is the first field, stripped
of surrounding spaces, used exactly (so "#14" and "14" are different keys).

Trusted-hash ledger (read from a local path given by --ledger)
------------------------------------------------------------
JSON object:  {"trusted_hashes": {"#14": "<64 hex sha256 of payload body>"}}
A missing ledger file, or a ledger that is "{}", means "no trusted hashes
recorded" (everything holds).
A ledger that is unreadable/invalid JSON is an error (exit 3), never a guess.

State file (--state, optional but needed across runs)
----------------------------------------------------
JSON: {"held": {"<task id>": {"<payload sha256>": <first_held_epoch>}},
       "accepted": {"<task id>": {"payload_sha256": "...", "commit": "..."}},
       "expired": {"<task id>": ["<payload sha256>", ...]}}
Without --state, state lives only for this process.

Rules
-----
* First-arrival: task ID has no trusted hash yet -> HELD (not accepted).
  The hold is timed from when this script first saw that (task ID, payload).
  If the trusted hash appears before the timeout, the held payload is judged
  normally on its next check. If --timeout seconds pass first -> EXPIRED;
  an expired (task ID, payload) is never accepted afterwards, even if the
  trusted hash appears later. Default timeout: 86400 s (24 h) - a proposal,
  not a decided value. The timeout only expires holds; it is never a tiebreaker.
* Trusted hash present: payload hash == trusted -> ACCEPTED (recorded as the
  last accepted record for that ID). Payload hash != trusted ->
  FLAGGED_MISMATCH, not applied; the last accepted record is kept unchanged.
  Clock and arrival order never decide anything.
* Same payload re-delivered with the same ID is judged the same way (hash
  match), so duplicates are idempotent.

CLI
---
  python3 hash_check.py check MESSAGE_FILE --ledger LEDGER [--state STATE]
                              [--timeout SECONDS] [--now EPOCH]
  python3 hash_check.py hash MESSAGE_FILE        (print payload SHA-256 only)
  python3 hash_check.py --self-test              (in-memory synthetic fixtures)
Exit code: 0 ACCEPTED, 1 HELD, 2 FLAGGED_* or EXPIRED, 3 usage/IO/ledger error.
"""
import argparse
import hashlib
import json
import os
import sys
import time

DEFAULT_TIMEOUT = 86400  # seconds; proposed default, Richard to confirm

ACCEPTED = "ACCEPTED"
HELD = "HELD"
FLAGGED_MISMATCH = "FLAGGED_MISMATCH"
FLAGGED_MALFORMED_HEADER = "FLAGGED_MALFORMED_HEADER"
EXPIRED = "EXPIRED"

EXIT = {ACCEPTED: 0, HELD: 1, FLAGGED_MISMATCH: 2, FLAGGED_MALFORMED_HEADER: 2, EXPIRED: 2}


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
    return hashlib.sha256(payload).hexdigest()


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


def load_ledger(path):
    if path is None or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            obj = json.load(fh)
    except (OSError, ValueError) as e:
        raise LedgerError("cannot read ledger %s: %s" % (path, e))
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


def empty_state():
    return {"held": {}, "accepted": {}, "expired": {}}


def load_state(path):
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            st = json.load(fh)
        for k in ("held", "accepted", "expired"):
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
    res = {"status": None, "task_id": None, "payload_sha256": None, "trusted_sha256": None,
           "reason": "", "last_accepted": None}
    header, payload = split_message(data)
    if header is None:
        res.update(status=FLAGGED_MALFORMED_HEADER, reason="no LF separator; payload cannot be located")
        return res
    task_id, commit, err = parse_header(header)
    if err:
        res.update(status=FLAGGED_MALFORMED_HEADER, reason=err)
        return res
    ph = payload_sha256(payload)
    res.update(task_id=task_id, payload_sha256=ph, last_accepted=state["accepted"].get(task_id))

    if ph in state["expired"].get(task_id, []):
        res.update(status=EXPIRED, reason="this payload already expired while held; never accepted")
        return res

    trusted = ledger.get(task_id)
    if trusted is None:
        holds = state["held"].setdefault(task_id, {})
        first = holds.setdefault(ph, now)
        waited = now - first
        if waited >= timeout:
            del holds[ph]
            if not holds:
                del state["held"][task_id]
            state["expired"].setdefault(task_id, []).append(ph)
            res.update(status=EXPIRED, reason="no trusted hash after %.0f s (timeout %.0f s)" % (waited, timeout))
        else:
            res.update(status=HELD, reason="no trusted hash recorded for %s yet; held %.0f s of %.0f s"
                       % (task_id, waited, timeout))
        return res

    res["trusted_sha256"] = trusted
    # Trusted hash exists: any hold for this payload is resolved.
    holds = state["held"].get(task_id)
    if holds and ph in holds:
        del holds[ph]
        if not holds:
            del state["held"][task_id]

    if ph == trusted:
        state["accepted"][task_id] = {"payload_sha256": ph, "commit": commit}
        res.update(status=ACCEPTED, reason="payload hash matches trusted hash", last_accepted=state["accepted"][task_id])
    else:
        res.update(status=FLAGGED_MISMATCH,
                   reason="payload hash does not match trusted hash; not applied; last accepted record kept")
    return res


# ---------------------------------------------------------------- self-test
def self_test() -> int:
    H = b"#14 | Lenovo \xe2\x86\x92 Claude | commit abc123 | task: review | need: findings only"
    P_GOOD = b"findings: line one\r\nline two\r\n"      # CRLF payload, kept raw
    P_BAD = b"findings: line one\nline two\n"           # same text, LF only -> different bytes
    g = payload_sha256(P_GOOD)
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

    ledger = {"#14": g}
    t0 = 1_000_000.0

    st = empty_state()
    expect("match -> ACCEPTED", check(H + b"\r\n" + P_GOOD, ledger, st, t0)["status"], ACCEPTED)
    expect("accepted record stored", st["accepted"]["#14"]["payload_sha256"], g)
    expect("same payload again -> ACCEPTED (idempotent)", check(H + b"\n" + P_GOOD, ledger, st, t0 + 5)["status"], ACCEPTED)

    r = check(H + b"\n" + P_BAD, ledger, st, t0 + 10)
    expect("same ID, different payload -> FLAGGED_MISMATCH", r["status"], FLAGGED_MISMATCH)
    expect("mismatch keeps last accepted record", st["accepted"]["#14"]["payload_sha256"], g)

    # arrival order must not matter: mismatch first, then match
    st2 = empty_state()
    expect("mismatch arriving first -> FLAGGED_MISMATCH", check(H + b"\n" + P_BAD, ledger, st2, t0)["status"], FLAGGED_MISMATCH)
    expect("no accepted record created by mismatch", "#14" in st2["accepted"], False)
    expect("match arriving later -> ACCEPTED", check(H + b"\n" + P_GOOD, ledger, st2, t0 + 1)["status"], ACCEPTED)

    # first arrival
    st3 = empty_state()
    expect("no trusted hash -> HELD", check(H + b"\n" + P_GOOD, {}, st3, t0)["status"], HELD)
    expect("still no trusted hash, within timeout -> HELD", check(H + b"\n" + P_GOOD, {}, st3, t0 + 100)["status"], HELD)
    expect("trusted hash appears before timeout -> ACCEPTED", check(H + b"\n" + P_GOOD, ledger, st3, t0 + 200)["status"], ACCEPTED)
    expect("hold cleared after resolution", st3["held"], {})

    st4 = empty_state()
    check(H + b"\n" + P_BAD, {}, st4, t0)
    expect("held mismatch, hash appears -> FLAGGED_MISMATCH", check(H + b"\n" + P_BAD, ledger, st4, t0 + 50)["status"], FLAGGED_MISMATCH)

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


def main(argv=None):
    ap = argparse.ArgumentParser(description="GBE payload hash check (payload body bytes only).")
    ap.add_argument("--self-test", action="store_true", help="run in-memory synthetic self-test")
    ap.add_argument("command", nargs="?", choices=["check", "hash"])
    ap.add_argument("message_file", nargs="?")
    ap.add_argument("--ledger", help="trusted-hash ledger JSON path")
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
        print(payload_sha256(payload))
        return 0
    if not a.ledger:
        print("ERROR: --ledger is required for check", file=sys.stderr)
        return 3
    if a.timeout < 0:
        print("ERROR: --timeout must be >= 0", file=sys.stderr)
        return 3
    try:
        ledger = load_ledger(a.ledger)
        state = load_state(a.state)
    except (LedgerError, OSError, ValueError) as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 3
    now = a.now if a.now is not None else time.time()
    res = check(data, ledger, state, now, a.timeout)
    save_state(a.state, state)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return EXIT[res["status"]]


if __name__ == "__main__":
    sys.exit(main())
