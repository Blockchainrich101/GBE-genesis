[... earlier output omitted: 395 lines, 23098 characters dropped from the start ...]

def load_state(path):
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            st = json.load(fh)
        for k in ("held", "accepted", "expired", "copies", "conflicts", "decisions"):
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
    for k in ("held", "accepted", "expired", "copies", "conflicts", "decisions"):
        state.setdefault(k, {})
    res.update(task_id=task_id, message_sha256=mh, payload_sha256=ph, last_accepted=state["accepted"].get(task_id))
    trusted = ledger.get(task_id)
    res["trusted_sha256"] = trusted

    # Added 2026-12-14 (b): Richard has already settled this task ID with the release command.
    # Only the kept copy is ACCEPTED; every other copy (including new ones) is permanently REFUSED.
    # Nothing is recorded in state for a refused copy.
    dec = state["decisions"].get(task_id)
    if dec:
        if dec["decision"] == "keep" and mh == dec["kept"]:
            res.update(status=ACCEPTED, decision=dec["decision"],
                       reason="released by Richard's decision (kept copy)")
        else:
            res.update(status=REFUSED, decision=dec["decision"],
                       reason="refused: task ID %s was settled by Richard (%s); this copy is not the kept one"
                              % (task_id, dec["decision"]))
        return res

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


# ---------------------------------------------------------------- release (added 2026-12-14 (b), (c))
ZERO_SHA = "0" * 64


class ReleaseRefused(Exception):
    """The release command declined; state and log must be left untouched."""


class LogIntegrityError(Exception):
    """The decision log failed its hash-chain verification."""


def utc_iso(epoch: float) -> str:
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def parse_log(data: bytes):
    """Split log bytes into [(raw_line_bytes, line_sha256, obj_or_None)]; also report an unterminated tail."""
    parts = data.split(b"\n")
    unterminated = bool(parts[-1])
    if not unterminated:
        parts = parts[:-1]
    recs = []
    for raw in parts:
        try:
            obj = json.loads(raw.decode("utf-8"))
        except ValueError:
            obj = None
        recs.append((raw, _sha(raw), obj if isinstance(obj, dict) else None))
    return recs, unterminated


def append_chained(path, make_entry):
    """Append one hash-linked JSON line to the append-only decision log.

    The file is opened in append mode, locked (where fcntl exists), the existing lines are read,
    make_entry(records) builds the entry (it may raise ReleaseRefused or return None to append
    nothing), "seq" and "prev" (SHA-256 of the previous line's exact bytes, without its LF) are
    added, and the line is written, flushed and fsync'ed. A log that did not exist before and
    receives nothing is not left behind. Returns (entry, line_sha256) or None."""
    existed = os.path.exists(path)
    try:
        with open(path, "a+b") as fh:
            try:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            except ImportError:
                pass            # no fcntl (Windows): no lock; single writer assumed
            fh.seek(0)
            recs, unterminated = parse_log(fh.read())
            if unterminated:
                raise OSError("decision log %s ends with an unterminated line; run 'verify'" % path)
            entry = make_entry([(sha, obj) for _, sha, obj in recs])
            if entry is None:
                result = None
            else:
                entry["seq"] = len(recs) + 1
                entry["prev"] = recs[-1][1] if recs else ZERO_SHA
                raw = json.dumps(entry, sort_keys=True, ensure_ascii=False).encode("utf-8")
                fh.write(raw + b"\n")
                fh.flush()
                os.fsync(fh.fileno())
                result = (entry, _sha(raw))
    except BaseException:
        if not existed and os.path.exists(path) and os.path.getsize(path) == 0:
            os.remove(path)
        raise
    if result is None and not existed and os.path.exists(path) and os.path.getsize(path) == 0:
        os.remove(path)
    return result


def latest_unsettled_hold(records, task_id):
    """records = [(line_sha, obj)]. The newest hold line for task_id that no settle line resolves."""
    settled = {o.get("hold_sha256") for _, o in records if o and o.get("type") == "settle"}
    found = None
    for sha, o in records:
        if o and o.get("type") == "hold" and o.get("task_id") == task_id and sha not in settled:
            found = (sha, o)
    return found


