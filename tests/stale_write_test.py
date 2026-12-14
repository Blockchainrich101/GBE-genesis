#!/usr/bin/env python3
"""
GBE stale-write refusal test (compare-and-swap / optimistic concurrency).

Rule under test:
    A writer may change a file only if the file is still at the version the
    writer read (claimed version X). Checking the current version and writing
    the new content is ONE atomic step. If the version moved since the writer's
    read, the write is REFUSED and the file is left untouched.

How atomicity is enforced:
    Every CAS write takes an exclusive advisory lock (fcntl.flock LOCK_EX) on a
    sidecar lock file "<target>.lock" and holds it across all of:
        read current version marker -> compare with claimed version ->
        write new bytes to a temp file in the same directory -> fsync temp ->
        os.replace(temp, target) -> fsync directory -> release lock.
    Another writer going through cas_write() blocks on that lock until the
    first one has finished, so it cannot slip in between the check and the
    replace. LIMIT: flock is advisory; a process that writes the target
    without taking the lock is not stopped by it.

File format: the first line is the version marker, "version: N".

Scenario (real separate OS processes spawned with subprocess; ordering is
enforced with pipes, not sleeps):
    1. A fresh target file is created at version X (= 1).
    2. Writer A (child) reads the file, records X, prints "SIGNAL READ <X>",
       then blocks on its stdin pipe.
    3. Writer B (child) reads the file, records X, prints "SIGNAL READ <X>",
       then blocks on its stdin pipe.
    4. Only after BOTH have signalled their read, the parent sends GO to B.
       B does a CAS write claiming X -> version Y (= 2) and exits.
    5. Only after B has exited, the parent sends GO to A.
       A does a CAS write claiming X. Expected: REFUSED (exit code 3),
       file still exactly B's version-Y bytes, no temp files left behind.
    6. Control: writer C (child) reads the current version Y and does a CAS
       write claiming Y -> Y+1, which should be accepted (shows the check is
       not refusing every write).

Lock evidence:
    Each CAS write records lock-acquired and lock-released timestamps from
    inside the locked section. While it holds the lock it forks a probe child
    that opens the lock file on its own descriptor and tries LOCK_EX|LOCK_NB;
    the probe's result (blocked or acquired) is recorded. After releasing, the
    writer probes again with LOCK_NB and records that result too.

Outputs:
    - console: raw per-step facts (no verdict lines).
    - structured append-only JSON-lines log (default: next to this script,
      stale_write_log.jsonl; override with --log PATH). Each run appends a
      run_start record, read records for A and B, entry 1 (B's write),
      entry 2 (A's attempt), the control write, and a run_end record with
      before/after SHA-256 values and the leftover-temp-file listing.

Scope honesty: this runs real separate OS processes and a real file on ONE
Linux machine and one local filesystem. It is not two physical machines, not
a network filesystem, and not the live GBE relay.

Exit status: 0 if the script ran to completion, nonzero on an internal error.
The script does not declare PASS/FAIL.
"""

import argparse
import datetime
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Chicago")
EXIT_ACCEPTED = 0
EXIT_REFUSED = 3
EXIT_ERROR = 4

INITIAL = b"version: 1\nwriter: setup\ncontent: known starting state for GBE stale-write test\n"
B_CONTENT = "writer: B\ncontent: B compare-and-swap update written first\n"
A_CONTENT = "writer: A\ncontent: A stale update based on the version A read, must not be applied\n"
C_CONTENT = "writer: C\ncontent: C control update based on the current version\n"


def now():
    return datetime.datetime.now(TZ).isoformat(timespec="microseconds")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_version(data):
    first = data.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
    if not first.startswith("version:"):
        raise ValueError("missing version marker: %r" % first)
    return int(first[len("version:"):].strip())


def append_log(log_path, record):
    if not log_path:
        return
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
    """Fork a child that opens the lock file on a NEW descriptor and tries
    LOCK_EX|LOCK_NB. Returns a dict describing what the child saw."""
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


