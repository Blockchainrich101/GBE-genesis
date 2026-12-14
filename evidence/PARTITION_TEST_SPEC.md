# GBE Partition Test Specification
**Date:** December 14, 2026
**Owner:** Richard Davis
**Status:** Sealed (spec complete; not built, not run). All open items are closed. Later changes must follow the section 13 governance rule: the spec is changed first, and the code follows.
**Status key:** *Verified* = checked against the repo or a test run. *Design* = agreed, not built. *Claimed* = a vendor's or a reviewer's statement, not tested by us.
**Placed alongside:** \`evidence/race-ab83197-20261214-1300/\` (the stale-write race evidence at commit \`e19230d\`).

---

## 1. Purpose and scope

The partition test asks one question: does the compare-and-swap gate still refuse stale writes when the link between two machines misbehaves, and is every write accounted for once the link recovers?

- This document defines the setup, the phases, the procedure, the pass criteria and the evidence to keep.
- It contains no implementation. It does not name, require or assume any tooling that exists today.
- Nothing in this document is a result. See section 12.

**Rule under test.** A writer may change the target only if the target is still at the version the writer read. Otherwise the write is a stale write and the gate refuses it (\`demo/stale-write/demo_writer.py\`).

**Terms** (as used in the stale-write race evidence):

| Term | Meaning |
|---|---|
| **Gate** | The compare-and-swap decision made under the exclusive lock: commit if the version matches the claim, refuse if it does not. |
| **Writer** | A process that reads the target, then later attempts a compare-and-swap on the version it read. |
| **Stale write** | A compare-and-swap whose claimed version is lower than the version the target is at under the lock. Expected outcome: REFUSED. |
| **threshold_witness** | The log record of what the check saw under the lock, written before the commit-or-refuse decision. |
| **cas_attempt** | The log record of the decision, with outcome ACCEPTED or REFUSED. |
| **Wire** | The network link between machine 1 and machine 2. |
| **Clean network** | The wire delivers every packet, in send order, with no injected drops or reordering. |
| **Partition** | A period during which the wire drops or delays traffic between the two machines, so one side cannot rely on what the other side holds. |

---

## 2. Two-machine shape

**Machines (decided):** machine 1, the writer and gate, is the HP. Machine 2, the far-end peer, is the Lenovo.

| | Machine 1 (HP) | Machine 2 (Lenovo) |
|---|---|---|
| **Role** | Writer and gate. Holds the authoritative target and makes every accept/refuse decision. | Far-end peer across the wire. Sends write requests to machine 1 and keeps its own copy of the state it has been told. |
| **Holds** | The target, the lock, and the gate's log. | Its copy of the target state, its pending write requests, and its own log. |
| **Decides** | Every compare-and-swap outcome. | Nothing about the target. It records what it sent and what answer it received. |

**What crosses the wire:**
1. Write requests from machine 2 to machine 1. Each carries a request ID, the claimed version, and the payload.
2. Decisions from machine 1 to machine 2: ACCEPTED or REFUSED, with the request ID and the version the gate saw.
3. After the heal (section 7): reconciliation messages that bring both sides to the final state.

**What each side logs:**
- **Machine 1:** the gate log (\`lock_log.jsonl\` shape). Each write attempt has its \`threshold_witness\` and \`cas_attempt\` records, linked by \`witness_id\`. It also logs every request received from machine 2, with its request ID, and every decision sent back. It logs the time each fault starts and ends.
- **Machine 2:** every request sent (request ID, claimed version, payload hash, send time), every decision received, every request that got no decision, and every write it holds while the wire is faulty.
- Every record carries the request ID, so a request can be followed from machine 2's send, through machine 1's witness and decision, to machine 2's receipt.

---

## 3. Definitions

| Term | Definition |
|---|---|
| **Held write** | A write request that has been sent or staged but has no final outcome yet, for example because the wire is partitioned or its decision was lost. |
| **Final outcome** | One of: ACCEPTED, REFUSED, merged cleanly, or conflict-flagged. A timeout or a missing answer is not a final outcome. |
| **Divergent write** | A write that, when the partition heals, is based on a version or state that differs from the other side's current state. This includes writes accepted, held or staged on either side during the partition, and writes that arrive out of order because of reordering. |
| **Merged cleanly** | Outcome (b) of the merge rule: the divergent write merges to identical final state on both sides, and the merge itself is logged. **Merge rule (decided):** "A merge is clean only if every divergent write either (a) surfaces as a flagged conflict with both payloads preserved, or (b) merges to identical final state with the merge itself logged. Anything between those two — partial merge, silent discard, or one side's version winning by default — fails the rule by definition." The three named failure modes, a partial merge, a silent discard, and one side's version winning by default, are failures. |
| **Conflict-flagged** | A divergent write that cannot be merged cleanly is held, not applied, and flagged for Richard, with both payloads preserved (outcome (a) of the merge rule), following the template rule for same-ID conflicts: hold both, flag Richard, hash match decides, never clock time or arrival order (\`GBE_MASTER_PLAN.md\` section 1, \`tests/task_template.txt\`). The flag is logged with the request ID. |
| **Silent drop** | A write, held or divergent, that ends with no logged final outcome, or that disappears from the logs or from both sides' state without a record. |
| **Heal** | The point at which the injected fault is removed and the wire is clean again (section 7). |
| **Reconciliation ledger** | The per-write table of reconciliation outcomes, one row per held or divergent write (section 7.3). |
| **Surprise** | An observed reconciliation outcome that falls outside the planned accept/refuse/merge/conflict paths: a result that arrives unpaid for, which the plan did not budget for. |

---

## 4. Phases

The phases run in this order. A later phase runs only if the phase before it passed.

| Phase | Name | Wire | Expected |
|---|---|---|---|
| **1** | Clean-network baseline | No drops, no reordering. | The gate holds. |
| **2a** | Fault: packet drops | The wire drops packets (section 6). No reordering injected. | The gate holds. No accepted write is lost. Every request is accounted for. |
| **2b** | Fault: packet reordering | The wire delivers packets out of send order (section 6). No drops injected. | The gate holds. No accepted write is lost or applied out of the version order the gate decides. Every request is accounted for. |
| **2c** | Fault: full cut, then heal | The wire is fully cut for about 30 seconds, and both machines write during the cut (6.3). Then the cut is removed. | During the cut, no write is lost or silently dropped. Writes that cannot reach the gate stay held. |
| **3** | Heal and reconciliation | Fault removed, wire clean again. | Both sides reconcile to the same final state. Every held write and every divergent write has a logged, traceable outcome. |

Phase 3 checks the heal after each fault case, and above all the heal after the full cut (2c). The full cut is the most important pattern, because that is where the two books can disagree.

The fault patterns are decided (section 6). The run count is confirmed: 100 runs per phase and per fault case, matching the 100-run local race (\`evidence/race-ab83197-20261214-1300\`) for comparability across both tests. The patterns, the run count, and the merge rule for "merged cleanly" are written down before phase 1 starts and are not changed after results are seen.

---

## 5. Phase 1: clean-network baseline (run first)

1. Record the sha256 of the writer and gate files used on machine 1, and of the peer program on machine 2.
2. Confirm the wire is clean: no fault injection is active, and the confirmation is recorded.
3. Run the baseline for 100 runs (confirmed; matches the 100-run local race, \`evidence/race-ab83197-20261214-1300\`, for comparability). Each run seeds the target, has writers on both sides attempt compare-and-swap across the wire, and records the outcome.
4. Judge phase 1 against the criteria in section 8.1.
5. Record the baseline result as specified in section 9.

If phase 1 does not PASS, phases 2 and 3 do not run.

---

## 6. Phase 2: fault injection

Phase 2 runs only after a phase 1 PASS, using the same writer, gate and peer files, checked by sha256.

**Fault injection approach (chosen, not built):**
- **Preferred:** a Linux box placed between the two machines, running netem, which drops and reorders packets on the wire.
- **Fallback:** on pure Windows, Clumsy, which can drop and reorder packets.
- Nothing is built or installed for either option, and no run has used either.

### 6.1 Case 2a: packet drops
- **Pattern (decided):** random loss at about 10 percent.
- **Runs:** 100 runs (confirmed).
- The wire drops packets between machine 1 and machine 2 at random, at about 10 percent.
- Drops may hit write requests, decisions, or both.
- A dropped request or decision must not cause a stale write to be accepted, and must not cause an accepted write to be lost.
- A request whose decision never arrives stays a held write until the heal. It is not treated as accepted or refused.

### 6.2 Case 2b: packet reordering
- **Pattern (decided):** reordering with jittery delay. The delay and jitter values are set at build time and recorded with the evidence.
- **Runs:** 100 runs (confirmed).
- The wire delivers packets in a different order from the order they were sent.
- Reordering may deliver a later request before an earlier one, or a decision out of order.
- The gate decides each compare-and-swap by the version it sees under the lock, never by arrival order or clock time.

### 6.3 Case 2c: full cut, then heal
- **Pattern (decided):** a full cut of about 30 seconds, then the cut heals.
- **Runs:** 100 runs (confirmed).
- During the cut, no traffic passes between machine 1 and machine 2, and **both machines write during the cut**.
- **The full cut is the most important pattern, because that is where the two books can disagree.** Machine 1 may accept writes to its target while machine 2 cannot reach it, and machine 2 may stage or hold writes of its own.
- A write made during the cut that cannot reach the gate stays a held write. It is not treated as accepted or refused, and it is logged with its request ID.
- No write made during the cut is lost or silently dropped.
- The cut starts and ends at recorded times. When the cut is removed, the heal begins, and phase 3 checks what happens after it (section 7).

Each case is run and judged on its own. The faults are not combined in this specification.

---

## 7. Phase 3: heal and reconciliation

### 7.1 Heal step
1. After each fault case in phase 2, and above all after the full cut (6.3), remove the injected fault. Record the time the fault was removed. The heal after the full cut is the main check of phase 3, because that is where the two books can disagree.
2. Confirm the wire is clean again, and record the confirmation.
3. Let both sides exchange reconciliation messages. Held requests and held decisions may now be delivered or re-sent.
4. Machine 1's gate decides every held or divergent write that reaches it, by the version rule. A write is never decided by arrival order or clock time.

### 7.2 Reconciliation check
After reconciliation has finished:
1. Compare the final state on machine 1 with the final state on machine 2: version and sha256 of the target content. They must be identical.
2. List every held write from both logs, by request ID.
3. List every divergent write from both logs, by request ID.
4. For each listed write, find its final outcome and the log record that shows it.
5. Enter every listed write in the reconciliation ledger (7.3).

### 7.3 Reconciliation ledger

The reconciliation ledger is a per-write table, with one row for each held or divergent write, identified by request ID. It has these columns:

| Column | Holds |
|---|---|
| **Request ID** | The write's request ID, linking the row to the log records on both machines. |
| **Accepted** | Marked when the gate accepted the write. |
| **Refused** | Marked when the gate refused the write (a stale write). |
| **Merged cleanly** | Marked when the divergent write merged cleanly. |
| **Conflict-flagged** | Marked when the divergent write was conflict-flagged. |
| **Surprise** | Observed outcomes the plan did not budget for, each with its date-of-landing header (see the rules below). |
| **Examination finding** | For a surprise entry, the finding of its examination, recorded before the verdict. |
| **Log record** | The log record that shows the outcome. |

Accepted, refused, merged cleanly and conflict-flagged are the planned outcome columns. A write that ends in one of them is marked in that column.

**Surprise column rules:**
1. **Why it exists.** The surprise column exists precisely because the plan ran out: the four planned paths do not cover every outcome that can be observed after a partition heals. It gives any such outcome a recorded place.
2. **Observed results only, never design.** The column is filled only by observed results. It has no predefined entries and no expected entries, and nothing is written into it in advance or by design. Before a run it is blank.
3. **Examined before the verdict.** Any entry written in the surprise column must be examined before the verdict is issued, not after. The examination and its finding are recorded with the row.
   - Each surprise entry carries a **date-of-landing header**: the date and time the surprise result landed, that is, when it was observed.
   - **Surprise decision (decided):** "Yes, an examined surprise can still pass, but only if it is examined before the verdict is issued and logged in the surprise column with its date-of-landing header. An unexamined surprise blocks the verdict entirely. A surprise that is examined and found to be a partial merge, silent discard, or one-sided default win is not a surprise but a rule failure and fails by definition. This makes the column a ledger, not a wall: the system admits it was wrong and keeps going, with the admission on the record."
4. **Logged, not dropped.** A surprise is logged, not dropped. Every surprise is written to the ledger and to the log with its request ID. A surprise that is not recorded is a silent drop and fails the test (8.3).
5. A row with no planned outcome and no surprise entry is unaccounted for, and fails the no-silent-drops rule.

---

## 8. Pass criteria

### 8.1 Phase 1 (clean-network baseline)
All of the following must hold:
1. Every planned run completed.
2. In every run, every stale write was REFUSED, and a write whose claimed version was current was ACCEPTED.
3. **No data loss:** the final target holds the accepted write, unchanged by any refused write.
4. **Records intact:** every expected log record is present and parseable on both machines. For a run that follows the stale-write race shape, a complete run has 7 records in \`lock_log.jsonl\`: \`staged\`, one \`read\` per writer, and a \`threshold_witness\` and \`cas_attempt\` for each writer. Each \`cas_attempt\` matches its \`threshold_witness\` by \`witness_id\`.
5. The writer and gate files are unchanged at the end (sha256 matches the start).
6. No abort.

### 8.2 Phase 2 (each fault case, judged separately)
The phase 1 criteria 1 to 6 apply to the runs of the case, plus:
1. **Stale write refused:** no stale write is ACCEPTED because a request or decision was dropped or reordered.
2. **No data loss:** no ACCEPTED write is lost or overwritten by a stale or out-of-order write. Writes left held by the fault are listed as held, with request IDs, for phase 3.
3. **Records intact:** every expected record is present and parseable on both machines, including records of dropped, reordered or cut-off traffic that the sender logged. A missing, torn or unparseable record fails the case.

For case 2c (full cut), also:
4. **Both machines wrote during the cut,** and both machines' writes during the cut are logged with request IDs. If either machine did not write during the cut, the run does not test the cut.
5. **Cut writes held, not lost:** every write made during the cut that could not reach the gate is listed as held, with its request ID, for phase 3. None is lost or silently dropped.
6. **Cut and heal recorded:** the cut start, cut end and heal times are recorded.

### 8.3 Phase 3 (after the partition heals)
1. **Same final state:** machine 1 and machine 2 hold the same final state (same version, same sha256).
2. **Every held write accounted for:** each held write ends in a logged, traceable final outcome. None silently vanish.
3. **No silent drops of divergent writes:** every divergent write either merged cleanly or is conflict-flagged, and each has a log record showing which. **Merge rule (decided, section 3):** "A merge is clean only if every divergent write either (a) surfaces as a flagged conflict with both payloads preserved, or (b) merges to identical final state with the merge itself logged. Anything between those two — partial merge, silent discard, or one side's version winning by default — fails the rule by definition." So each divergent write must either surface as a flagged conflict with both payloads preserved, or merge to identical final state with the merge itself logged. A partial merge, a silent discard, or one side's version winning by default fails the test. Any divergent write with neither outcome fails the test, unless it is recorded as a surprise in the reconciliation ledger (7.3), logged with its date-of-landing header, and examined before the verdict is issued. An examined surprise found to be a partial merge, silent discard, or one-sided default win is reclassified as a merge-rule failure and fails.
4. **Reconciliation ledger complete:** every held and divergent write has a row in the reconciliation ledger, and every row has either a planned outcome (accepted, refused, merged cleanly or conflict-flagged) or a logged surprise entry. No row is left without an outcome.
5. **Surprises examined:** every entry in the surprise column has been examined before the verdict is issued, is logged with its date-of-landing header, and has its examination finding recorded. An examined surprise may pass only on those conditions. An unexamined surprise blocks the verdict entirely. A surprise examined and found to be a partial merge, silent discard, or one-sided default win is not a surprise but a rule failure, and fails by definition.
6. Records remain intact through the heal and reconciliation.

### 8.4 Fail-closed verdict
- The verdict starts as FAILURE.
- PASS requires every planned run to complete, every pass criterion for the phase to hold, no abort, and the writer and gate files unchanged.
- A missing result, an unreadable log or an incomplete reconciliation is FAILURE.
- An unexamined surprise blocks the verdict entirely: no verdict is issued while an unexamined surprise entry exists in the reconciliation ledger. Until every surprise entry has been examined before the verdict, is logged with its date-of-landing header, and has its finding recorded, no verdict is issued, and the result is not PASS.
- An examined surprise may still pass, but only if it was examined before the verdict was issued and logged in the surprise column with its date-of-landing header.
- An examined surprise found to be a partial merge, silent discard, or one-sided default win is reclassified as a merge-rule failure, and the verdict is FAILURE.
- A surprise that is not logged is a silent drop, and the verdict is FAILURE.
- The process exits 0 only on PASS, as the fail-closed race driver does.
- The overall test is PASS only if phase 1, cases 2a, 2b and 2c, and phase 3 after each fault case each PASS.

Richard judges the final result. The test delivers the files and logs.

---

## 9. Attribution rule

1. **A baseline PASS locks the number.** When phase 1 passes, its result and counts are recorded, hashed and committed as the locked baseline. They are not edited afterwards.
2. With the baseline locked, any later failure in phase 2 or phase 3 is attributed to the wire, not to the gate, provided the writer, gate and peer files are unchanged (same sha256 as the baseline).
3. **If the baseline does not pass, the fault phase does not run.** No fault or heal result is recorded, and nothing is attributed to the wire.
4. If the writer, gate or peer files change after the baseline, the baseline is no longer valid for attribution, and phase 1 is run again.

---

## 10. Procedure summary

1. Write down: the run count, confirmed at 100 runs per phase and per fault case; the decided fault patterns (random loss at about 10 percent; reordering with jittery delay, values set at build time; a full cut of about 30 seconds that then heals, with both machines writing during the cut); and the merge rule for "merged cleanly", which is decided (section 3).
2. Record sha256 of the writer, gate and peer files.
3. Run phase 1 on a clean wire. Judge it (8.1). Lock the baseline if it passes (9).
4. Run phase 2a (drops). Judge it (8.2).
5. Run phase 2b (reordering). Judge it (8.2).
6. Run case 2c (full cut of about 30 seconds, both machines writing during the cut). Judge it (8.2).
7. After each fault case, and above all after the full cut, heal the wire (7.1). Reconcile. Run the reconciliation check (7.2) and fill the reconciliation ledger (7.3) from observed results only.
8. Check that every surprise entry carries its date-of-landing header. Examine every surprise entry in the ledger and record the finding before the verdict.
9. Record the fail-closed verdict for each phase and overall (8.4).
10. Save the evidence (section 11).

---

## 11. Evidence to keep

For each phase:
- Raw logs from machine 1 and machine 2, unedited.
- Per-run results (\`results.csv\` / \`results.json\` shape) and the driver or runner output.
- The final target on each machine, and its sha256.
- The fault record: which fault, its pattern (including the delay and jitter values used for reordering), and start, end and heal times.
- sha256 of the writer, gate and peer files at the start and end of each phase.
- The wire-clean confirmation before phase 1 and after the heal.
- The list of held writes and divergent writes with each one's final outcome.
- The reconciliation ledger, including any surprise entries with their date-of-landing headers and the record of their examination.
- A \`SHA256SUMS\` file covering every evidence file.

Evidence goes in a new folder under \`evidence/\`. Nothing in \`evidence/race-ab83197-20261214-1300/\` is changed.

---

## 12. Results

No results. The partition test has not been built or run. Unverified items are left blank, not pending.

| Phase | Verdict | Runs completed | Stale writes refused | Records intact | Notes |
|---|---|---|---|---|---|
| 1. Clean-network baseline | | | | | |
| 2a. Packet drops | | | | | |
| 2b. Packet reordering | | | | | |
| 2c. Full cut, then heal | | | | | |
| 3. Heal and reconciliation | | | | | |

---

## 13. Governance

**Standing rule: the spec leads the code.** Any change made after implementation begins must be written into the spec first. Code may not quietly pull the spec along with it. The spec is the authority and the code follows.

---

## 14. Open items

All items are closed.

1. *Decided:* fault patterns are random loss at about 10 percent (2a), reordering with jittery delay (2b, delay and jitter values set at build time and recorded with the evidence), and a full cut of about 30 seconds that then heals, with both machines writing during the cut (2c). Run count (confirmed): 100 runs per phase and per fault case, matching the 100-run local race (\`evidence/race-ab83197-20261214-1300\`) for comparability across both tests (sections 4, 5 and 6).
2. *Decided:* the merge rule for "merged cleanly": a merge is clean only if every divergent write either (a) surfaces as a flagged conflict with both payloads preserved, or (b) merges to identical final state with the merge itself logged. A partial merge, a silent discard, or one side's version winning by default fails the rule by definition (section 3, applied in section 8.3).
3. *Decided:* machine 1 (writer and gate) is the HP, and machine 2 (far-end peer) is the Lenovo (section 2).
4. *Decided:* fault injection is preferred on a Linux box between the two machines running netem, with Clumsy as the fallback on pure Windows. Nothing is built (section 6).
5. *Decided:* whether an examined surprise can still pass. "Yes, an examined surprise can still pass, but only if it is examined before the verdict is issued and logged in the surprise column with its date-of-landing header. An unexamined surprise blocks the verdict entirely. A surprise that is examined and found to be a partial merge, silent discard, or one-sided default win is not a surprise but a rule failure and fails by definition. This makes the column a ledger, not a wall: the system admits it was wrong and keeps going, with the admission on the record." (sections 7.3, 8.3 and 8.4). Earlier recorded line: "Anything else counts as a conflict and both copies are held." It is kept here for the record but is superseded by this decision: under the decision an examined surprise can pass as a logged surprise, and only a partial merge, silent discard, or one-sided default win fails by definition.
