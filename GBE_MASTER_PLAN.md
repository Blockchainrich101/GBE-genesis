# GBE Master Plan
**Date:** December 14, 2026
**Owner:** Richard Davis
**Status key:** *Verified* = checked against the repo or a test run. *Design* = agreed, not built. *Claimed* = a vendor's or a reviewer's statement, not tested by us.

---

## 1. Task template (five fields, six rules)

The filename is the label on the door, not a field inside the line.

```
#TASK_ID | SENDER -> RECIPIENT | commit HASH | TASK (3 words max) | RETURNS (findings only)
#14 | Lenovo -> Claude | commit abc123 | task: review | need: findings only
```

| # | Rule | Where it lives |
|---|------|----------------|
| 1 | **One writer per file**, claimed in the task line before writing starts. | `tests/task_template.txt` |
| 2 | **Findings only.** Reviewers return findings, never a competing version. | `tests/task_template.txt` |
| 3 | **Same ID, different payload: hold both, flag Richard, hash match decides.** Sender confirmation drops out entirely. | `tests/task_template.txt` |
| 4 | **Hash-match tiebreaker.** The payload whose hash matches the trusted hash wins. The other is flagged, not applied. Never clock time or arrival order. | `tests/task_template.txt`, `tests/hash_check.py` |
| 5 | **First-arrival hold.** A message arriving before its trusted hash exists in the repo is held, not accepted, and expires after 30 seconds. | `tests/hash_check.py` (not yet written into the template) |
| 6 | **Missing-field flag.** A task line missing any of the five fields is flagged and not acted on. | `tests/task_template.txt`, `tests/hash_check.py` |

The template file also keeps two working notes. Every relayed message carries the header, so stale or duplicate messages are flagged on sight. Start with two instances, and add a third only when it catches what the first two miss.

**Settled (commit `73902c7`):** for a same-ID conflict, both payloads are held and flagged to Richard, and hash match decides. The earlier sender-confirmation rule was removed from the template.

Current template version: `73902c7` (rule five rewritten: hold both, flag Richard, hash match decides). Earlier template commits: `21aac9e` (same-ID flag and missing-field rules) and `67e022e` (hash-match tiebreaker).

---

## 2. Hash script status (*Verified*)

- **File:** `tests/hash_check.py`. It uses only Python's standard library.
- **Latest commit:** `72305ad428e541e18b606caf959cf8f67e5c72b4`. The first version was `6648eed`.
- **Hold timeout:** 30 seconds by default. `--timeout` overrides it, in seconds.
- **Trusted hashes** live in the repo at `tests/trusted_hashes.json`. It's committed empty: `{"trusted_hashes": {}}`.
  - Only the committed version of the ledger is trusted.
  - If the ledger has an uncommitted, staged, untracked or deleted change, it's ignored and messages stay HELD.
- **Statuses:** ACCEPTED, HELD, EXPIRED, FLAGGED_MISMATCH, FLAGGED_MALFORMED_HEADER.
- **Self-test:** 45 of 45 passed, all on synthetic fixtures.
- **Not yet run:** on any live message, real GBE data or the laptop.

---

## 3. Claude's review and what was adopted

| Claude's finding | Adopted |
|---|---|
| No rule for the same message ID arriving with different text or a different commit | Yes. Flag it, don't apply it (`21aac9e`), with the hash-match tiebreaker added in `67e022e`. |
| The example line must show all five fields, so test messages can't skip any | Yes. The example already carried all five, and the missing-field rule was added. |
| Trusted hashes should live in the repo, where every instance can read them and nobody can quietly edit them | Yes, in `tests/trusted_hashes.json` with committed-only trust (`72305ad`). |

Only the findings relayed to me on December 14 are listed here.

---

## 4. Google Gemini workforce vs. GBE

Google announced Gemini "minis" on December 9, 2026. Team minis are in preview.

