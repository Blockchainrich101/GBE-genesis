#!/usr/bin/env python3
# Usage: python tests/test_same_id_hold_both.py      (exit 0 = PASS, non-zero = FAIL)
"""Rule-five test: same task ID, different payload -> hold BOTH, flag Richard,
hash match decides, no sender confirmation.

Drives tests/hash_check.py through its CLI (subprocess) with a temp ledger and
temp state file; never reads or writes repo data files. Standard library only.

Two cases (different TEXT, different COMMIT) x two arrival orders (A then B,
B then A) x trusted-hash situations (none / hash of A / hash of B). A scenario is
a case+trust combination and both its arrival orders are run.

Checks per scenario:
  (a) neither payload is ACCEPTED, both end HELD, nothing in state["accepted"]
  (b) an explicit flag/record that Richard (a human) must decide for that ID
  (c) hash match reported as tiebreaker/recommended winner (when a trusted hash
      exists) and the per-payload outcome is identical in both arrival orders
  (d) nothing asks the sender to confirm
The old behaviour (second copy held/flagged while the first stands, or a payload
accepted outright) fails (a). The checks look at what hash_check.py actually
emits (CLI JSON, stderr, state file); they are not loosened to fit the code.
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

FLAG_RE = re.compile(r"richard|human|needs?[_ -]?decision|decision|escalat", re.I)
TIE_RE = re.compile(r"tie[_ -]?break|recommend|winner", re.I)
CONFIRM_RE = re.compile(r"confirm", re.I)


def msg(commit, body):
    hdr = "%s | Lenovo -> Claude | %s | task: review | need: findings only" % (TASK_ID, commit)
    return hdr.encode("utf-8") + b"\n" + body


def sha(body):
    return hashlib.sha256(body).hexdigest()


def run_cli(args, cwd):
    p = subprocess.run([sys.executable, HASH_CHECK] + args, cwd=cwd,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    out, err = p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    try:
        res = json.loads(out) if out.strip() else None
    except ValueError:
        res = None
    return p.returncode, res, out, err


def walk(obj, key=None):
    """Yield (key, value) for every dict entry and (None, value) for list items."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k, v
            for x in walk(v, k):
                yield x
    elif isinstance(obj, list):
        for v in obj:
            yield None, v
            for x in walk(v, key):
                yield x


def records(obj, rx):
    """Subtrees (as text) whose key or string value matches rx."""
    found = []
    for k, v in walk(obj):
        if k is not None and rx.search(str(k)):
            found.append("%s=%s" % (k, json.dumps(v)))
        elif isinstance(v, str) and rx.search(v):
            found.append("%s=%s" % (k, v))
    return found


def run_scenario(name, msg_a, msg_b, trust_body, order, tmp):
    """Run one arrival order. Returns dict of observations."""
    d = tempfile.mkdtemp(prefix="sc_", dir=tmp)
    fa, fb = os.path.join(d, "A.msg"), os.path.join(d, "B.msg")
    for path, data in ((fa, msg_a), (fb, msg_b)):
        with open(path, "wb") as fh:
            fh.write(data)
    ledger, state = os.path.join(d, "ledger.json"), os.path.join(d, "state.json")
    trusted = {} if trust_body is None else {TASK_ID: sha(trust_body)}
    with open(ledger, "w") as fh:
        json.dump({"trusted_hashes": trusted}, fh)
    files = {"A": fa, "B": fb}
    obs = {"runs": [], "stderr": ""}
    for i, which in enumerate(order):
        code, res, out, err = run_cli(
            ["check", files[which], "--ledger", ledger, "--ledger-trust", "disk",
             "--state", state, "--now", str(T0 + i), "--timeout", "30"], d)
        obs["runs"].append({"which": which, "code": code, "res": res, "out": out})
        obs["stderr"] += err
    with open(state) as fh:
        obs["state"] = json.load(fh)
    return obs


