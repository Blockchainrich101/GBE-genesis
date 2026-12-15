# Certificate Maintenance Benchmark Specification

**Status:** Draft reconstruction — not a frozen specification.
**Version:** 0.1-draft
**Scope:** Phase three equivalence and acceptance contract for the
certificate-driven shortest-path workload (runners B and C),
building on phase two top-K results.
**Provenance:** Reconstructed from conversation; no prior local or
repository source text was located. This draft hash identifies the
draft only.

---

## Project Standard

> Provenance travels with the learning. Acceptance waits for the full chain.

Every experiment record must include four fields:

1. **Method** — what was run, with what seeds, versions, and configuration.
2. **Observations** — raw measurements and outcomes.
3. **Gate status** — which gates passed, failed, or remain open.
4. **Limitations** — what the evidence does not establish.

All results are preserved whether qualified or not. Unqualified
results are filed under the experiment that produced them and cannot
be promoted to acceptance claims.

---

## Research Integrity Rules

1. Never change acceptance thresholds after observing results.
2. Preserve failed experiments alongside successful ones.
3. Reject performance comparisons when computational traces differ.
4. Separate architectural overhead from algorithmic and
   instrumentation costs.
5. Require independent reproduction before promoting experimental
   findings to verified claims.
6. Distinguish demonstrated engineering utility from scientific
   novelty.

---

## Non-Compensation Rule

Evidence in a later stage cannot fill a gap in an earlier one. A
clean timing number cannot certify a binding that was never
verified. Matching traces cannot excuse a missing commit hash.
Missing or failed evidence keeps its gate open and blocks the next
stage. Later results remain recorded as unqualified.

---

## Gate One — Repository Binding

**Status:** Open. Blocks all subsequent gates.

The phase-three equivalence specification must exist as a committed
file in the GBE-genesis repository, bound by three mandatory
identifiers, all cross-checked:

1. **Commit SHA** — identifies the repository snapshot.
2. **Git blob SHA** — identifies the committed specification file.
3. **SHA-256** — independently recomputed from the remotely
   retrieved file and matched against the frozen local checksum.

Two independent local checksum methods must agree before commit.
The remote rehash must match the frozen local checksum. Any missing
identifier or mismatch blocks acceptance. No implementation or
benchmarking advances until this gate closes.

---

## Gate Two — Ordered Trace Equivalence

**Status:** Blocked by Gate One.

Before any timing comparison, runners B and C must demonstrate
equivalent computational work on the same update sequence:

- Both consume separate state instances initialized identically
  (same seed, same constructor, byte-identical initial
  certificate).
- Both invoke the identical shared computational functions —
  same memory addresses, verified by reference equality before
  the first update.
- Execution records are compared after every update: vertex visit
  order, edge examination order, queue operations, successor-set
  mutations, in sequence — not merely as sets.
- Matching final states are necessary but not sufficient.
  Sequence identity is required.

If traces differ, performance comparisons are rejected per
integrity rule three.

---

## Gate Three — Uninstrumented Timing

**Status:** Blocked by Gate Two.

Only after Gates One and Two pass:

- Instrumentation is disabled for the measured run. A separate
  run quantifies instrumentation overhead independently.
- Median total update time for runner C (generic) must not exceed
  runner B (handwritten control) by more than **ten percent**,
  computed as (T-C minus T-B) divided by T-B, times one hundred
  percent.
- The ten percent threshold is frozen before measurement. It is
  never weakened after results are observed.
- Both runners invoke identical maintenance, validation, and repair
  functions through the shared execution interface; the sole
  permitted difference is dispatch and coordination.
- Successor-set maintenance is charged identically to both sides.
- Pre-gate timing results may be recorded as diagnostic evidence
  with method, observations, gate status, and limitations, but
  cannot support the acceptance comparison.

---

## Acceptance Posture

A pass supports transferability of the certificate interface for the
tested workload only. It does not prove generality, novelty, or
superiority on untested problems. The next bounded test applies the
same certificate interface to a different task with a different
validity rule.
