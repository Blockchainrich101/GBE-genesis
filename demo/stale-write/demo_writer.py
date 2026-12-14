"""GBE stale-write refusal LIVE DEMO (Windows). One file, no dependencies.

Compare-and-swap under an exclusive lock, adapted from tests/stale_write_test_v2.py
(repo Blockchainrich101/GBE-Genesis). Windows port: msvcrt.locking on target.txt.lock
instead of fcntl.flock; write = temp file + fsync + os.replace.

  demo_writer.py init      create seed target.txt (version 1), empty lock file, fresh lock_log.jsonl
  demo_writer.py A | B     read the file now, then wait for Enter before the compare-and-swap
Rule: a writer may change the file only if it is still at the version it read.
"""
import datetime, hashlib, json, msvcrt, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(HERE, "target.txt")
LOCK = TARGET + ".lock"
LOG = os.path.join(HERE, "lock_log.jsonl")
BIN = getattr(os, "O_BINARY", 0)

INITIAL = b"version: 1\nwriter: setup\ncontent: known starting state for GBE stale-write demo\n"
B_CONTENT = "writer: B\ncontent: B compare-and-swap update written first\n"
A_CONTENT = "writer: A\ncontent: A stale update based on the version A read, must not be applied\n"
CONTENTS = {"A": A_CONTENT, "B": B_CONTENT}


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="microseconds")

def sha(b):
    return hashlib.sha256(b).hexdigest()

def txt(b):
    return b.decode("utf-8", "backslashreplace")

def read_version(data):
    first = data.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
    if not first.startswith("version:"):
        raise ValueError("missing version marker: %r" % first)
    return int(first[len("version:"):].strip())

def log(rec):
    rec = dict(rec)
    rec.setdefault("logged_at", now())
    line = (json.dumps(rec) + "\n").encode("ascii")   # json.dumps escapes non-ASCII
    with open(LOG, "ab") as f:
        f.write(line)                                  # one write per record
        f.flush()
        os.fsync(f.fileno())

def lock(fd):
    while True:
        try:
            os.lseek(fd, 0, 0)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            time.sleep(0.005)

def unlock(fd):
    os.lseek(fd, 0, 0)
    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

def probe():
    """Try to take the lock through a second handle: shows whether it is held right now."""
    fd = os.open(LOCK, os.O_RDWR | BIN)
    try:
        os.lseek(fd, 0, 0)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as e:
            return "blocked (%s errno %s)" % (type(e).__name__, e.errno)
        os.lseek(fd, 0, 0)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return "acquired (lock was NOT held by anyone else)"
    finally:
        os.close(fd)