def append_hold_if_needed(path, state, task_id, now, rule_version):
    """Journal the hold for a task ID that is in an unresolved conflict (once per distinct set of copies)."""
    conf = state.get("conflicts", {}).get(task_id)
    if not conf or conf.get("resolved"):
        return None

    def make(records):
        cur = latest_unsettled_hold(records, task_id)
        if cur and sorted(cur[1].get("hashes", [])) == sorted(conf["hashes"]):
            return None
        return {"type": "hold", "task_id": task_id, "hashes": sorted(conf["hashes"]), "commits": conf.get("commits"),
                "recommended": conf.get("recommended"), "flag": FLAG_FOR_RICHARD, "rule_version": rule_version,
                "timestamp": utc_iso(now), "epoch": now}
    return append_chained(path, make)


def append_accept_line(path, task_id, message_hash, commit, now, rule_version):
    """Journal an ordinary (non-conflicting) acceptance so the public read feed can show it in order."""
    return append_chained(path, lambda records: {
        "type": "accept", "task_id": task_id, "message_sha256": message_hash, "commit": commit,
        "rule_version": rule_version, "timestamp": utc_iso(now), "epoch": now})


def verify_log(path, expect_head=None):
    """Check the hash chain. Detects a missing hold, a broken link, a reordered or edited line.

    Rules: line i has seq == i; prev == SHA-256 of line i-1 (zeros for line 1); a settle line's
    hold_sha256 equals the SHA-256 of an EARLIER hold line for the same task ID that no other settle
    resolved. (Editing only the very last line cannot be seen from inside the file: record the
    printed head hash and pass it back with --expect-head.)"""
    problems = []
    if not os.path.exists(path):
        return {"ok": False, "lines": 0, "head": None, "problems": ["decision log %s does not exist" % path],
                "holds": 0, "settles": 0, "unresolved": []}
    with open(path, "rb") as fh:
        recs, unterminated = parse_log(fh.read())
    if unterminated:
        problems.append("log ends with an unterminated line (truncated write?)")
    prev = ZERO_SHA
    holds, settled_holds, unresolved = {}, set(), {}
    n_hold = n_settle = 0
    for i, (raw, sha, o) in enumerate(recs, 1):
        if o is None:
            problems.append("line %d is not a JSON object" % i)
            prev = sha
            continue
        if o.get("seq") != i:
            problems.append("line %d: seq is %r, expected %d (line removed, inserted or reordered)" % (i, o.get("seq"), i))
        if o.get("prev") != prev:
            problems.append("line %d: broken link: prev is %s, expected %s (an earlier line was edited, removed or reordered)"
                            % (i, o.get("prev"), prev))
        t = o.get("type")
        if t == "hold":
            n_hold += 1
            holds[sha] = o.get("task_id")
            unresolved[sha] = o.get("task_id")
        elif t == "settle":
            n_settle += 1
            hs = o.get("hold_sha256")
            if hs not in holds:
                problems.append("line %d: settle for %s has no matching earlier hold line (missing hold)" % (i, o.get("task_id")))
            elif holds[hs] != o.get("task_id"):
                problems.append("line %d: settle task ID %r differs from its hold's task ID %r" % (i, o.get("task_id"), holds[hs]))
            elif hs in settled_holds:
                problems.append("line %d: hold %s settled twice" % (i, hs))
            else:
                settled_holds.add(hs)
                unresolved.pop(hs, None)
        elif t != "accept":
            problems.append("line %d: unknown line type %r" % (i, t))
        prev = sha
    head = recs[-1][1] if recs else ZERO_SHA
    if expect_head is not None and head != expect_head:
        problems.append("head hash %s does not match the expected head %s (tail edited, truncated or appended to)" % (head, expect_head))
    # superseded holds (same task ID, newer hold line) are not "unresolved"
    latest = {}
    for h, tid in unresolved.items():
        latest[tid] = h
    return {"ok": not problems, "lines": len(recs), "head": head, "problems": problems,
            "holds": n_hold, "settles": n_settle, "unresolved": sorted(latest)}