def cas_write(path, claimed, new_version, content, name, log_path, entry_no, run_id):
    lock_path = path + ".lock"
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        acquired = now()
        try:
            probe_while_held = probe_lock_nonblocking(lock_path)
            with open(path, "rb") as f:
                before = f.read()
            current = read_version(before)
            print("%s [%s pid=%d] lock acquired %s; CAS under lock: claimed=%d current=%d sha256_before=%s"
                  % (now(), name, os.getpid(), acquired, claimed, current, sha256(before)), flush=True)
            print("%s [%s pid=%d] probe lock attempt while held: %s" % (now(), name, os.getpid(), probe_while_held["result"]), flush=True)
            if current != claimed:
                refused_at = now()
                print("%s [%s pid=%d] REFUSED: reason=version mismatch; claimed version %d but file is at version %d; file untouched"
                      % (refused_at, name, os.getpid(), claimed, current), flush=True)
                outcome = "REFUSED"
                reason = "version mismatch"
                after_version = current
            else:
                new_bytes = ("version: %d\n" % new_version).encode() + content.encode()
                d = os.path.dirname(os.path.abspath(path))
                fd, tmp = tempfile.mkstemp(prefix=".cas-", dir=d)
                try:
                    with os.fdopen(fd, "wb") as tf:
                        tf.write(new_bytes)
                        tf.flush()
                        os.fsync(tf.fileno())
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
                outcome = "ACCEPTED"
                reason = None
                refused_at = None
                after_version = new_version
                print("%s [%s pid=%d] ACCEPTED: version %d -> %d sha256_after=%s"
                      % (now(), name, os.getpid(), current, new_version, sha256(new_bytes)), flush=True)
        finally:
            released = now()
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        os.close(lock_fd)
    probe_after_release = probe_lock_nonblocking(lock_path)
    print("%s [%s pid=%d] lock released %s; probe lock attempt after release: %s"
          % (now(), name, os.getpid(), released, probe_after_release["result"]), flush=True)
    with open(path, "rb") as f:
        after = f.read()
    rec = {
        "run_id": run_id,
        "entry": entry_no,
        "writer": name,
        "pid": os.getpid(),
        "outcome": outcome,
        "claimed_version": claimed,
        "current_version_seen_under_lock": current,
        "sha256_before": sha256(before),
        "sha256_after": sha256(after),
        "lock_file": os.path.basename(lock_path),
        "lock_acquired_at": acquired,
        "lock_released_at": released,
        "probe_while_lock_held": probe_while_held,
        "probe_after_lock_released": probe_after_release,
    }
    if outcome == "ACCEPTED":
        rec["new_version"] = new_version
    else:
        rec["actual_current_version"] = current
        rec["refused_at"] = refused_at
        rec["reason"] = reason
    append_log(log_path, rec)
    return outcome == "ACCEPTED"


def child(args):
    name = args.name
    try:
        if args.role in ("read-wait-cas",):
            with open(args.file, "rb") as f:
                data = f.read()
            seen = read_version(data)
            t = now()
            print("%s [%s pid=%d] READ file: version %d sha256=%s" % (t, name, os.getpid(), seen, sha256(data)), flush=True)
            append_log(args.log, {"run_id": args.run_id, "event": "read", "writer": name, "pid": os.getpid(),
                                  "read_version": seen, "sha256_read": sha256(data), "read_at": t})
            sys.stdout.write("SIGNAL READ %d\n" % seen)
            sys.stdout.flush()
            line = sys.stdin.readline()
            if line.strip() != "GO":
                print("%s [%s pid=%d] ERROR: expected GO, got %r" % (now(), name, os.getpid(), line), flush=True)
                return EXIT_ERROR
            print("%s [%s pid=%d] released by parent; attempting CAS claimed=%d" % (now(), name, os.getpid(), seen), flush=True)
            ok = cas_write(args.file, seen, seen + 1, args.content, name, args.log, args.entry, args.run_id)
            return EXIT_ACCEPTED if ok else EXIT_REFUSED
        if args.role == "read-cas-now":
            with open(args.file, "rb") as f:
                data = f.read()
            seen = read_version(data)
            print("%s [%s pid=%d] READ file: version %d sha256=%s" % (now(), name, os.getpid(), seen, sha256(data)), flush=True)
            ok = cas_write(args.file, seen, seen + 1, args.content, name, args.log, args.entry, args.run_id)
            return EXIT_ACCEPTED if ok else EXIT_REFUSED
        return EXIT_ERROR
    except Exception as e:
        print("%s [%s pid=%d] ERROR: %r" % (now(), name, os.getpid(), e), flush=True)
        return EXIT_ERROR


def spawn(role, path, name, content, log_path, run_id, entry):
    cmd = [sys.executable, "-u", os.path.abspath(__file__), "--role", role, "--file", path,
           "--name", name, "--content", content, "--run-id", run_id, "--entry", str(entry)]
    if log_path:
        cmd += ["--log", log_path]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def wait_for_read_signal(proc):
    """Relay the child's log lines to our stdout until its SIGNAL READ line.
    Blocking pipe reads only. Returns the version it reported, or None."""
    while True:
        line = proc.stdout.readline()
        if line == "":
            return None
        if line.startswith("SIGNAL READ "):
            return int(line.split()[2])
        sys.stdout.write(line)
        sys.stdout.flush()


def relay_rest(proc):
    out, _ = proc.communicate(timeout=60)
    sys.stdout.write(out)
    sys.stdout.flush()
    return proc.returncode


