# Proposal: Sections 6 and 8 Rewrite

**Status:** PROPOSAL — awaiting Richard's sign-off. Does NOT replace sealed spec at 190AD1D.
**Sealed spec:** evidence/PARTITION_TEST_SPEC.md (commit 190AD1D) — UNTOUCHED.
**Section 12:** UNTOUCHED. Partition test remains unbuilt and unrun.

---

## Proposed §3.3 — Three outcome definitions

Section 3 retains ACCEPTED for a current-version write committed under lock. These three rows supplement that outcome. Link every decision to its request ID and retain the original payload evidence.

| Outcome | Required evidence |
|---|---|
| REFUSED | Under exclusive lock the claimed version differs from the observed target version. Record both versions, the matching witness and decision IDs, and identical target version and SHA-256 immediately before and after refusal under the same lock. The write remains unapplied. |
| MERGED CLEANLY | Log the merge with its input request IDs and payload hashes. Verify both machines reached identical final versions and SHA-256 hashes. |
| CONFLICT FLAGGED | Preserve both retrievable payloads and verify their hashes. Leave the conflicting write unapplied. Log the request ID and flag it for Richard’s review. |

**Open wording decision for Richard — “decision held.”** Proposed interpretation: retain the gate decision as evidence. REFUSED is final at the gate. A sender missing a reply keeps the request HELD until reconciliation establishes the decision. A timeout alone cannot establish refusal.

## Sections 6 and 8.2 — Prove each planned fault

Before each fault run, record its nonempty plan with event IDs, trigger conditions, affected traffic and expected observations. A run qualifies only if every planned fault actually affects the intended traffic during the measured window. Link each event to request IDs and timestamped observations from the wire or endpoints. Show a dropped transmission, an actual change in delivery order, or the full 30-second interruption with writes attempted on both machines, as applicable. Configuration or an injector acknowledgment alone is insufficient. A missing or unverifiable planned event fails the case. The clean baseline remains fault-free.

List all held writes by request ID for phase 3. The case cannot pass until section 8.3 is satisfied.

## Sections 7 and 8.3 — Reconcile after healing

Reconcile every request ID across both logs. Apply the version rule under lock, never arrival order or clock time. Every held request must have exactly one evidenced final ledger disposition. Keep intermediate gate decisions separately. For a divergent write, a refusal alone does not discharge reconciliation. Require a logged clean merge or a flagged conflict with both payloads preserved. Never force a merge to close the ledger.

Retain the sealed surprise-review procedure and final-state equality checks. Missing evidence, silent discard, partial merge or a default winner fails the case. An unexamined surprise blocks the verdict. All other sealed acceptance criteria remain in force.

## Evidence correction

Race CSV 80373a5 records 96 completed passes and four incomplete runs, overall FAILURE. Run 11 contains malformed JSON. Runs 26, 52 and 95 each lack a read record. These defects establish incomplete evidence. They do not establish a network fault, stale overwrite or partition-test result.

## Known gaps and sign-off

The earlier review reported five findings addressed, three partial and one dependent on forced merging. These counts remain provisional pending a finding-by-finding check. This proposal rejects forced merging. Richard’s approval is required before any binding revision.
