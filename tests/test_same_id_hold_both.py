#!/usr/bin/env python3
# Usage: python tests/test_same_id_hold_both.py      (exit 0 = PASS, non-zero = FAIL)
"""Rule-five test: same task ID, different payload -> hold BOTH, flag Richard,
hash match is recommend-only, no sender confirmation.

Drives tests/hash_check.py through its CLI (subprocess) with a temp ledger and
temp state file; never reads or writes repo data files. Standard library only.

Cases: different TEXT, different COMMIT (identical text). Each is run with both
arrival orders (A then B, B then A) and with no trusted hash / the hash of A /
the hash of B in the ledger. After both copies arrived, both are checked again
(inside the settle window) so each copy's own result is seen.

Pass only if ALL hold (per scenario and order unless noted):
  (a) neither copy is ever ACCEPTED (any run), both end HELD, state["accepted"] is empty
  (b) both copies are flagged: result flag == FLAGGED_FOR_RICHARD and
      needs_decision == "Richard", and state["conflicts"][ID] says the same and lists both hashes
  (c) the copy whose hash matches the trusted hash is only RECOMMENDED: recommended == that
      hash, recommended_applied is false, this_copy_recommended is true for that copy only
      (no recommendation when no trusted hash)
  (d) no sender confirmation is asked for (no "confirm" anywhere in the tool's output/state)
  (e) per case: "hash_check.py hash" gives different hashes for the two copies (commit-only
      differences included) and equals SHA-256 of header line + LF + body
  (f) the final observable result is identical in both arrival orders
The old behaviour (second copy held while the first stands, or one payload accepted
outright, or a body-only hash that cannot see a commit change) fails (a), (b), (c) or (e).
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
    with open(ledger, "w") as fh:
        json.dump({"trusted_hashes": {} if trust_hash is None else {TASK_ID: trust_hash}}, fh)
    runs = []
    # arrival runs, then a re-check of both copies, all inside the 30 s window
    for i, which in enumerate(list(order) + list(order)):
        code, res, out, err = run_cli(
            ["check", files[which], "--ledger", ledger, "--ledger-trust", "disk",
             "--state", state, "--now", str(T0 + i), "--timeout", "30"], d)
        runs.append({"which": which, "code": code, "res": res or {}, "out": out, "err": err,
                     "phase": "arrival" if i < len(order) else "recheck"})
    with open(state) as fh:
        st = json.load(fh)
    return runs, st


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
            print("\n##### case: %s   (A=%s  B=%s)" % (cname, ha[:12], hb[:12]))
            # (e) hash command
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
                    runs, st = run_order(ma, mb, thash, order, tmp)
                    tag = "%s | order %s" % (title, order)
                    statuses = [(r["which"], r["phase"], r["res"].get("status", "NO_JSON(exit %s)" % r["code"])) for r in runs]
                    print(" order %s: %s" % (order, statuses))
                    rech = {r["which"]: r["res"] for r in runs if r["phase"] == "recheck"}
                    conf = st.get("conflicts", {}).get(TASK_ID, {})
                    # (a)
                    never_acc = all(s != "ACCEPTED" for _, _, s in statuses)
                    both_held = all(rech.get(k, {}).get("status") == "HELD" for k in "AB")
                    rec("%s | (a) neither ever ACCEPTED, both end HELD, nothing in state['accepted']" % tag,
                        never_acc and both_held and not st.get("accepted"),
                        "statuses=%s accepted_in_state=%s" % (statuses, st.get("accepted")))
                    # (b)
                    flagged = all(rech.get(k, {}).get("flag") == FLAG and rech.get(k, {}).get("needs_decision") == "Richard"
                                  for k in "AB")
                    state_flag = (conf.get("flag") == FLAG and conf.get("needs_decision") == "Richard"
                                  and sorted(conf.get("hashes", [])) == sorted([ha, hb]))
                    rec("%s | (b) both copies flagged for Richard in output and state" % tag, flagged and state_flag,
                        "output flags=%s state conflict=%s" % ({k: rech.get(k, {}).get("flag") for k in "AB"},
                                                                {k: conf.get(k) for k in ("flag", "needs_decision")} or None))
                    # (c)
                    want = thash
                    c_ok = (conf.get("recommended") == want and conf.get("recommended_applied") is False
                            and all(rech.get(k, {}).get("recommended") == want
                                    and rech.get(k, {}).get("recommended_applied") is False for k in "AB")
                            and all(rech.get(k, {}).get("this_copy_recommended") is (want == h)
                                    for k, h in (("A", ha), ("B", hb))))
                    rec("%s | (c) hash match only RECOMMENDED (%s), never applied" % (tag, name.get(want, "none")), c_ok,
                        "recommended=%s applied=%s per-copy=%s" % (
                            name.get(conf.get("recommended"), conf.get("recommended")), conf.get("recommended_applied"),
                            {k: rech.get(k, {}).get("this_copy_recommended") for k in "AB"}))
                    # (d)
                    blob = "\n".join([r["out"] + r["err"] for r in runs] + [json.dumps(st)])
                    blob = re.sub(re.escape(tmp) + r"\S*", "", blob)
                    n = len(CONFIRM_RE.findall(blob))
                    rec("%s | (d) no sender confirmation asked" % tag, n == 0, "mentions of 'confirm': %d" % n)
                    finals[order] = {"statuses": {k: rech.get(k, {}).get("status") for k in "AB"},
                                     "flags": {k: rech.get(k, {}).get("flag") for k in "AB"},
                                     "conflict": conf, "held": sorted(st.get("held", {}).get(TASK_ID, {})),
                                     "accepted": st.get("accepted")}
                rec("%s | (f) identical outcome in both arrival orders" % title, finals["AB"] == finals["BA"],
                    "AB=%s BA=%s" % (finals["AB"]["statuses"], finals["BA"]["statuses"])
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
