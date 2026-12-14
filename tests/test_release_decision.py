#!/usr/bin/env python3
# Usage: python tests/test_release_decision.py      (exit 0 = PASS, non-zero = FAIL)
"""Tests for the 'release' command, the hash-linked decision log and the visibility contract.

Everything runs through the hash_check.py CLI (subprocess) in temp dirs; no repo data file is touched.
Standard library only. Covers:
  * release --keep (chosen winner accepted, others permanently refused), release --reject-both
  * refusals (second release, no hold, unknown hash, lone hold, bad usage, broken log) that leave
    state and log byte-for-byte unchanged and exit non-zero
  * log entry: timestamp, rule version (default and override), hold<->settle hash link, append-only
  * a refused copy stays refused on later checks (even if its hash is trusted; new copies too)
  * downstream read: no trace of a pending hold, only the settle record after settlement
  * verify catches a tampered, reordered or hold-less log; read fails closed on it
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
TID = "#77"
ISO_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


def msg(tid, commit, body):
    return ("%s | Lenovo -> Claude | %s | task: review | need: findings only" % (tid, commit)).encode() + b"\n" + body


MA = msg(TID, "commit abc123", b"findings: version A\r\n")
MB = msg(TID, "commit abc123", b"findings: version B (different text)\r\n")
MC = msg(TID, "commit abc123", b"findings: version C (a late third copy)\r\n")
HA, HB, HC = (hashlib.sha256(m).hexdigest() for m in (MA, MB, MC))


def cli(args, cwd=None):
    p = subprocess.run([sys.executable, HASH_CHECK] + args, cwd=cwd, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=60)
    out = p.stdout.decode("utf-8", "replace")
    try:
        js = json.loads(out) if out.strip() else None
    except ValueError:
        js = None
    return p.returncode, js, out, p.stderr.decode("utf-8", "replace")


class Env:
    def __init__(self, tmp, trusted=None):
        self.d = tempfile.mkdtemp(prefix="rel_", dir=tmp)
        self.state = os.path.join(self.d, "state.json")
        self.log = os.path.join(self.d, "state.json.decisions.jsonl")     # the default log path
        self.ledger = os.path.join(self.d, "ledger.json")
        json.dump({"trusted_hashes": trusted or {}}, open(self.ledger, "w"))
        self.n = 0

    def msgfile(self, data):
        p = os.path.join(self.d, "m_%d.msg" % self.n)
        self.n += 1
        open(p, "wb").write(data)
        return p

    def check(self, data, now, timeout=30, ledger=None):
        return cli(["check", self.msgfile(data), "--ledger", ledger or self.ledger, "--ledger-trust", "disk",
                    "--state", self.state, "--now", str(now), "--timeout", str(timeout)])

    def conflict(self):
        self.check(MA, T0)
        self.check(MB, T0 + 1)

    def release(self, *args, now=T0 + 50):
        return cli(["release", TID, "--state", self.state, "--now", str(now)] + list(args))

    def snapshot(self):
        f = lambda p: open(p, "rb").read() if os.path.exists(p) else None
        return f(self.state), f(self.log)

    def log_lines(self):
        return open(self.log, "rb").read().split(b"\n")[:-1] if os.path.exists(self.log) else []


def main():
    results = []

    def rec(label, ok, detail=""):
        results.append((label, ok))
        print("  [%s] %s%s" % ("PASS" if ok else "FAIL", label, (" -- " + str(detail)) if detail != "" else ""))

    if not os.path.exists(HASH_CHECK):
        print("FAIL: %s not found" % HASH_CHECK)
        return 2
    with tempfile.TemporaryDirectory(prefix="release_decision_") as tmp:
        print("\n== release --keep A (A is the trusted/recommended copy) ==")
        e = Env(tmp, {TID: HA})
        e.conflict()
        c, r, out, err = cli(["read", "--decision-log", e.log])
        rec("downstream read BEFORE settlement shows no trace of the hold",
            c == 0 and r == {"records": [], "last": 0} and TID not in out and HA not in out and "hold" not in out.lower(), out.strip()[:120])
        c, pr, _, _ = cli(["release", "status", TID, "--state", e.state])
        rec("private status shows the hold before settlement", pr and pr["state"] == "HOLD_PENDING_DECISION" and pr["flag"] == "FLAGGED_FOR_RICHARD")
        c, r, out, err = e.release("--keep", HA)
        entry = (r or {}).get("entry", {})
        rec("release --keep exits 0 and reports keep/kept/refused",
            c == 0 and entry.get("decision") == "keep" and entry.get("kept") == HA and entry.get("refused") == [HB], (c, err.strip()))
        lines = e.log_lines()
        hold_sha = hashlib.sha256(lines[0]).hexdigest() if lines else None
        settle = json.loads(lines[1]) if len(lines) > 1 else {}
        rec("log holds the hold line then the settle line, in order", len(lines) == 2 and json.loads(lines[0]).get("type") == "hold" and settle.get("type") == "settle")
        rec("settle line carries the sha256 of the exact hold line and chains to it", settle.get("hold_sha256") == hold_sha and settle.get("prev") == hold_sha)
        rec("log entry has timestamp (ISO UTC) and rule version d0a2391 by default",
            bool(ISO_RE.match(settle.get("timestamp", ""))) and settle.get("rule_version") == "d0a2391" and settle.get("task_id") == TID
            and settle.get("kept") == HA and settle.get("refused") == [HB], {k: settle.get(k) for k in ("timestamp", "rule_version")})
        c, v, _, _ = cli(["verify", "--decision-log", e.log])
        rec("verify accepts the untouched log", c == 0 and v["ok"] and v["holds"] == 1 and v["settles"] == 1 and v["unresolved"] == [])
        c, a_, _, _ = e.check(MA, T0 + 60)
        rec("kept copy later checks ACCEPTED (exit 0)", c == 0 and a_["status"] == "ACCEPTED", (c, a_ and a_["status"]))
        c, b_, _, _ = e.check(MB, T0 + 61)
        rec("refused copy later checks REFUSED (exit 2), never accepted", c == 2 and b_["status"] == "REFUSED", (c, b_ and b_["status"]))
        other = os.path.join(e.d, "ledger_trust_b.json")
        json.dump({"trusted_hashes": {TID: HB}}, open(other, "w"))
        c, b2, _, _ = e.check(MB, T0 + 63, ledger=other)
        rec("refused copy stays REFUSED even when its hash becomes trusted", c == 2 and b2["status"] == "REFUSED", (c, b2 and b2["status"]))
        c, c_, _, _ = e.check(MC, T0 + 64)
        rec("a late third copy of the settled ID is REFUSED", c == 2 and c_["status"] == "REFUSED", (c, c_ and c_["status"]))
        c, r, out, err = cli(["read", "--decision-log", e.log])
        recs = (r or {}).get("records", [])
        rec("downstream read AFTER settlement shows only the settle record",
            c == 0 and len(recs) == 1 and recs[0]["type"] == "settled" and recs[0]["n"] == 1 and recs[0]["kept"] == HA
            and not ({"hold_sha256", "prev", "seq", "recommended", "flag", "needs_decision"} & set(recs[0])), out.strip()[:160])
        c, r2, _, _ = cli(["read", "--decision-log", e.log, "--after", "1"])
        rec("read --after 1 returns nothing newer", c == 0 and r2["records"] == [] and r2["last"] == 1)
        c, pr, _, _ = cli(["release", "status", "--all", "--state", e.state])
        rec("private status --all shows the settled decision", c == 0 and pr["tasks"][0]["state"] == "SETTLED")

        print("\n== append-only: a second ID's hold and settle are appended after the first ==")
        before = e.log_lines()
        e2 = Env(tmp)
        m88a, m88b = msg("#88", "commit 1", b"x\n"), msg("#88", "commit 1", b"y\n")
        for m in (m88a, m88b):
            cli(["check", e2.msgfile(m), "--ledger", e2.ledger, "--ledger-trust", "disk", "--state", e2.state,
                 "--decision-log", e.log, "--now", str(T0 + 100), "--timeout", "30"])
        c, r, _, err = cli(["release", "#88", "--reject-both", "--state", e2.state, "--decision-log", e.log, "--now", str(T0 + 105)])
        after = e.log_lines()
        c2, v2, _, _ = cli(["verify", "--decision-log", e.log])
        rec("shared log: earlier lines unchanged, hold + settle for #88 appended, chain still verifies",
            c == 0 and after[:len(before)] == before and len(after) == len(before) + 2 and c2 == 0 and v2["ok"], (c, len(before), len(after), err.strip()[:80]))
        c, _, _, err = cli(["release", "#88", "--reject-both", "--state", e.state, "--decision-log", e.log, "--now", str(T0 + 106)])
        rec("release for an ID with no hold in THIS state is refused, shared log untouched", c == 4 and e.log_lines() == after, (c, err.strip()[:100]))

        print("\n== release --reject-both ==")
        e = Env(tmp)
        e.conflict()
        c, r, out, err = e.release("--reject-both", "--rule-version", "abcdef0")
        entry = (r or {}).get("entry", {})
        rec("release --reject-both exits 0, nothing kept, both refused, rule-version override recorded",
            c == 0 and entry.get("kept") is None and sorted(entry.get("refused", [])) == sorted([HA, HB]) and entry.get("rule_version") == "abcdef0", (c, err.strip()))
        ca, ra, _, _ = e.check(MA, T0 + 60)
        cb, rb, _, _ = e.check(MB, T0 + 61)
        st = json.load(open(e.state))
        rec("both copies REFUSED afterwards, nothing accepted", ca == 2 and cb == 2 and ra["status"] == rb["status"] == "REFUSED" and not st["accepted"])
        c, r, out, _ = cli(["read", "--decision-log", e.log])
        rec("public read after reject-both: one settle record, decision reject_both", c == 0 and [x["decision"] for x in r["records"]] == ["reject_both"])
        c, bad, _, _ = e.release("--reject-both", "--rule-version", "XYZ")
        rec("a malformed --rule-version is rejected (non-zero)", c != 0)

        print("\n== refusals leave state and log byte-for-byte unchanged ==")
        snap = e.snapshot()
        c, _, _, err = e.release("--keep", HA)
        rec("second release of the same ID refused (exit 4, clear message)", c == 4 and "already settled" in err and e.snapshot() == snap, err.strip()[:100])
        c, _, _, err = e.release("--reject-both")
        rec("reject-both after a decision also refused", c == 4 and e.snapshot() == snap)

        e = Env(tmp)
        snap = e.snapshot()
        c, _, _, err = e.release("--keep", HA)
        rec("release of an ID with no hold refused (exit 4), no state or log file created", c == 4 and "no conflict hold" in err
            and e.snapshot() == (None, None) == snap, err.strip()[:100])
        e.check(MA, T0)
        snap = e.snapshot()
        c, _, _, err = e.release("--keep", HA)
        rec("release of a lone hold (no conflict) refused, unchanged", c == 4 and e.snapshot() == snap, err.strip()[:100])

        e = Env(tmp)
        e.conflict()
        snap = e.snapshot()
        c, _, _, err = e.release("--keep", HC)
        rec("--keep of a hash that is not a held copy refused, unchanged", c == 4 and "not one of the held copies" in err and e.snapshot() == snap, err.strip()[:100])
        c, _, _, err = cli(["release", TID, "--state", e.state])
        rec("neither --keep nor --reject-both: non-zero exit, unchanged", c != 0 and e.snapshot() == snap)
        c, _, _, err = e.release("--keep", HA, "--reject-both")
        rec("both --keep and --reject-both: non-zero exit, unchanged", c != 0 and e.snapshot() == snap)
        os.remove(e.log)
        snap2 = e.snapshot()
        c, _, _, err = e.release("--keep", HA)
        rec("release refused when the log has no hold line (a settle cannot exist without its hold); log not created",
            c == 4 and "without its hold" in err and e.snapshot() == snap2 and not os.path.exists(e.log), err.strip()[:100])

        print("\n== verify catches tampering; read fails closed ==")
        def broken(label, mutate, expect_text):
            e_ = Env(tmp)
            e_.conflict()
            e_.release("--keep", HA)
            lines = e_.log_lines()
            open(e_.log, "wb").write(b"\n".join(mutate(lines)) + b"\n")
            c, v, out, _ = cli(["verify", "--decision-log", e_.log])
            ok_v = c == 5 and v is not None and not v["ok"] and any(expect_text in p for p in v["problems"])
            cr, rr, rout, rerr = cli(["read", "--decision-log", e_.log])
            ok_r = cr == 5 and rr is None and "records" not in rout
            rec("verify: %s detected (exit 5); read serves nothing (exit 5)" % label, ok_v and ok_r, (c, v and v["problems"][:1]))
        broken("edited hold line", lambda L: [L[0].replace(b"abc123", b"abc124").replace(HA.encode(), HC.encode())] + L[1:], "broken link")
        broken("reordered lines", lambda L: [L[1], L[0]], "broken link")
        broken("missing hold (settle alone)", lambda L: L[1:], "missing hold")
        broken("edited settle decision (middle edit)", lambda L: [L[0], L[1].replace(b'"keep"', b'"reject_both"'), L[1]], "broken link")
        e_ = Env(tmp)
        e_.conflict()
        e_.release("--keep", HA)
        head = cli(["verify", "--decision-log", e_.log])[1]["head"]
        lines = e_.log_lines()
        open(e_.log, "wb").write(b"\n".join(lines[:-1]) + b"\n")
        c, v, _, _ = cli(["verify", "--decision-log", e_.log, "--expect-head", head])
        rec("verify --expect-head: truncated tail detected (exit 5)", c == 5 and not v["ok"])
        e_ = Env(tmp)
        e_.conflict()
        lines = e_.log_lines()
        open(e_.log, "wb").write(lines[0].replace(HA.encode(), HC.encode()) + b"\n" + lines[0] + b"\n")
        snap = e_.snapshot()
        c, _, _, err = e_.release("--keep", HA)
        rec("release refuses to settle on a log that fails verification, unchanged", c == 4 and e_.snapshot() == snap, err.strip()[:100])

        print("\n== downstream feed: ordinary acceptances and settlements only, dense numbering ==")
        e = Env(tmp, {"#12": hashlib.sha256(msg("#12", "commit z", b"ok\n")).hexdigest()})
        e.check(msg("#12", "commit z", b"ok\n"), T0, timeout=0)       # --timeout 0: accepted at once, journaled
        e.conflict()
        c, r, out, _ = cli(["read", "--decision-log", e.log])
        rec("read with a pending hold: only the ordinary acceptance, n=1, nothing about the hold",
            c == 0 and [(x["n"], x["type"], x["task_id"]) for x in r["records"]] == [(1, "accepted", "#12")] and r["last"] == 1 and TID not in out, out.strip()[:140])
        e.release("--keep", HB)
        c, r, out, _ = cli(["read", "--decision-log", e.log])
        rec("after settlement: accepted then settled, numbers 1 and 2 (no gap)",
            c == 0 and [(x["n"], x["type"]) for x in r["records"]] == [(1, "accepted"), (2, "settled")], out.strip()[:140])

    failed = [l for l, ok in results if not ok]
    print("\n==== SUMMARY: %d checks, %d passed, %d failed ====" % (len(results), len(results) - len(failed), len(failed)))
    print("RESULT: %s" % ("FAIL" if failed else "PASS"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
