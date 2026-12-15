# Proposal: Sections 6 and 8 Rewrite

**Status:** PROPOSAL — awaiting Richard's sign-off. Does NOT replace sealed spec at 190AD1D.
**Sealed spec:** evidence/PARTITION_TEST_SPEC.md (commit 190AD1D) — UNTOUCHED.
**Section 12:** UNTOUCHED. Partition test remains unbuilt and unrun.

---

## Section 7 (spine) — Dot's cold-read wording

Reconcile every request ID before the merge, only when both sides reach the same verified final state and the merge is logged. Otherwise, preserve both payloads, leave the conflicting write unapplied, and flag it for review. Never force a merge to close the ledger.

This resolves the contradiction the cold read found between the version-gate rule and the outright-fail rule: the rule is preserve-and-flag, not merge-or-die.

## Certification principle

No demonstrated fault, no qualifying pass. A run passes only if every injected fault produced an observable refusal or merge in the log — observable, not just logged.

## Evidence correction

The committed race CSV (80373A5) shows 96 completed passes and 4 incomplete runs. This is an evidence gap, not a network fault or stale overwrite. Run 11 has a torn line; runs 26, 52, and 95 each dropped a read record. No fault ever fired. No merge entry anywhere.

## Known gaps (sections 3 and 7 partials)

Five of nine breaks from the cold read close fully under this wording. Three close partly because they lean on sections 3 and 7. One closes only if section 7 can force merges — under Dot's wording it does not, by design.

## Sign-off

Richard signs off before this proposal is committed as binding text.
