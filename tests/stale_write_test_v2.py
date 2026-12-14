#!/usr/bin/env python3
"""
GBE stale-write refusal test v2 (compare-and-swap / optimistic concurrency).

Successor to tests/stale_write_test.py (commit 7d84152, kept unchanged as history).
Rule under test: a writer may change the file only if it is still at the version
the writer read. Check + write are one atomic step under an exclusive advisory
lock (fcntl.flock on "<target>.lock"), write = temp file + fsync + os.replace +
directory fsync. If the version moved, the write is REFUSED (reason "version
mismatch") and the file is untouched.

Changes versus v1 (requested by Richard):
  1. ONE log per session. Everything is appended to a single JSON-lines file
     (default tests/stale_write_session_<session_id>.jsonl). No console copy is
     saved; console output is only a one-line-per-run progress display.
  2. New mode "race": writers A and B start with NO forced order. Each reads
     version 1, then blocks on a shared start gate (an exclusive flock held by
     the parent on gate.lock; the children wait on LOCK_SH). When the parent
     releases the gate, the kernel wakes both and each immediately attempts its
     CAS. No sleeps, no parent-sequenced GO. Whoever takes the target lock first
     is ACCEPTED, the other is REFUSED. The spawn order of A and B is random per
     run and logged. The winner is logged per run.
  3. Verbatim content is logged next to hashes: initial content, content read
     back from disk after the winning/B write, after the refused attempt, and
     after the control write (all read from disk, not the expected string).

Modes:
  forced : original scenario (B forced first via pipes, then A, then control C).
  race   : unordered A-vs-B race as described above.

Invariants checked per race run (recorded as booleans, no verdict declared):
  exactly_one_accepted, loser_refused (reason "version mismatch", exit 3),
  final_byte_identical_to_winner, loser_content_absent, no_temp_files_left.

Scope: real separate OS processes, one Linux machine, one local filesystem,
advisory lock only (a process that skips cas_write is not stopped). The script
declares no PASS/FAIL.
"""
import argparse, datetime, fcntl, hashlib, json, os, platform, random, shutil
import subprocess, sys, tempfile
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Chicago")
EXIT_ACCEPTED, EXIT_REFUSED, EXIT_ERROR = 0, 3, 4

INITIAL = b"version: 1\nwriter: setup\ncontent: known starting state for GBE stale-write test\n"
B_CONTENT = "writer: B\ncontent: B compare-and-swap update written first\n"
A_CONTENT = "writer: A\ncontent: A stale update based on the version A read, must not be applied\n"
C_CONTENT = "writer: C\ncontent: C control update based on the current version\n"
CONTENTS = {"A": A_CONTENT, "B": B_CONTENT, "C": C_CONTENT}


def now():
    return datetime.datetime.now(TZ).isoformat(timespec="microseconds")

def sha256(b):
    return hashlib.sha256(b).hexdigest()

def txt(b):
    return b.decode("utf-8", "backslashreplace")

def read_version(data):
    first = data.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
    if not first.startswith("version:"):
        raise ValueError("missing version marker: %r" % first)
    return int(first[len("version:"):].strip())

def expected_bytes(version, writer):
    return ("version: %d\n" % version).encode() + CONTENTS[writer].encode()

def append_log(log_path, record):
    record = dict(record)
    record.setdefault("logged_at", now())
    line = json.dumps(record, sort_keys=True) + "\n"
    fd = os.open(log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)