def public_records(path, after=0):
    """The ONLY downstream read path. Shows settled resolutions and ordinary accepted messages.

    Hold lines are never shown. Records are numbered densely (n = 1, 2, ...) over the visible
    records only, so the numbering has no gaps that would show a pending decision. Fails closed
    (LogIntegrityError) if the hash chain does not verify. A missing log is an empty feed."""
    if not os.path.exists(path):
        return [], after
    v = verify_log(path)
    if not v["ok"]:
        raise LogIntegrityError("; ".join(v["problems"]))
    with open(path, "rb") as fh:
        recs, _ = parse_log(fh.read())
    out, n = [], 0
    for _, _, o in recs:
        t = o.get("type")
        if t == "accept":
            n += 1
            rec = {"n": n, "type": "accepted", "task_id": o["task_id"], "message_sha256": o["message_sha256"],
                   "commit": o.get("commit"), "timestamp": o["timestamp"]}
        elif t == "settle":
            n += 1
            rec = {"n": n, "type": "settled", "task_id": o["task_id"], "decision": o["decision"], "kept": o.get("kept"),
                   "refused": o.get("refused"), "timestamp": o["timestamp"], "rule_version": o.get("rule_version")}
        else:
            continue            # hold lines (unresolved decisions) are filtered out
        if n > after:
            out.append(rec)
    return out, max(n, after)


# Result keys that reveal a conflict hold; removed from every public (downstream) output.
CONFLICT_KEYS = ("flag", "needs_decision", "conflict_hashes", "recommended", "recommended_applied",
                 "this_copy_recommended", "tiebreaker")


def public_view(res, state, now, timeout):
    """What hash_check prints publicly for one message.

    A message in an unresolved conflict (or any HELD message) is shown as an ordinary message that is
    simply not delivered yet: status HELD, reason "not delivered yet; held N s of T s", no hash
    recommendation, no trusted hash, no last-accepted record. The flag, needs_decision, recommended
    and the conflict hash list are only visible through "release status" (private view)."""
    out = dict(res)
    was_conflict = "flag" in out
    for k in CONFLICT_KEYS:
        out.pop(k, None)
    if out.get("status") == HELD:
        tid, mh = out.get("task_id"), out.get("message_sha256")
        first = state.get("held", {}).get(tid, {}).get(mh, now)
        waited = min(max(now - first, 0), timeout)
        out.update(reason="not delivered yet; held %.0f s of %.0f s" % (waited, timeout),
                   trusted_sha256=None, last_accepted=None)
    elif was_conflict and out.get("status") == ACCEPTED:
        out.update(reason="same message already accepted (idempotent)")
    return out


