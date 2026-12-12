# Spec 0085 — A fact from an upstream project grades as imported

- **Status:** ✅ Complete
- **Scope:** design; change fix(guardrails). Moved from torve's `S-0085`.
- **Related:** depends on Spec 0002, Spec 0070; informed by Spec 0075

---

## 1. Summary

Evidence grading reads the local draft, so a fact that reaches a downstream project from an upstream is never graded at all: a strict local mart over an imported base, or a strict exposure naming an imported mart, passes `requires_evidence: locked` silently. Worse, an upstream whose own `locked` mart refuses a fact it read from a manifest can be imported into a downstream whose `locked` mart over the same entity compiles clean: the boundary launders the grade.

Evidence reads the composed view, and every fact bound from an upstream grades ASSUMED, the grade Spec 0070 gives a fact nobody here wrote down. A strict consumer of an imported node is refused with its own message, naming the alias and the upstream fingerprint, and the remedy to relax the requirement or carry it on the upstream's mart. Nothing in the IR changes and no golden moves. The naming-policy half of Spec 0002 Q-1 stays an advisory until something other than Python can select a policy.

## 2. Motivation

Spec 0070 Q-2 asked how an upstream fact grades downstream; Spec 0002 Q-1 asked whether composed projects are checked for one naming policy. Both were confirmed by probe on 2026-10-01: the grade is never computed, and a mismatched policy compiles both sides with equal fingerprints.

## 3. Current state

`guardrails/stage.py` passes the local draft to `check_evidence`, not `with_imported(draft)`; `guardrails/evidence.py::_weak_columns` returns nothing for a base it cannot find, on the assumption the mart failed to flatten. `imported_from:` never reaches the IR. `NamingPolicy` is applied only at emit (`compile.py`), `build_project_ir` never sees it, `project_fingerprint` does not cover it, and the CLI never passes one.

## 4. Goals / Non-goals

**Goals**

- A strict consumer of an imported fact is judged, not waved through.
- An upstream's weak fact never grades stronger downstream.
- No IR change, no fingerprint move.

**Non-goals**

- Carrying the upstream's own per-fact grades across the boundary; it needs provenance on IR nodes, which Spec 0075 row 3 forbids.
- Recording the naming policy in the IR (row 6).

## 5. Design

### 5.1 The-boundary-grade

`check_evidence` reads the composed view, as Spec 0002 row 9 already requires of a guard judging a local declaration that can name an imported node. A fact whose node was bound from an upstream — an imported entity's key, an imported mart's measures, an imported metric's additivity — grades ASSUMED, derived from `ProjectIR.upstream` and never stored on a node. A strict consumer of one is refused by its own template, naming the alias and the upstream fingerprint and offering the two remedies an author here can take.

## 6. Tests

- A `locked` mart over an imported base, and a `locked` exposure naming an imported mart, are refused with the boundary template; `assumed` compiles.
- The laundering scenario: an upstream refusing its own `locked` mart, imported, refuses downstream too.
- A dangling mart name still gets no evidence leaf, and no golden moves.

## 7. Docs

`concepts/what-bloomery-proves.md` says an imported fact grades ASSUMED downstream and quotes the boundary refusal.

## 8. Risks

- A `locked` mart over any imported base can never pass downstream; the remedy is to relax it or move the requirement upstream, which the owner accepts by accepting this document.
- Reading the composed view without the boundary grade would turn 'never graded' into an explicit LOCKED, so row 1 and row 2 land together.

## 9. Alternatives

- Carry the upstream's own grade for each fact Rejected because it needs provenance on IR nodes, which Spec 0075 row 3 forbids, and an IR bump
- Let upstream facts count as LOCKED Rejected because it contradicts Spec 0070 row 9 and keeps the laundering the probe showed

## 10. Questions torve recorded

- **Q-1.** Should the naming check land now rather than at the trigger row 6 names? It costs an IR version bump that moves every golden, against a mismatch only a Python caller can produce today. (settled by row 6)
- **Q-2.** Is the boundary a producer of Spec 0070's IMPORTED_VERIFIED grade, which would fire Spec 0070 row 9's revisit, and should Spec 0070 row 9 be locked now? (settled by row 7)

## 11. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** Spec 0002 row 9 requires a guard judging a local declaration that can name an imported node to read the composed view. Cites Spec 0002 row 9.
- **Row 2.** the grade asks whether a human here wrote it down, and nobody here did. Cites Spec 0070 row 9.
- **Row 3.** the module's premise that additivity is always declared here no longer holds once metrics cross.
- **Row 4.** every refusal names a remedy (Spec 0070 row 4), and a downstream cannot redeclare an imported node (Spec 0002 row 11). Cites Spec 0070 row 4, Spec 0002 row 11.
- **Row 5.** a grade is never a field (Spec 0070 row 11) and no node gains provenance (Spec 0075 row 3). Cites Spec 0070 row 11, Spec 0075 row 3.
- **Row 6.** recording the policy makes every IR per-tenant and moves every fingerprint, for an exposure the CLI cannot reach. Cites Spec 0002 row 7.
- **Row 7.** Spec 0070 row 9 waited on a producer of its provenance. Its grade is already what the evidence guard gives an imported hop, and this boundary gives an upstream fact the same, so the owner locked the answer without waiting for a proof node to carry the provenance.

## 12. Phasing

- **P1 — Evidence grades what crossed the boundary.** `check_evidence` reads the composed view; a fact bound from an upstream grades ASSUMED, derived from `ProjectIR.upstream`; a strict consumer of one is refused by a boundary template the docs quote. Tests build the downstream inline as the cross-project tests do, cover the laundering scenario, and keep a dangling name leafless. No golden moves. Settles row 1 to row 5. Scope: `src/bloomery/guardrails/evidence.py`, `src/bloomery/guardrails/stage.py`, `tests/unit/test_guardrails/test_evidence.py`, `tests/unit/test_emit/test_cross_project.py`, `tests/unit/test_docs_floor.py`, `pages/docs/concepts/what-bloomery-proves.md`. Acceptance: `uv run pytest tests/unit/test_guardrails/test_evidence.py tests/unit/test_docs_floor.py tests/unit/test_emit/test_cross_project.py tests/unit/test_semantic/test_proof.py -q`; `uv run pytest tests/golden -q`.

This spec was moved from torve's `S-0085` at commit 2356858e; its amendments and execution landings stay in git there.
