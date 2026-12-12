# Spec 0098 — The spec corpus moves from torve to telltale

- **Status:** ✅ Complete
- **Scope:** The design corpus leaves torve for the telltale Claude Code plugin. Every
  document under `.torve/specs/` and `.torve/archive/` becomes a spec under `.telltale/specs/`
  with its number and its rows; `.torve/`, torve's projected `AGENTS.md` files, the torve and
  `flag-dont-flip` skills and the quality step that ran `torve spec check` go. No contract
  change to bloomery: nothing under `src/bloomery/` changes but the deleted `AGENTS.md`
  projections.
- **Related:** Spec 0078 (the RFC corpus retired into torve's documents, the move before this
  one); `.telltale/archive/identifiers.yaml`; github.com/morzecrew/telltale.

---

## 1. Summary

Torve is archived. Its 96 documents and the archived S-0001 become 97 telltale specs,
numbered as before, so the 3,577 `S-NNNN/D-n` citations across the tree stay valid without a
rewrite: `S-0033/D-84` is `telltale show 33 84`. The conversion is telltale's own
`telltale migrate --from torve`; torve's runtime, configuration and projections are deleted,
and its amendments and landing records stay in git.

## 2. Motivation

Torve is archived and will not be run again. Its corpus was the design authority and its
citations are everywhere in the source, tests and docs, so the corpus has to survive torve
in a form a maintained tool reads and writes. Telltale keeps the same model (graded
`LOCKED`/`ASSUMED`/`OPEN` rows, the paths each governs, logs of what a build found) with a
command that writes the rows and logs and hooks that check them as they are edited.

## 3. Current state

Before this change (main at `2356858e`):

- `.torve/specs/S-NNNN/` held 96 documents: `document.yaml`, `decisions.yaml` (1,211 rows
  and 7 invariants), `amendments.yaml` (149), `phasing.yaml` (103 phases) and `execution/`
  (143 landing records). `.torve/archive/` held the superseded S-0001 and the RFC-era
  identifier map.
- `just quality` ran `torve spec check` as its `Spec corpus` step; CI installed
  `torve==0.7.0` for it, and the `corpus` path filter ran quality for `.torve/**` changes.
- 144 directories carried an `AGENTS.md` torve rendered from the corpus, and the root
  `AGENTS.md` and `CLAUDE.md` carried two managed blocks each.
- `tests/execution/test_semantic_corpus.py` resolved citations against
  `.torve/specs/S-NNNN/decisions.yaml` and read `implementation: complete` from
  `document.yaml`.

## 4. Goals / Non-goals

**Goals**

- Every torve document and row has a home under `.telltale/specs/`, and `telltale check`
  passes over it.
- Every existing citation resolves unchanged.
- Nothing in the repository runs or names torve as a tool it uses.

**Non-goals**

- Rewriting the citations in source, tests and docs: they keep torve's `S-NNNN/D-n` form
  (row 2).
- Carrying amendments and landing records into `.telltale/` (row 5).
- Auditing the migrated rows against the code (`telltale audit`): every document was
  `accepted` with `implementation: complete`, and the move changes no row's meaning. An
  audit is a follow-up, spec by spec.

## 5. Design

### 5.1 The conversion

`telltale migrate --from torve` (telltale 0.3.0), run once over the tree at `2356858e`,
wrote every spec, and nothing it wrote is edited afterwards (rows 3, 4, 5). Each `design.md`
ends by naming that commit. `telltale check` passed over the 97 specs it wrote with no
problem.

### 5.2 What else moves or goes

- `.telltale/archive/identifiers.yaml` holds the RFC-era identifier map (row 9).
- `.torve/`, the `torve` and `flag-dont-flip` skills (row 8), the 144 projected `AGENTS.md`
  files and the managed blocks (row 7) are deleted.
- `justfile` loses the `Spec corpus` step and CI the torve install and the `.torve/**`
  filter entry (row 6).
- `tests/execution/test_semantic_corpus.py` reads `.telltale/specs/NNNN-*/decisions.yaml`
  and a spec's header status (`✅ Complete` or `⛔ Superseded`) in place of
  `implementation: complete`; `tests/unit/test_docs_floor.py` and
  `tests/unit/test_skills.py` lose the exemptions they kept for projected `AGENTS.md` files.
- `.coderabbit.yaml`, `.codeant/configuration.json`, `.gitignore`, the feature-request
  template, `CONTRIBUTING.md`, `examples/refusals/README.md` and
  `tests/fixtures/semantic_corpus/README.md` name `.telltale/specs/` and `telltale show`.

### 5.3 Spec 0078

Spec 0078 recorded the previous move and named torve in three rows this change overtakes:
row 1 (the identifier map's path), row 7 (`spec-valid` as the corpus gate) and row 9 (new
design through `torve spec`). Each is amended to say what supersedes it, its earlier text
kept in the row's history.

### 5.4 Silence on this branch

The branch deletes files that `LOCKED` rows govern (mostly `AGENTS.md` projections), so each
such row gets a close-out (`--kind resolved`) in its spec's `p0` log saying what changed
under it and that the row still holds.

## 6. Tests

`tests/execution/test_semantic_corpus.py::test_every_cited_rule_names_a_decision_that_exists`
resolves every corpus case's `S-NNNN/D-n` against the migrated rows, and breaking the row
lookup fails it. `telltale check --base origin/main` passes on the branch. No CI job runs
`telltale check` (row 6).

## 7. Out of scope

- The `logs/T-NNNN.md` citations to execution logs deleted before torve stay as written.
- Vendored skills that mention `flag-dont-flip` (`self-audit`) are left as vendored.

## 8. Risks

- *No CI gate.* A hand edit to a row made outside a session running the plugin goes
  unchecked until the next session's hooks see it. Accepted by the owner (row 6).
- *Invariants are prose.* The edit hook does not show them (row 4); their checks still run
  in the test suite.

## 9. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

## 10. Phasing

- **P1 — The move.** Everything above, in one pull request.