def release(state, task_id, keep, reject_both, now, rule_version, log_path):
    """Settle a conflict hold. Raises ReleaseRefused (state and log untouched) or returns the settle entry.

    Order: validate everything, append the hash-linked settle line (fsync) which names the exact
    hold line it resolves, then mutate state. The caller saves state afterwards, so a decision never
    exists in state without its log record, and a settle never exists without its hold."""
    if (keep is None) == (not reject_both):
        raise ReleaseRefused("give exactly one of --keep MESSAGE_SHA256 or --reject-both")
    if task_id in state.get("decisions", {}):
        d = state["decisions"][task_id]
        raise ReleaseRefused("task ID %s was already settled (%s at %s); not changed" % (task_id, d["decision"], d["timestamp"]))
    conf = state.get("conflicts", {}).get(task_id)
    if not conf:
        raise ReleaseRefused("no conflict hold flagged for Richard exists for task ID %s; nothing to release" % task_id)
    hashes = sorted(conf["hashes"])
    if keep is not None:
        keep = keep.strip().lower()
        if keep not in hashes:
            raise ReleaseRefused("--keep %s is not one of the held copies of %s (held: %s)" % (keep, task_id, ", ".join(hashes)))
    if os.path.exists(log_path):
        v = verify_log(log_path)
        if not v["ok"]:
            raise ReleaseRefused("decision log %s failed verification (%s); not settling" % (log_path, v["problems"][0]))
    kept = keep
    refused = [h for h in hashes if h != kept]
    prev_acc = (state.get("accepted", {}).get(task_id) or {}).get("message_sha256")

    def make(records):
        cur = latest_unsettled_hold(records, task_id)
        if cur is None:
            raise ReleaseRefused("no unsettled hold line for %s in the decision log %s; a settle cannot exist without its hold"
                                 % (task_id, log_path))
        if sorted(cur[1].get("hashes", [])) != hashes:
            raise ReleaseRefused("the logged hold for %s lists different copies than the state; not settling" % task_id)
        return {"type": "settle", "timestamp": utc_iso(now), "epoch": now, "task_id": task_id,
                "decision": "keep" if kept else "reject_both", "kept": kept, "refused": refused,
                "hold_sha256": cur[0], "rule_version": rule_version, "recommended": conf.get("recommended"),
                "decided_by": "Richard",
                "superseded_accepted": prev_acc if prev_acc and prev_acc != kept else None}
    entry, _line_sha = append_chained(log_path, make)   # may raise OSError: nothing has changed yet
    # --- from here on only in-memory state changes (caller saves)
    state["decisions"][task_id] = {k: entry[k] for k in ("decision", "kept", "refused", "timestamp", "rule_version")}
    state["held"].pop(task_id, None)
    if kept:
        state["accepted"][task_id] = {"message_sha256": kept, "commit": (conf.get("commits") or {}).get(kept),
                                      "released_by": "Richard"}
    elif prev_acc:
        del state["accepted"][task_id]            # a previously accepted copy is rejected too
    conf.update(flag=None, needs_decision=None, resolved=True, resolution=entry["decision"])
    return entry


def private_status(state, task_id=None):
    """Richard's private view of conflict holds (the only place the hold and its flag are visible)."""
    def one(tid):
        conf, dec = state.get("conflicts", {}).get(tid), state.get("decisions", {}).get(tid)
        if dec:
            return {"task_id": tid, "state": "SETTLED", "decision": dec}
        if conf:
            return {"task_id": tid, "state": "HOLD_PENDING_DECISION", "flag": conf.get("flag"),
                    "needs_decision": conf.get("needs_decision"), "hashes": conf.get("hashes"),
                    "commits": conf.get("commits"), "recommended": conf.get("recommended"),
                    "recommended_applied": conf.get("recommended_applied"), "tiebreaker": conf.get("tiebreaker"),
                    "accepted_before_conflict": conf.get("accepted_before_conflict")}
        return {"task_id": tid, "state": "NO_HOLD"}
    if task_id is not None:
        return one(task_id)
    ids = sorted(set(state.get("conflicts", {})) | set(state.get("decisions", {})))
    return {"tasks": [one(t) for t in ids]}


def _log_path_for(a):
    return getattr(a, "decision_log", None) or ((a.state + ".decisions.jsonl") if getattr(a, "state", None) else None)