def sha_file(p):
    with open(p, "rb") as f:
        return sha256(f.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--role")
    ap.add_argument("--file")
    ap.add_argument("--name", default="?")
    ap.add_argument("--content", default="")
    ap.add_argument("--entry", default="")
    ap.add_argument("--run-id", default="")
    ap.add_argument("--log", default=None)
    ap.add_argument("--keep-dir", action="store_true")
    args = ap.parse_args()

    if args.role:
        if args.entry.isdigit():
            args.entry = int(args.entry)
        return child(args)

    if args.log is None:
        args.log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stale_write_log.jsonl")
    log_path = os.path.abspath(args.log)
    run_id = datetime.datetime.now(TZ).strftime("%Y%m%dT%H%M%S.%f") + "-p%d" % os.getpid()

    print("%s GBE stale-write refusal test start run_id=%s parent pid=%d python %s"
          % (now(), run_id, os.getpid(), sys.version.split()[0]), flush=True)
    print("%s structured log (append-only): %s" % (now(), log_path), flush=True)
    work = tempfile.mkdtemp(prefix="gbe-stale-write-")
    print("%s work dir: %s" % (now(), work), flush=True)
    append_log(log_path, {"run_id": run_id, "event": "run_start", "parent_pid": os.getpid(), "started_at": now()})

    target = os.path.join(work, "target.txt")
    with open(target, "wb") as f:
        f.write(INITIAL)
        f.flush()
        os.fsync(f.fileno())
    sha_initial = sha_file(target)
    print("%s created %s at version 1 sha256=%s" % (now(), target, sha_initial), flush=True)

    # Both writers read version X before either writes.
    a = spawn("read-wait-cas", target, "A", A_CONTENT, log_path, run_id, 2)
    b = spawn("read-wait-cas", target, "B", B_CONTENT, log_path, run_id, 1)
    print("%s spawned writer A pid=%d and writer B pid=%d (both will read, then block on stdin)" % (now(), a.pid, b.pid), flush=True)
    a_seen = wait_for_read_signal(a)
    b_seen = wait_for_read_signal(b)
    print("%s parent received read signals: A read version %s, B read version %s (neither has written yet)"
          % (now(), a_seen, b_seen), flush=True)

    # B writes first.
    b.stdin.write("GO\n")
    b.stdin.flush()
    b_exit = relay_rest(b)
    b_bytes = ("version: 2\n" + B_CONTENT).encode()
    with open(target, "rb") as f:
        mid = f.read()
    sha_before_a = sha256(mid)
    print("%s writer B exit code=%d; file after B: version %d sha256=%s; equals expected B bytes=%s"
          % (now(), b_exit, read_version(mid), sha_before_a, mid == b_bytes), flush=True)
    print("%s file SHA-256 before A's attempt: %s" % (now(), sha_before_a), flush=True)

    # Then A attempts its write claiming the version it read.
    a.stdin.write("GO\n")
    a.stdin.flush()
    a_exit = relay_rest(a)
    with open(target, "rb") as f:
        after = f.read()
    sha_after_a = sha256(after)
    leftovers = sorted(n for n in os.listdir(work) if n.startswith(".cas-"))
    print("%s writer A exit code=%d (3 means REFUSED, 0 means ACCEPTED)" % (now(), a_exit), flush=True)
    print("%s file SHA-256 after A's attempt:  %s" % (now(), sha_after_a), flush=True)
    print("%s file after A equals B's version-2 bytes (byte-identical)=%s; A's content present=%s; file version=%d"
          % (now(), after == b_bytes, A_CONTENT.encode() in after, read_version(after)), flush=True)
    print("%s SHA-256 before == after A's attempt: %s" % (now(), sha_before_a == sha_after_a), flush=True)
    print("%s temp files (.cas-*) left in work dir after A's attempt: %s" % (now(), leftovers), flush=True)
    print("%s work dir listing: %s" % (now(), sorted(os.listdir(work))), flush=True)

    # Control: non-stale write.
    print("%s --- control: writer C reads current version and writes claiming it ---" % now(), flush=True)
    c = spawn("read-cas-now", target, "C", C_CONTENT, log_path, run_id, "control")
    print("%s spawned control writer C pid=%d" % (now(), c.pid), flush=True)
    c_exit = relay_rest(c)
    c_bytes = ("version: 3\n" + C_CONTENT).encode()
    with open(target, "rb") as f:
        final = f.read()
    leftovers_c = sorted(n for n in os.listdir(work) if n.startswith(".cas-"))
    print("%s writer C exit code=%d; file equals expected C version-3 bytes=%s; sha256=%s; temp files left=%s"
          % (now(), c_exit, final == c_bytes, sha256(final), leftovers_c), flush=True)

    append_log(log_path, {
        "run_id": run_id, "event": "run_end",
        "pids": {"parent": os.getpid(), "A": a.pid, "B": b.pid, "C": c.pid},
        "A_read_version": a_seen, "B_read_version": b_seen,
        "B_exit_code": b_exit, "A_exit_code": a_exit, "C_exit_code": c_exit,
        "sha256_initial": sha_initial,
        "sha256_before_A_attempt": sha_before_a,
        "sha256_after_A_attempt": sha_after_a,
        "after_A_byte_identical_to_B": after == b_bytes,
        "A_content_present_after_A": A_CONTENT.encode() in after,
        "temp_files_left_after_A": leftovers,
        "after_C_byte_identical_to_expected_C": final == c_bytes,
        "temp_files_left_after_C": leftovers_c,
        "ended_at": now(),
    })
    print("%s PIDs: parent=%d A=%d B=%d C=%d" % (now(), os.getpid(), a.pid, b.pid, c.pid), flush=True)
    if args.keep_dir:
        print("%s kept work dir %s" % (now(), work), flush=True)
    else:
        shutil.rmtree(work, ignore_errors=True)
    print("%s run finished (no verdict declared by script)" % now(), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