def probe_lock_nonblocking(lock_path):
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        try:
            fd = os.open(lock_path, os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                res = {"probe_pid": os.getpid(), "result": "acquired (lock was NOT held by anyone else)"}
                fcntl.flock(fd, fcntl.LOCK_UN)
            except BlockingIOError as e:
                res = {"probe_pid": os.getpid(), "result": "blocked (BlockingIOError errno %d: %s)" % (e.errno, e.strerror)}
            os.close(fd)
        except Exception as e:
            res = {"probe_pid": os.getpid(), "result": "probe error: %r" % e}
        os.write(w, json.dumps(res).encode())
        os.close(w)
        os._exit(0)
    os.close(w)
    data = b""
    while True:
        chunk = os.read(r, 4096)
        if not chunk:
            break
        data += chunk
    os.close(r)
    os.waitpid(pid, 0)
    return json.loads(data.decode())

def cas_write(path, claimed, new_version, content, name, a):
    """One atomic compare-and-swap. before/after bytes are read from disk while
    the lock is still held, so they are exactly what this attempt saw/left."""
    lock_path = path + ".lock"
    attempt_started = now()
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        acquired = now()
        try:
            probe_held = probe_lock_nonblocking(lock_path)
            with open(path, "rb") as f:
                before = f.read()
            current = read_version(before)
            if current != claimed:
                refused_at = now()
                outcome, reason = "REFUSED", "version mismatch"
            else:
                new_bytes = ("version: %d\n" % new_version).encode() + content.encode()
                d = os.path.dirname(os.path.abspath(path))
                fd, tmp = tempfile.mkstemp(prefix=".cas-", dir=d)
                try:
                    with os.fdopen(fd, "wb") as tf:
                        tf.write(new_bytes); tf.flush(); os.fsync(tf.fileno())
                    os.replace(tmp, path)
                except BaseException:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                    raise
                dfd = os.open(d, os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
                outcome, reason, refused_at = "ACCEPTED", None, None
            with open(path, "rb") as f:
                after = f.read()   # actual bytes on disk, read under the lock
        finally:
            released = now()
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        os.close(lock_fd)
    probe_after = probe_lock_nonblocking(lock_path)
    rec = {
        "session_id": a.session_id, "run_id": a.run_id, "mode": a.mode, "event": "cas_attempt",
        "entry": a.entry, "writer": name, "pid": os.getpid(), "outcome": outcome,
        "claimed_version": claimed, "current_version_seen_under_lock": current,
        "attempt_started_at": attempt_started, "lock_file": os.path.basename(lock_path),
        "lock_acquired_at": acquired, "lock_released_at": released,
        "sha256_before": sha256(before), "content_before": txt(before),
        "sha256_after": sha256(after), "content_after": txt(after),
        "content_attempted": content,
        "probe_while_lock_held": probe_held, "probe_after_lock_released": probe_after,
    }
    if outcome == "ACCEPTED":
        rec["new_version"] = new_version
    else:
        rec["actual_current_version"] = current
        rec["refused_at"] = refused_at
        rec["reason"] = reason
    append_log(a.log, rec)
    return outcome == "ACCEPTED"

def child(a):
    name = a.name
    try:
        with open(a.file, "rb") as f:
            data = f.read()
        seen = read_version(data)
        t = now()
        append_log(a.log, {"session_id": a.session_id, "run_id": a.run_id, "mode": a.mode, "event": "read",
                           "writer": name, "pid": os.getpid(), "read_version": seen,
                           "sha256_read": sha256(data), "content_read": txt(data), "read_at": t})
        if a.role == "read-wait-cas":      # forced order: parent sends GO
            sys.stdout.write("SIGNAL READ %d\n" % seen); sys.stdout.flush()
            if sys.stdin.readline().strip() != "GO":
                return EXIT_ERROR
        elif a.role == "read-gate-cas":    # unordered race: shared start gate
            sys.stdout.write("SIGNAL READ %d\n" % seen); sys.stdout.flush()
            gfd = os.open(a.gate, os.O_RDWR)
            fcntl.flock(gfd, fcntl.LOCK_SH)    # blocks until parent drops its LOCK_EX
            gate_passed = now()
            os.close(gfd)
            append_log(a.log, {"session_id": a.session_id, "run_id": a.run_id, "mode": a.mode,
                               "event": "gate_passed", "writer": name, "pid": os.getpid(),
                               "gate_passed_at": gate_passed})
        # role read-cas-now: no waiting
        ok = cas_write(a.file, seen, seen + 1, a.content, name, a)
        return EXIT_ACCEPTED if ok else EXIT_REFUSED
    except Exception as e:
        print("%s [%s pid=%d] ERROR: %r" % (now(), name, os.getpid(), e), flush=True)
        return EXIT_ERROR

def spawn(role, path, name, log, session_id, run_id, mode, entry, gate=None):
    cmd = [sys.executable, "-u", os.path.abspath(__file__), "--role", role, "--file", path,
           "--name", name, "--content", CONTENTS[name], "--run-id", run_id, "--entry", str(entry),
           "--log", log, "--session-id", session_id, "--mode", mode]
    if gate:
        cmd += ["--gate", gate]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

def wait_signal(p):
    while True:
        line = p.stdout.readline()
        if line == "":
            return None
        if line.startswith("SIGNAL READ "):
            return int(line.split()[2])

def finish(p):
    out, _ = p.communicate(timeout=60)
    return p.returncode, out

def rd(p):
    with open(p, "rb") as f:
        return f.read()

def temps(work):
    return sorted(n for n in os.listdir(work) if n not in ("target.txt", "target.txt.lock", "gate.lock"))

def new_target(work):
    t = os.path.join(work, "target.txt")
    with open(t, "wb") as f:
        f.write(INITIAL); f.flush(); os.fsync(f.fileno())
    return t

def run_forced(log, session_id, idx):
    run_id = "forced-%03d-%s" % (idx, datetime.datetime.now(TZ).strftime("%H%M%S.%f"))
    work = tempfile.mkdtemp(prefix="gbe-stale-write-")
    append_log(log, {"session_id": session_id, "run_id": run_id, "mode": "forced", "event": "run_start",
                     "parent_pid": os.getpid(), "started_at": now()})
    target = new_target(work)
    initial = rd(target)
    a = spawn("read-wait-cas", target, "A", log, session_id, run_id, "forced", 2)
    b = spawn("read-wait-cas", target, "B", log, session_id, run_id, "forced", 1)
    a_seen = wait_signal(a); b_seen = wait_signal(b)
    b.stdin.write("GO\n"); b.stdin.flush()
    b_exit, _ = finish(b)
    after_b = rd(target)
    a.stdin.write("GO\n"); a.stdin.flush()
    a_exit, _ = finish(a)
    after_a = rd(target)
    left_a = temps(work)
    c = spawn("read-cas-now", target, "C", log, session_id, run_id, "forced", "control")
    c_exit, _ = finish(c)
    final = rd(target)
    left_c = temps(work)
    append_log(log, {
        "session_id": session_id, "run_id": run_id, "mode": "forced", "event": "run_end",
        "pids": {"parent": os.getpid(), "A": a.pid, "B": b.pid, "C": c.pid},
        "A_read_version": a_seen, "B_read_version": b_seen,
        "B_exit_code": b_exit, "A_exit_code": a_exit, "C_exit_code": c_exit,
        "sha256_initial": sha256(initial), "content_initial": txt(initial),
        "sha256_after_B": sha256(after_b), "content_after_B_read_back_from_disk": txt(after_b),
        "sha256_after_A_attempt": sha256(after_a), "content_after_A_attempt_read_back_from_disk": txt(after_a),
        "sha256_after_C": sha256(final), "content_after_C_read_back_from_disk": txt(final),
        "after_B_byte_identical_to_expected_B": after_b == expected_bytes(2, "B"),
        "after_A_byte_identical_to_after_B": after_a == after_b,
        "A_content_present_after_A": A_CONTENT.encode() in after_a,
        "after_C_byte_identical_to_expected_C": final == expected_bytes(3, "C"),
        "temp_files_left_after_A": left_a, "temp_files_left_after_C": left_c, "ended_at": now()})
    shutil.rmtree(work, ignore_errors=True)
    print("%s %s B_exit=%s A_exit=%s C_exit=%s" % (now(), run_id, b_exit, a_exit, c_exit), flush=True)
    return {"A_exit": a_exit, "B_exit": b_exit, "C_exit": c_exit}

def run_race(log, session_id, idx):
    run_id = "race-%03d-%s" % (idx, datetime.datetime.now(TZ).strftime("%H%M%S.%f"))
    work = tempfile.mkdtemp(prefix="gbe-stale-write-")
    append_log(log, {"session_id": session_id, "run_id": run_id, "mode": "race", "event": "run_start",
                     "parent_pid": os.getpid(), "started_at": now()})
    target = new_target(work)
    initial = rd(target)
    gate = os.path.join(work, "gate.lock")
    gfd = os.open(gate, os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(gfd, fcntl.LOCK_EX)          # gate closed
    order = ["A", "B"]
    random.shuffle(order)                    # spawn order only; recorded
    procs = {}
    for n in order:
        procs[n] = spawn("read-gate-cas", target, n, log, session_id, run_id, "race", "race", gate=gate)
    seen = {n: wait_signal(procs[n]) for n in order}   # both have read version 1
    gate_release = now()
    fcntl.flock(gfd, fcntl.LOCK_UN)          # gate opens: both wake at once
    os.close(gfd)
    exits = {n: finish(procs[n])[0] for n in order}
    final = rd(target)
    left = temps(work)
    accepted = [n for n in ("A", "B") if exits[n] == EXIT_ACCEPTED]
    refused = [n for n in ("A", "B") if exits[n] == EXIT_REFUSED]
    winner = accepted[0] if len(accepted) == 1 else None
    loser = refused[0] if len(refused) == 1 else None
    inv = {
        "exactly_one_accepted": len(accepted) == 1,
        "loser_refused": len(refused) == 1 and len(accepted) == 1,
        "final_byte_identical_to_winner": winner is not None and final == expected_bytes(2, winner),
        "loser_content_absent": loser is not None and CONTENTS[loser].encode() not in final,
        "no_temp_files_left": left == [],
    }
    append_log(log, {
        "session_id": session_id, "run_id": run_id, "mode": "race", "event": "run_end",
        "spawn_order": order, "gate_released_at": gate_release,
        "pids": {"parent": os.getpid(), "A": procs["A"].pid, "B": procs["B"].pid},
        "A_read_version": seen["A"], "B_read_version": seen["B"],
        "A_exit_code": exits["A"], "B_exit_code": exits["B"],
        "winner": winner, "loser": loser,
        "sha256_initial": sha256(initial), "content_initial": txt(initial),
        "sha256_final": sha256(final), "content_final_read_back_from_disk": txt(final),
        "expected_winner_bytes_content": txt(expected_bytes(2, winner)) if winner else None,
        "invariants": inv, "work_dir_listing_after": sorted(os.listdir(work)),
        "temp_files_left": left, "ended_at": now()})
    shutil.rmtree(work, ignore_errors=True)
    print("%s %s spawn=%s winner=%s A_exit=%s B_exit=%s inv_all_true=%s"
          % (now(), run_id, "".join(order), winner, exits["A"], exits["B"], all(inv.values())), flush=True)
    return winner, inv

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--role"); ap.add_argument("--file"); ap.add_argument("--name", default="?")
    ap.add_argument("--content", default=""); ap.add_argument("--entry", default="")
    ap.add_argument("--run-id", default=""); ap.add_argument("--log"); ap.add_argument("--gate")
    ap.add_argument("--session-id", default=""); ap.add_argument("--mode", default="")
    ap.add_argument("--forced-runs", type=int, default=5)
    ap.add_argument("--race-runs", type=int, default=100)
    a = ap.parse_args()
    if a.role:
        if a.entry.isdigit():
            a.entry = int(a.entry)
        return child(a)
    session_id = datetime.datetime.now(TZ).strftime("%Y%m%dT%H%M%S") + "-p%d" % os.getpid()
    log = os.path.abspath(a.log or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                "stale_write_session_%s.jsonl" % session_id))
    with open(os.path.abspath(__file__), "rb") as f:
        script_sha = sha256(f.read())
    append_log(log, {"session_id": session_id, "event": "session_start", "started_at": now(),
                     "script": os.path.basename(__file__), "script_sha256": script_sha,
                     "python": sys.version.split()[0], "platform": platform.platform(),
                     "cpu_count": os.cpu_count(), "forced_runs": a.forced_runs, "race_runs": a.race_runs,
                     "tmp_filesystem_dir": tempfile.gettempdir()})
    print("%s session %s log=%s" % (now(), session_id, log), flush=True)
    for i in range(1, a.forced_runs + 1):
        run_forced(log, session_id, i)
    wins = {"A": 0, "B": 0, None: 0}
    inv_counts = {}
    for i in range(1, a.race_runs + 1):
        w, inv = run_race(log, session_id, i)
        wins[w] += 1
        for k, v in inv.items():
            inv_counts[k] = inv_counts.get(k, 0) + (1 if v else 0)
    append_log(log, {"session_id": session_id, "event": "session_end", "ended_at": now(),
                     "forced_runs": a.forced_runs, "race_runs": a.race_runs,
                     "race_wins": {"A": wins["A"], "B": wins["B"], "none": wins[None]},
                     "race_invariant_true_counts": inv_counts})
    print("%s session end: race wins A=%d B=%d none=%d; invariant true counts=%s"
          % (now(), wins["A"], wins["B"], wins[None], inv_counts), flush=True)
    return 0

if __name__ == "__main__":
    sys.exit(main())
