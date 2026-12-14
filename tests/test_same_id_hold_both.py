#!/usr/bin/env python3
# Usage: python tests/test_same_id_hold_both.py      (exit 0 = PASS, non-zero = FAIL)
"""Rule-five test: same task ID, different payload -> hold BOTH, flag Richard (privately),
hash match is recommend-only, no sender confirmation, nothing pending visible downstream.

Drives tests/hash_check.py through its CLI (subprocess) with a temp ledger, temp state file and
temp decision log; never reads or writes repo data files. Standard library only.

Cases: different TEXT, different COMMIT (identical text). Each is run with both arrival orders
(A then B, B then A) and with no trusted hash / the hash of A / the hash of B in the ledger. After
both copies arrived, both are checked again (inside the settle window) so each copy's own public
output is seen. The flag is read through the PRIVATE view ("release status"), never from the public
check output.

Pass only if ALL hold (per scenario and order unless noted):
  (a) neither copy is ever ACCEPTED (any run), both end HELD, state["accepted"] is empty
  (b) the PRIVATE status view shows the unresolved hold flagged for Richard (FLAGGED_FOR_RICHARD,
      needs_decision "Richard", both hashes), while every PUBLIC output (check results, public read)
      shows nothing pending: no flag, no Richard, no recommendation, no conflict, empty read feed,
      and a conflicted copy's public output equals that of an ordinary not-yet-delivered message
  (c) the private view shows the trusted-hash copy only RECOMMENDED (recommended == that hash,
      recommended_applied false; no recommendation without a trusted hash); nothing is accepted
  (d) no sender confirmation is asked for (no "confirm" anywhere in output, state or log)
  (e) per case: "hash_check.py hash" gives different hashes for the two copies (commit-only
      differences included) and equals SHA-256 of header line + LF + body
  (f) the final observable result (public and private) is identical in both arrival orders
The old behaviour (second copy held while the first stands, one payload accepted outright, a
body-only hash blind to the commit, or a flag leaking into the public output) fails (a)-(e).
The checks assert what hash_check.py actually emits; they are not loosened to fit it.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
HASH_CHECK = os.path.join(HERE, "hash_check.py")
T0 = 1_000_000.0
TASK_ID = "#77"
FLAG = "FLAGGED_FOR_RICHARD"
CONFIRM_RE = re.compile(r"confirm", re.I)
LEAK_RE = re.compile(r"FLAGGED_FOR_RICHARD|needs_decision|richard|recommend|conflict|tiebreak|flag\b", re.I)


def msg(commit, body):
    hdr = "%s | Lenovo -> Claude | %s | task: review | need: findings only" % (TASK_ID, commit)
    return hdr.encode("utf-8") + b"\n" + body


def expected_hash(m):
    """SHA-256 of header line + LF + body (messages here use an LF line ending)."""
    return hashlib.sha256(m).hexdigest()


def run_cli(args, cwd):
    p = subprocess.run([sys.executable, HASH_CHECK] + args, cwd=cwd,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    out, err = p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    try:
        res = json.loads(out) if out.strip() else None
    except ValueError:
        res = None
    return p.returncode, res, out, err


def run_order(ma, mb, trust_hash, order, tmp):
    d = tempfile.mkdtemp(prefix="sc_", dir=tmp)
    files = {"A": os.path.join(d, "A.msg"), "B": os.path.join(d, "B.msg")}
    for k, data in (("A", ma), ("B", mb)):
        with open(files[k], "wb") as fh:
            fh.write(data)
    ledger, state = os.path.join(d, "ledger.json"), os.path.join(d, "state.json")
    log = os.path.join(d, "decisions.jsonl")
    with open(ledger, "w") as fh:
        json.dump({"trusted_hashes": {} if trust_hash is None else {TASK_ID: trust_hash}}, fh)
    runs = []
    # arrival runs, then a re-check of both copies, all inside the 30 s window
    for i, which in enumerate(list(order) + list(order)):
        code, res, out, err = run_cli(
            ["check", files[which], "--ledger", ledger, "--ledger-trust", "disk",
             "--state", state, "--decision-log", log, "--now", str(T0 + i), "--timeout", "30"], d)
        runs.append({"which": which, "code": code, "res": res or {}, "out": out, "err": err,
                     "phase": "arrival" if i < len(order) else "recheck"})
    with open(state) as fh:
        st = json.load(fh)
    pcode, pres, pout, perr = run_cli(["release", "status", TASK_ID, "--state", state], d)
    rcode, rres, rout, rerr = run_cli(["read", "--decision-log", log], d)
    vcode, vres, vout, verr = run_cli(["verify", "--decision-log", log], d)
    return {"runs": runs, "state": st, "private": pres or {}, "read": rres, "read_code": rcode,
            "verify": vres or {}, "verify_code": vcode, "texts": [pout + perr, rout + rerr, vout + verr],
            "log_text": open(log).read() if os.path.exists(log) else "", "dir": d, "files": files}


def lone_public(m, which_elapsed, tmp):
    """Public output of an ordinary lone message (no trusted hash) checked after which_elapsed seconds."""
    d = tempfile.mkdtemp(prefix="lone_", dir=tmp)
    f, led, st = (os.path.join(d, x) for x in ("m.msg", "l.json", "s.json"))
    open(f, "wb").write(m)
    json.dump({"trusted_hashes": {}}, open(led, "w"))
    common = ["--ledger", led, "--ledger-trust", "disk", "--state", st, "--timeout", "30"]
    run_cli(["check", f, "--now", str(T0)] + common, d)
    _, res, _, _ = run_cli(["check", f, "--now", str(T0 + which_elapsed)] + common, d)
    return res


def main():
    results = []

    def rec(label, ok, detail):
        results.append((label, ok))
        print("  [%s] %s -- %s" % ("PASS" if ok else "FAIL", label, detail))

    if not os.path.exists(HASH_CHECK):
        print("FAIL: %s not found" % HASH_CHECK)
        return 2

    cases = [
        ("different text", msg("commit abc123", b"findings: version A\r\nline two\r\n"),
         msg("commit abc123", b"findings: version B (different text)\r\n")),
        ("different commit", msg("commit abc123", b"findings: same text\r\n"),
         msg("commit def456", b"findings: same text\r\n")),
    ]
    with tempfile.TemporaryDirectory(prefix="same_id_hold_both_") as tmp:
        for cname, ma, mb in cases:
            ha, hb = expected_hash(ma), expected_hash(mb)
            name = {ha: "A", hb: "B"}
            msgs = {"A": ma, "B": mb}
            print("\n##### case: %s   (A=%s  B=%s)" % (cname, ha[:12], hb[:12]))
            got = []
            for k, m in (("A", ma), ("B", mb)):
                f = os.path.join(tmp, "h_%s_%s.msg" % (cname.replace(" ", "_"), k))
                with open(f, "wb") as fh:
                    fh.write(m)
                code, _, out, err = run_cli(["hash", f], tmp)
                got.append(out.strip() if code == 0 else "exit %s" % code)
            rec("%s | (e) 'hash' of A and B differ" % cname, got[0] != got[1], "A=%s B=%s" % (got[0][:12], got[1][:12]))
            rec("%s | (e) 'hash' = SHA-256(header line + LF + body)" % cname, got == [ha, hb],
                "expected %s / %s" % (ha[:12], hb[:12]))
            for tname, thash in (("no trusted hash", None), ("trusted = A", ha), ("trusted = B", hb)):
                title = "%s / %s" % (cname, tname)
                print("\n== %s ==" % title)
                finals = {}
                for order in ("AB", "BA"):
                    o = run_order(ma, mb, thash, order, tmp)
                    runs, st, priv = o["runs"], o["state"], o["private"]
                    tag = "%s | order %s" % (title, order)
                    statuses = [(r["which"], r["phase"], r["res"].get("status", "NO_JSON(exit %s)" % r["code"])) for r in runs]
                    print(" order %s: %s" % (order, statuses))
                    rech = {r["which"]: r["res"] for r in runs if r["phase"] == "recheck"}
                    # (a)
                    never_acc = all(s != "ACCEPTED" for _, _, s in statuses)
                    both_held = all(rech.get(k, {}).get("status") == "HELD" for k in "AB")
                    rec("%s | (a) neither ever ACCEPTED, both end HELD, nothing in state['accepted']" % tag,
                        never_acc and both_held and not st.get("accepted"),
                        "statuses=%s accepted_in_state=%s" % (statuses, st.get("accepted")))
                    # (b) private view shows the flag; every public output shows nothing pending
                    priv_ok = (priv.get("state") == "HOLD_PENDING_DECISION" and priv.get("flag") == FLAG
                               and priv.get("needs_decision") == "Richard"
                               and sorted(priv.get("hashes", [])) == sorted([ha, hb]))
                    rec("%s | (b1) private status shows the hold flagged for Richard (both hashes)" % tag, priv_ok,
                        "private=%s" % ({k: priv.get(k) for k in ("state", "flag", "needs_decision")}))
                    public_blobs = [r["out"] + r["err"] for r in runs] + [json.dumps(o["read"])]
                    leaks = [m.group(0) for b in public_blobs for m in LEAK_RE.finditer(b)]
                    public_clean = (not leaks and o["read"] == {"records": [], "last": 0} and o["read_code"] == 0)
                    rec("%s | (b2) public check output and public read show nothing pending" % tag, public_clean,
                        "leaked terms=%s read=%s" % (sorted(set(leaks)) or "none", o["read"]))
                    same_as_lone = True
                    for r in runs:
                        if r["phase"] != "recheck":
                            continue
                        ref = lone_public(msgs[r["which"]], 2, tmp)
                        a_, b_ = dict(r["res"]), dict(ref or {})
                        a_.pop("ledger", None); b_.pop("ledger", None)
                        same_as_lone = same_as_lone and a_ == b_
                    rec("%s | (b3) conflicted copy's public output equals an ordinary not-yet-delivered message" % tag,
                        same_as_lone, "compared with a lone held copy checked at the same elapsed time")
                    # (c) recommend-only, visible privately
                    want = thash
                    c_ok = (priv.get("recommended") == want and priv.get("recommended_applied") is False
                            and not st.get("accepted"))
                    rec("%s | (c) hash match only RECOMMENDED (%s) in the private view, never applied" % (tag, name.get(want, "none")), c_ok,
                        "recommended=%s applied=%s" % (name.get(priv.get("recommended"), priv.get("recommended")),
                                                       priv.get("recommended_applied")))
                    # (d)
                    blob = "\n".join([r["out"] + r["err"] for r in runs] + o["texts"] + [json.dumps(st), o["log_text"]])
                    blob = re.sub(re.escape(tmp) + r"\S*", "", blob)
                    n = len(CONFIRM_RE.findall(blob))
                    rec("%s | (d) no sender confirmation asked" % tag, n == 0, "mentions of 'confirm': %d" % n)
                    # decision log: hold line journaled, chain verifies
                    rec("%s | (g) decision log has exactly one hold line and verifies" % tag,
                        o["verify_code"] == 0 and o["verify"].get("holds") == 1 and o["verify"].get("settles") == 0
                        and o["verify"].get("unresolved") == [TASK_ID],
                        "verify=%s" % {k: o["verify"].get(k) for k in ("ok", "lines", "holds", "settles", "unresolved")})
                    finals[order] = {"public": {k: {kk: vv for kk, vv in v.items() if kk != "ledger"} for k, v in rech.items()},
                                     "private": priv, "held": sorted(st.get("held", {}).get(TASK_ID, {})),
                                     "accepted": st.get("accepted")}
                rec("%s | (f) identical outcome in both arrival orders" % title, finals["AB"] == finals["BA"],
                    "AB=%s BA=%s" % ({k: v.get("status") for k, v in finals["AB"]["public"].items()},
                                     {k: v.get("status") for k, v in finals["BA"]["public"].items()})
                    if finals["AB"] == finals["BA"] else "AB=%s BA=%s" % (finals["AB"], finals["BA"]))

    failed = [label for label, ok in results if not ok]
    print("\n==== SUMMARY: %d checks, %d passed, %d failed ====" % (len(results), len(results) - len(failed), len(failed)))
    if failed:
        print("RESULT: FAIL")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