def release_main(argv):
    if argv and argv[0] == "status":
        sp = argparse.ArgumentParser(prog="hash_check.py release status",
                                     description="PRIVATE view of conflict holds and their flag (Richard only).")
        sp.add_argument("task_id", nargs="?", help="task ID (omit with --all)")
        sp.add_argument("--all", action="store_true", help="show every hold and settled decision")
        sp.add_argument("--state", required=True, help="state JSON path")
        sa = sp.parse_args(argv[1:])
        if sa.all == (sa.task_id is not None):
            print("ERROR: give a task ID or --all", file=sys.stderr)
            return 3
        try:
            state = load_state(sa.state)
        except (OSError, ValueError) as e:
            print("ERROR: %s" % e, file=sys.stderr)
            return 3
        print(json.dumps(private_status(state, None if sa.all else sa.task_id.strip()), indent=2, ensure_ascii=False))
        return 0
    ap = argparse.ArgumentParser(prog="hash_check.py release",
                                 description="Settle a conflict hold (FLAGGED_FOR_RICHARD) for one task ID. "
                                             "Quote the task ID in the shell, e.g. \"#14\". "
                                             "Private view: 'release status TASK_ID|--all --state STATE'.")
    ap.add_argument("task_id", help="task ID of the held conflict, exactly as in the header")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--keep", metavar="MESSAGE_SHA256", help="release this copy; permanently refuse every other copy")
    g.add_argument("--reject-both", action="store_true", help="permanently refuse all copies")
    ap.add_argument("--state", required=True, help="state JSON path (holds, conflicts, decisions)")
    ap.add_argument("--decision-log", default=None,
                    help="append-only, hash-linked JSON-lines decision log (default: STATE + '.decisions.jsonl')")
    ap.add_argument("--rule-version", default=RULE_VERSION,
                    help="7-char commit hash of the rule version in force (default %s)" % RULE_VERSION)
    ap.add_argument("--now", type=float, default=None, help="override current epoch seconds (testing)")
    a = ap.parse_args(argv)
    if len(a.rule_version) != 7 or any(c not in "0123456789abcdef" for c in a.rule_version):
        print("ERROR: --rule-version must be a 7-character lowercase hex commit hash", file=sys.stderr)
        return 3
    log_path = _log_path_for(a)
    try:
        state = load_state(a.state)
        now = a.now if a.now is not None else time.time()
        entry = release(state, a.task_id.strip(), a.keep, a.reject_both, now, a.rule_version, log_path)
        save_state(a.state, state)
    except ReleaseRefused as e:
        print("REFUSED: %s" % e, file=sys.stderr)
        return EXIT_RELEASE_REFUSED
    except (OSError, ValueError) as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 3
    print(json.dumps({"released": True, "decision_log": log_path, "entry": entry}, indent=2, ensure_ascii=False))
    return 0


def read_main(argv):
    """Public downstream read: settled resolutions and ordinary accepted messages only (no holds)."""
    ap = argparse.ArgumentParser(prog="hash_check.py read",
                                 description="Public read of the decision log. Unresolved holds are never shown. "
                                             "(No HTTP endpoint exists or is built; this is the read function.)")
    ap.add_argument("--decision-log", default=None, help="decision log path")
    ap.add_argument("--state", default=None, help="state path; log defaults to STATE + '.decisions.jsonl'")
    ap.add_argument("--after", type=int, default=0, help="only records with n greater than this")
    a = ap.parse_args(argv)
    log_path = _log_path_for(a)
    if not log_path:
        print("ERROR: give --decision-log or --state", file=sys.stderr)
        return 3
    try:
        recs, last = public_records(log_path, a.after)
    except LogIntegrityError:
        print("ERROR: decision log failed its integrity check; nothing served", file=sys.stderr)
        return 5
    except OSError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 3
    print(json.dumps({"records": recs, "last": last}, indent=2, ensure_ascii=False))
    return 0