def evaluate(obs, hashes, trusted_hash):
    """Return dict of check name -> (ok, detail) for one arrival order."""
    runs = obs["runs"]
    out = {}
    statuses = {r["which"]: (r["res"] or {}).get("status", "NO_JSON(exit %s)" % r["code"]) for r in runs}
    accepted_state = obs["state"].get("accepted", {})
    held_state = obs["state"].get("held", {}).get(TASK_ID, {})
    held_hashes = set(held_state)
    both_held_status = all(s == "HELD" for s in statuses.values())
    # (a) neither accepted, both held
    a_ok = both_held_status and not accepted_state
    out["a"] = (a_ok, "statuses=%s accepted_in_state=%s" % (statuses, bool(accepted_state)))
    # evidence for (b)/(c)/(d): what the second message's run and the state say, minus
    # fields that merely echo inputs.
    last = dict(runs[-1]["res"] or {})
    for k in ("ledger", "payload_sha256", "trusted_sha256", "task_id", "status", "reason", "last_accepted", "ledger_trusted"):
        last.pop(k, None)
    state_extra = {k: v for k, v in obs["state"].items() if k not in ("held", "accepted", "expired")}
    evidence = {"result_extra": last, "state_extra": state_extra}
    # include a flag a future version might put inside held/ or the reason text
    reasons = [(r["res"] or {}).get("reason", "") for r in runs]
    flag_recs = records(evidence, FLAG_RE) + [x for x in reasons if FLAG_RE.search(x)]
    out["b"] = (bool(flag_recs), "flag records: %s" % (flag_recs or "none (no Richard/human-decision flag emitted)"))
    tie_recs = records(evidence, TIE_RE) + [x for x in reasons if TIE_RE.search(x)]
    if trusted_hash:
        tie_ok = any(trusted_hash in t for t in tie_recs)
        out["c_tie"] = (tie_ok, "tiebreaker/winner records naming trusted hash: %s" % (tie_recs or "none"))
    else:
        out["c_tie"] = (True, "no trusted hash: nothing to break the tie with (n/a)")
    # (d) no sender confirmation anywhere in what the tool said
    blob = "\n".join([obs["stderr"]] + [r["out"] for r in runs] + [json.dumps(obs["state"])])
    blob = re.sub(re.escape(tempfile.gettempdir()) + r"\S*", "", blob)
    conf = CONFIRM_RE.findall(blob)
    out["d"] = (not conf, "mentions of 'confirm': %d" % len(conf))
    out["_statuses"] = (True, statuses)
    return out


def main():
    results = []   # (label, ok, detail)

    def rec(label, ok, detail):
        results.append((label, ok))
        print("  [%s] %s -- %s" % ("PASS" if ok else "FAIL", label, detail))

    text_a = msg("commit abc123", b"findings: version A\r\nline two\r\n")
    text_b = msg("commit abc123", b"findings: version B (different text)\r\n")
    cm_a = msg("commit abc123", b"findings: same text\r\n")
    cm_b = msg("commit def456", b"findings: same text\r\n")

    def body(m):
        return m.split(b"\n", 1)[1]

    cases = [
        ("different text", text_a, text_b),
        ("different commit", cm_a, cm_b),
    ]
    if not os.path.exists(HASH_CHECK):
        print("FAIL: %s not found" % HASH_CHECK)
        return 2
    with tempfile.TemporaryDirectory(prefix="same_id_hold_both_") as tmp:
        for cname, ma, mb in cases:
            ha, hb = sha(body(ma)), sha(body(mb))
            trusts = [("no trusted hash", None), ("trusted = A's payload hash", body(ma))]
            if ha != hb:
                trusts.append(("trusted = B's payload hash", body(mb)))
            for tname, tbody in trusts:
                title = "case '%s' / %s" % (cname, tname)
                print("\n== %s ==" % title)
                if ha == hb:
                    print("  note: payload bytes are identical, so both messages have the same payload hash %s; "
                          "only the header commit differs" % ha[:12])
                trusted_hash = sha(tbody) if tbody is not None else None
                per_order = {}
                for order in ("AB", "BA"):
                    obs = run_scenario(cname, ma, mb, tbody, order, tmp)
                    per_order[order] = evaluate(obs, (ha, hb), trusted_hash)
                    print(" order %s arrival: statuses=%s" % (order, per_order[order]["_statuses"][1]))
                    for key, label in (("a", "(a) neither accepted, both held"),
                                       ("b", "(b) flagged for Richard's decision"),
                                       ("c_tie", "(c1) hash match reported as tiebreaker/winner"),
                                       ("d", "(d) no sender confirmation asked")):
                        ok, detail = per_order[order][key]
                        rec("%s | %s | order %s" % (title, label, order), ok, detail)
                s_ab, s_ba = per_order["AB"]["_statuses"][1], per_order["BA"]["_statuses"][1]
                rec("%s | (c2) same per-payload outcome in both arrival orders" % title,
                    s_ab == s_ba, "A,B order: %s ; B,A order: %s" % (s_ab, s_ba))

    failed = [label for label, ok in results if not ok]
    print("\n==== SUMMARY: %d checks, %d passed, %d failed ====" % (len(results), len(results) - len(failed), len(failed)))
    if failed:
        print("RESULT: FAIL")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