| | Google ships (rooms and doors) | GBE has (the law) |
|---|---|---|
| Identity | Each team mini gets its own Workspace account, email, Drive, Calendar and cloud computer | Sender → recipient in every task line |
| Access | Zero default access, scoped sharing, a human owner, an agent badge | One writer per file, claimed before writing |
| Audit | An agent registry and approval before sensitive actions | A hash witness checking payloads against repo-trusted hashes, which can't be talked out of a result |
| Conflicts | None documented | Hash-match tiebreaker, first-arrival hold, missing-field flag |
| Writes | Shared Docs | A sync-before-write gate (*Design*) |
| Vendors | Gemini only, and team minis can't use outside connectors | Works across vendors: Claude, ChatGPT, Grok and others |
| Scale | Built into Workspace Business and Enterprise, up to 8 team minis | One builder, one repo, no live run yet |

**Honest gap:** Google has distribution, identity and admin controls at scale. GBE has the stricter rules, but no users, no hosted runtime and no live proof yet.

Sources: [Google Workspace blog](https://workspace.google.com/blog/product-announcements/introducing-the-gemini-agent-and-minis-in-google-workspace), [Workspace Studio help](https://support.google.com/workspace-studio/answer/18991145?hl=en)

---

## 5. Positioning and the "caught failure" demo

**Position:** don't compete on distribution or scale. GBE is the discipline layer on top of any plumbing, whether that's Google, Microsoft or anyone else.

**Demo plan:**
1. Put a live GBE agent on top of a Gemini or Workspace account. Deliberately send a wrong message before its trusted hash exists.
2. Log the HELD message, its 30-second expiry and the repo-trusted hash. Then send a tampered copy after the hash exists, to show FLAGGED_MISMATCH.
3. The screenshot, the log and the commit links are the demo. They prove a rule Google didn't ship stopped a quiet corruption.

**Caveats:**
- Record the run as it actually happens, with nothing staged.
- A held message only expires when it's rechecked, so the demo needs a recheck loop.
- Team minis can't use outside connectors, so GBE sits beside them and reads their mail or Drive output.

**Pitch line:** *"They gave your agents rooms and doors. We wrote the law."*

---

## 6. T3 Code notes

- **What it is:** free, MIT-licensed software from T3 Tools, Inc. (Theo / ping.gg). Code: [pingdotgg/t3-code](https://github.com/pingdotgg/t3-code). Site: [t3.codes](https://t3.codes/).
- **What it does:** one window for the coding agent command-line tools already signed in on a machine. That includes Claude Code, Codex (on a ChatGPT plan), Antigravity (Google), Grok Build, OpenCode and others.
  - It uses your own subscriptions and doesn't resell tokens.
  - It has desktop apps for Mac, Windows and Linux, a web app, and iOS and Android remote apps.
- **Multiple models in one thread:** *Claimed* by T3 (switch models mid-thread, Claude hands a task to Codex). Not tested by us.
- **Security:** an independent review on November 24, 2026 read the source and didn't test live. It found that T3 Connect remote access is not end-to-end encrypted. It also found that, with device approval off (the default), T3's relay or a taken-over T3 account could reach the machine.
  - Fix: turn on device approval, or use Tailscale or LAN pairing.
  - Telemetry is on by default and excludes prompts and code. Turn it off with `DO_NOT_TRACK=1`.
- **GBE potential:** it could be the control surface that replaces the two-machine relay. It doesn't enforce GBE's rules, so the template and hash witness still sit on top.

---

## 7. Open items

1. **Live message testing.** The hash script has only run on synthetic data. Next is a controlled live run (see section 5).
2. **Payload byte definition.**
   - The script hashes every raw byte after the header's first LF (a CRLF header is tolerated), with no normalization. A CRLF payload and an LF payload therefore hash differently.
   - Every writer must compute trusted hashes over exactly the same bytes. Confirm this definition, or change it.
3. **Sync-before-write gate.** Still design only, not in the repo.
4. **Smaller decisions:**
   - Settle the sender-confirmation vs. hash-match overlap.
   - Decide whether `#14` and `14` are the same ID.
   - Decide whether an expired message can be re-judged.
   - Decide whether the header's commit field is checked.
   - Check branch protection on `main`.
   - Choose what runs the 30-second recheck.
   - Write the first-arrival hold into `task_template.txt`.
5. **Laptop status.** On 2026-12-14, identity and hostname checks identified LAPTOP-OU9T9673 as the HP. The connector later reported it awake. Continuous connectivity and the host of the 1:00 PM race remain unverified. Windows sign-in, desktop updates, Python readiness and preflight completion receive no credit from these checks.