def verify_main(argv):
    """Private integrity check of the decision log (hash chain, hold<->settle links)."""
    ap = argparse.ArgumentParser(prog="hash_check.py verify",
                                 description="Verify the decision log's hash chain: missing hold, broken link, reordering. "
                                             "PRIVATE (it names unresolved holds).")
    ap.add_argument("--decision-log", default=None, help="decision log path")
    ap.add_argument("--state", default=None, help="state path; log defaults to STATE + '.decisions.jsonl'")
    ap.add_argument("--expect-head", default=None, help="head hash recorded earlier; detects tail edits/truncation")
    a = ap.parse_args(argv)
    log_path = _log_path_for(a)
    if not log_path:
        print("ERROR: give --decision-log or --state", file=sys.stderr)
        return 3
    v = verify_log(log_path, a.expect_head)
    print(json.dumps(v, indent=2, ensure_ascii=False))
    return 0 if v["ok"] else EXIT_VERIFY_FAILED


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

    # ---- added 2026-12-14 (b), (c): release command, hash-linked decision log, visibility contract
    import tempfile as _tf
    rdir = _tf.mkdtemp(prefix="hash_check_release_selftest_")
    try:
        mA, mB, mC = H + b"\n" + P_GOOD, H + b"\n" + P_BAD, H2 + b"\n" + P_GOOD
        hA, hB, hC = message_sha256(mA), message_sha256(mB), message_sha256(mC)

        def conflicted(led, lg):
            s_ = empty_state()
            check(mA, led, s_, t0)
            check(mB, led, s_, t0 + 1)
            append_hold_if_needed(lg, s_, "#14", t0 + 1, RULE_VERSION)
            return s_

        def log_lines(path):
            return open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []

        lg1 = os.path.join(rdir, "d1.jsonl")
        s1 = conflicted({"#14": hA}, lg1)
        expect("hold line journaled once for the conflict", len(log_lines(lg1)), 1)
        append_hold_if_needed(lg1, s1, "#14", t0 + 2, RULE_VERSION)
        expect("same conflict is not journaled twice", len(log_lines(lg1)), 1)
        hold_sha = hashlib.sha256(log_lines(lg1)[0].encode("utf-8")).hexdigest()
        e1 = release(s1, "#14", hB, False, t0 + 50, RULE_VERSION, lg1)   # keep B although A is recommended
        expect("release --keep B: entry decision/kept/refused", (e1["decision"], e1["kept"], e1["refused"]), ("keep", hB, [hA]))
        expect("settle line names the exact hold line it resolves + chains to it", (e1["hold_sha256"], e1["prev"], e1["seq"]), (hold_sha, hold_sha, 2))
        expect("release: kept copy recorded accepted, released_by Richard",
               (s1["accepted"]["#14"]["message_sha256"], s1["accepted"]["#14"]["released_by"]), (hB, "Richard"))
        expect("release: hold cleared, conflict resolved", ("#14" in s1["held"], s1["conflicts"]["#14"]["resolved"]), (False, True))
        expect("after release: kept copy -> ACCEPTED", check(mB, {"#14": hA}, s1, t0 + 60)["status"], ACCEPTED)
        expect("after release: refused copy -> REFUSED (even if its hash is trusted)",
               check(mA, {"#14": hA}, s1, t0 + 61)["status"], REFUSED)
        expect("after release: new third copy -> REFUSED", check(mC, {}, s1, t0 + 62)["status"], REFUSED)
        expect("refused checks add nothing to state", sorted(s1["copies"]["#14"]), sorted([hA, hB]))
        L1 = log_lines(lg1)
        rec1 = json.loads(L1[1])
        expect("decision log: hold + settle lines, timestamp + rule version on the settle",
               (len(L1), rec1.get("timestamp"), rec1.get("rule_version"), rec1.get("task_id")),
               (2, utc_iso(t0 + 50), RULE_VERSION, "#14"))
        expect("verify_log accepts the untouched log", verify_log(lg1)["ok"], True)
        expect("RULE_VERSION is a 7-char hex commit", len(RULE_VERSION) == 7 and all(c in "0123456789abcdef" for c in RULE_VERSION), True)

        lg2 = os.path.join(rdir, "d2.jsonl")
        s2 = conflicted({}, lg2)
        e2 = release(s2, "#14", None, True, t0 + 50, "abcdef0", lg2)
        expect("release --reject-both: decision, no kept, both refused, rule version override",
               (e2["decision"], e2["kept"], e2["refused"], e2["rule_version"]), ("reject_both", None, sorted([hA, hB]), "abcdef0"))
        expect("reject-both: both copies REFUSED, nothing accepted",
               (check(mA, {"#14": hA}, s2, t0 + 60)["status"], check(mB, {"#14": hB}, s2, t0 + 61)["status"], s2["accepted"]),
               (REFUSED, REFUSED, {}))

        def refused(stx, tid, keep, rej, lg):
            snap, n, had = copy.deepcopy(stx), len(log_lines(lg)), os.path.exists(lg)
            try:
                release(stx, tid, keep, rej, t0 + 70, RULE_VERSION, lg)
                return False
            except ReleaseRefused:
                return stx == snap and len(log_lines(lg)) == n and os.path.exists(lg) == had

        expect("second release of the same ID refused, state and log unchanged", refused(s1, "#14", hA, False, lg1), True)
        expect("release after reject-both refused, state and log unchanged", refused(s2, "#14", hA, False, lg2), True)
        expect("release of an ID with no hold refused, state and log unchanged", refused(empty_state(), "#99", hA, False, lg1), True)
        s3 = empty_state()
        check(mA, {}, s3, t0)     # a lone hold, no conflict
        expect("release of a lone hold (no conflict) refused", refused(s3, "#14", hA, False, lg1), True)
        lg4 = os.path.join(rdir, "d4.jsonl")
        s4 = conflicted({}, lg4)
        expect("--keep of a hash that is not a held copy refused", refused(s4, "#14", hC, False, lg4), True)
        expect("neither --keep nor --reject-both refused", refused(s4, "#14", None, False, lg4), True)
        lg7 = os.path.join(rdir, "d7_missing.jsonl")
        expect("release refused when the log has no hold line (and no log file is created)", refused(s4, "#14", hA, False, lg7), True)
        lg5 = os.path.join(rdir, "d5.jsonl")
        s5 = conflicted({}, lg5)
        release(s5, "#14", hA, False, t0 + 50, RULE_VERSION, lg5)
        first_line = log_lines(lg5)[0]
        s6 = empty_state()
        s6["conflicts"]["#15"] = dict(s5["conflicts"]["#14"], task_id="#15", resolved=False)
        append_hold_if_needed(lg5, s6, "#15", t0 + 79, RULE_VERSION)
        release(s6, "#15", None, True, t0 + 80, RULE_VERSION, lg5)
        L5 = log_lines(lg5)
        expect("decision log is append-only: earlier line kept, new lines added, chain verifies",
               (len(L5), L5[0], verify_log(lg5)["ok"]), (4, first_line, True))

        # tamper / reorder / missing hold
        base = open(lg5, "rb").read().split(b"\n")[:-1]
        def vtxt(lines, name):
            pth = os.path.join(rdir, name)
            open(pth, "wb").write(b"\n".join(lines) + (b"\n" if lines else b""))
            return verify_log(pth)
        expect("verify: edited hold line detected", vtxt([base[0].replace(b"#14", b"#41")] + base[1:], "t1")["ok"], False)
        expect("verify: reordered lines detected", vtxt([base[1], base[0]] + base[2:], "t2")["ok"], False)
        expect("verify: removed hold (settle without hold) detected", vtxt(base[1:], "t3")["ok"], False)
        v_miss = vtxt([base[0]] + base[2:], "t4")
        expect("verify: removed settle/middle line breaks the link", v_miss["ok"], False)
        expect("verify: expect-head mismatch detected", verify_log(lg5, expect_head="0" * 64)["ok"], False)
        expect("verify: expect-head match accepted", verify_log(lg5, expect_head=verify_log(lg5)["head"])["ok"], True)

        # downstream (public) read: holds never shown, dense numbering, settled + accepted only
        lg8 = os.path.join(rdir, "d8.jsonl")
        append_accept_line(lg8, "#7", "a" * 64, "c7", t0, RULE_VERSION)
        s8 = conflicted({}, lg8)
        pr, last = public_records(lg8)
        expect("public read before settlement: only the ordinary acceptance, no trace of the hold",
               ([r["type"] for r in pr], last, "hold" in json.dumps(pr) or "#14" in json.dumps(pr)), (["accepted"], 1, False))
        release(s8, "#14", hA, False, t0 + 90, RULE_VERSION, lg8)
        pr2, last2 = public_records(lg8)
        expect("public read after settlement: accepted + the settle record, numbered 1,2 (no gap)",
               ([(r["n"], r["type"]) for r in pr2], last2), ([(1, "accepted"), (2, "settled")], 2))
        expect("public settle record carries no hold/chain fields",
               set(pr2[1]) & {"hold_sha256", "prev", "seq", "recommended", "flag", "needs_decision"}, set())
        expect("public read --after 1 returns only n > 1", [r["n"] for r in public_records(lg8, 1)[0]], [2])
        tampered = os.path.join(rdir, "d8t.jsonl")
        raw8 = open(lg8, "rb").read().split(b"\n")[:-1]
        open(tampered, "wb").write(b"\n".join([raw8[0], raw8[2], raw8[1]]) + b"\n")
        try:
            public_records(tampered)
            served = True
        except LogIntegrityError:
            served = False
        expect("public read fails closed on a reordered log", served, False)

        # public output of a message in an unresolved conflict == an ordinary not-delivered-yet message
        s_l = empty_state()
        check(mA, {}, s_l, t0)
        pub_lone = public_view(check(mA, {}, s_l, t0 + 2), s_l, t0 + 2, DEFAULT_TIMEOUT)
        s_c = conflicted({"#14": hA}, os.path.join(rdir, "d9.jsonl"))
        pub_conf = public_view(check(mA, {"#14": hA}, s_c, t0 + 2), s_c, t0 + 2, DEFAULT_TIMEOUT)
        expect("public output of a conflicted copy is identical to an ordinary held message", pub_conf, pub_lone)
        expect("public output shows no flag / recommendation / conflict keys",
               set(pub_conf) & (set(CONFLICT_KEYS) | {"conflict_hashes"}), set())
        expect("private status shows the hold and flag",
               (private_status(s_c, "#14")["state"], private_status(s_c, "#14")["flag"], private_status(s_c, "#14")["recommended"]),
               ("HOLD_PENDING_DECISION", FLAG_FOR_RICHARD, hA))
    finally:
        shutil.rmtree(rdir, ignore_errors=True)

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
    ap = argparse.ArgumentParser(description="GBE message hash check (whole message: header line + body).",
                                 epilog="Also: hash_check.py release TASK_ID (--keep SHA256 | --reject-both) --state STATE "
                                        "[--decision-log LOG]  (settle a conflict hold; see 'release -h')")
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
    ap.add_argument("--decision-log", default=None,
                    help="decision log for 'check' (default: STATE + '.decisions.jsonl'); holds and ordinary acceptances are journaled there")
    # Added 2026-12-14 (b): "release" has its own argument parser; see release_main().
    argv_list = sys.argv[1:] if argv is None else list(argv)
    if argv_list and argv_list[0] == "release":
        return release_main(argv_list[1:])
    # Added 2026-12-14 (c): public read feed and private log verification.
    if argv_list and argv_list[0] == "read":
        return read_main(argv_list[1:])
    if argv_list and argv_list[0] == "verify":
        return verify_main(argv_list[1:])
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
    acc_before = copy.deepcopy(state["accepted"])
    res = check(data, ledger, state, now, a.timeout)
    # Added 2026-12-14 (c): journal first (hold line / ordinary acceptance), then save state.
    tid = res.get("task_id")
    if a.state and tid:
        log_path = a.decision_log or (a.state + ".decisions.jsonl")
        try:
            append_hold_if_needed(log_path, state, tid, now, RULE_VERSION)
            new_acc = state["accepted"].get(tid)
            if res["status"] == ACCEPTED and new_acc and new_acc != acc_before.get(tid):
                append_accept_line(log_path, tid, new_acc["message_sha256"], new_acc.get("commit"), now, RULE_VERSION)
        except OSError as e:
            print("ERROR: %s" % e, file=sys.stderr)
            return 3
    save_state(a.state, state)
    # Added 2026-12-14 (c): the printed result is the PUBLIC view; a conflict hold and its flag are
    # not revealed (see public_view and "release status").
    res = public_view(res, state, now, a.timeout)
    res["ledger"] = ledger_path
    res["ledger_trusted"] = trusted
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return EXIT[res["status"]]


if __name__ == "__main__":
    sys.exit(main())