def cas_write(name, claimed, content):
    started = now()
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | BIN)
    try:
        lock(fd)
        acquired = now()
        try:
            probe_held = probe()
            with open(TARGET, "rb") as f:
                before = f.read()
            current = read_version(before)
            # THRESHOLD WITNESS: report what the check saw, durably, BEFORE the
            # commit-or-refuse decision is made. Written while the lock is held.
            witness_id = "%d-%d" % (os.getpid(), time.time_ns())
            witnessed_at_ns = time.time_ns()
            witnessed_at = datetime.datetime.fromtimestamp(
                witnessed_at_ns / 1e9).astimezone().isoformat(timespec="microseconds")
            witness_sha = sha(before)
            log({"summary": "THRESHOLD WITNESS: writer %s claims v%d, file is at v%d under the lock (sha256 %s) - logged before the commit-or-refuse decision"
                 % (name, claimed, current, witness_sha[:12]),
                 "event": "threshold_witness", "writer": name, "pid": os.getpid(),
                 "claimed_version": claimed, "actual_version_read": current,
                 "sha256_read": witness_sha, "content_read_under_lock": txt(before),
                 "witnessed_at": witnessed_at, "witnessed_at_ns": witnessed_at_ns,
                 "witness_id": witness_id, "witness_seq": 1, "lock_held": True})
            if current != claimed:
                outcome, reason, refused_at = "REFUSED", "version mismatch", now()
            else:
                new = ("version: %d\n" % (claimed + 1)).encode() + content.encode()
                tmp = os.path.join(HERE, ".cas-%d.tmp" % os.getpid())
                try:
                    with open(tmp, "wb") as tf:
                        tf.write(new); tf.flush(); os.fsync(tf.fileno())
                    os.replace(tmp, TARGET)
                except BaseException:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                    raise
                outcome, reason, refused_at = "ACCEPTED", None, None
            with open(TARGET, "rb") as f:
                after = f.read()
        finally:
            released = now()
            unlock(fd)
    finally:
        os.close(fd)
    probe_after = probe()
    summary = "WRITER %s claimed v%d, file is at v%d under the lock -> %s" % (name, claimed, current, outcome)
    if reason:
        summary += " (%s)" % reason
    rec = {"summary": summary, "event": "cas_attempt", "writer": name, "pid": os.getpid(),
           "outcome": outcome, "claimed_version": claimed, "current_version_seen_under_lock": current,
           "reason": reason, "attempt_started_at": started, "lock_file": os.path.basename(LOCK),
           "lock_acquired_at": acquired, "lock_released_at": released, "refused_at": refused_at,
           "sha256_before": sha(before), "content_before": txt(before),
           "sha256_after": sha(after), "content_after": txt(after),
           "content_attempted": content,
           "probe_while_lock_held": probe_held, "probe_after_lock_released": probe_after,
           "witness_id": witness_id, "witness_seq": 2,
           "witness_logged_before_decision": True}
    if outcome == "ACCEPTED":
        rec["new_version"] = claimed + 1
    else:
        rec["actual_current_version"] = current
    log(rec)
    return outcome, reason, current

def init():
    with open(TARGET, "wb") as f:
        f.write(INITIAL)
    open(LOCK, "wb").close()
    open(LOG, "wb").close()
    log({"summary": "STAGED: seed target.txt at version 1, log initialised, no writes yet",
         "event": "staged", "sha256_seed": sha(INITIAL), "content_seed": txt(INITIAL), "pid": os.getpid()})
    print("seeded %s (version 1) and initialised %s" % (TARGET, LOG))

def writer(name):
    os.system("")                                      # enable ANSI colours in the console
    colour = "\033[1;36m" if name == "A" else "\033[1;33m"
    reset = "\033[0m"
    with open(TARGET, "rb") as f:
        data = f.read()
    seen = read_version(data)
    log({"summary": "WRITER %s read version %d (sha256 %s)" % (name, seen, sha(data)[:12]),
         "event": "read", "writer": name, "pid": os.getpid(), "read_version": seen,
         "sha256_read": sha(data), "content_read": txt(data), "read_at": now()})
    role = ("LEFT pane - will claim STALE version %d, expected REFUSED" % seen) if name == "A" else \
           ("MIDDLE pane - clean write version %d -> %d, expected ACCEPTED" % (seen, seen + 1))
    print("%s=== WRITER %s ===%s" % (colour, name, reset))
    print(role)
    print("ARMED: already read version %d. Nothing written yet." % seen)
    print("Order: B is pressed FIRST, then A.")
    input("\n>>> Press Enter to attempt writer %s's compare-and-swap ... " % name)
    outcome, reason, current = cas_write(name, seen, CONTENTS[name])
    if outcome == "ACCEPTED":
        print("\033[1;32mACCEPTED\033[0m  writer %s claimed v%d, file was v%d, now v%d" % (name, seen, current, seen + 1))
    else:
        print("\033[1;31mREFUSED\033[0m   writer %s claimed v%d but file is at v%d: %s" % (name, seen, current, reason))
        print("file untouched by A.")
    input("\n(done - press Enter to close this pane) ")
    return 0 if outcome == "ACCEPTED" else 3

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "init":
        init()
    elif cmd in ("A", "B"):
        sys.exit(writer(cmd))
    else:
        print(__doc__); sys.exit(2)
