# Spec 0043 — The dbt singular-test surface

- **Status:** ✅ Complete
- **Scope:** design; change feat(emit). Moved from torve's `S-0043`.
- **Related:** none

---

## 1. Summary

The dbt emitter refuses six constructs. **Five of them are one missing
capability**, and none of the five is about the construct it names: a mart
assertion, a coverage check, a step audit, an exotic entity audit kind, and the
union merge's collision audit are all refused because each lowers to a query
that *groups or joins*, and the only test artifact this emitter has ever emitted
is a `schema.yml` entry — a per-column or per-model row predicate.

dbt has the missing shape and has had it since long before bloomery: a
**singular test** is a `.sql` file whose query returns failing rows, with no
constraint whatsoever on its shape. Every audit body bloomery already generates
is written in exactly that form. SQLMesh's envelope is
`SELECT * FROM @this_model WHERE <violation>`; the collision audit's is a
`GROUP BY … HAVING …`. Both *return the rows that fail*, which is the whole of
the singular-test contract.

So this is not a translation problem. It is a directory bloomery never wrote to.

## 2. Motivation

**The five refusals read as five limitations and are one.** Each was written
separately, each is individually correct, and reading them together is what
shows the shape:

| Refusal | Where | Its stated reason |
| --- | --- | --- |
| Mart assertions | [`emit/steps.py:171`](src/bloomery/emit/steps.py) | "lowers to an audit over a grouped aggregate, and dbt's schema tests are per-column or per-model *predicates* — there is no grouped form to approximate it with" |
| Coverage checks | [`emit/steps.py:148`](src/bloomery/emit/steps.py) | "the body joins two relations and groups" — "same argument … one relation further out" |
| Step audits | [`emit/steps.py:101`](src/bloomery/emit/steps.py) | "whole-query checks — a join between sibling outputs, or an `on_fail: fail` rule's blocking body; neither shape survives the translation" |
| An unmapped audit kind | [`emit/dbt/__init__.py:448`](src/bloomery/emit/dbt/__init__.py) | "has no honest dbt schema-test mapping" |
| A merged entity | [`emit/dbt/__init__.py:227`](src/bloomery/emit/dbt/__init__.py) | "its whole test surface is `schema.yml` entries … and a generated `GROUP BY <key> HAVING COUNT(DISTINCT _source) > 1` is none of those" |

Four of the five say "schema tests are predicates" in their own words. The fifth
enumerates the same three test kinds and observes that the audit is not among
them. **The premise they share is true and incomplete**: it describes the tests
bloomery emits, not the tests dbt has.

**What this costs a dbt user is not exotic.** Declaring one `assert:` on a mart
is enough to refuse the whole target. So is one `coverage:` entry. Neither is an
advanced feature; both are ordinary quality declarations documented without a
target caveat, and the refusal arrives at emit — after the spec typechecks, after
the guardrails pass.

**And it is asymmetric in the way that matters most.** Spec 0025 row 3's rule is
fail loud, never degrade silently, and every one of these refusals honours it.
But the reason they exist is a gap in *this emitter*, not in dbt — which makes
them a limitation bloomery invented and then documented, which is precisely what
Spec 0041 row 20 warned against before D30 had to depart from it.

## 3. Current state

Verified against `main` @ `2489584`.

**The emitted dbt project has three directories and declares them.**
`dbt_project.yml` sets `model-paths`, `snapshot-paths` and `macro-paths`
([`emit/dbt/__init__.py:662-667`](src/bloomery/emit/dbt/__init__.py)) —
`macro-paths` is declared "though it matches dbt's default … the emitted project
states its own layout". **`test-paths` is absent**, and so is any artifact that
would live under it.

**The whole test vocabulary is three entries wide.** `_entity_tests`
([`emit/dbt/__init__.py:432`](src/bloomery/emit/dbt/__init__.py)) walks
`EntityIR.audits` and maps:

- `not_null` → dbt's builtin,
- `enum` → `accepted_values`,
- `_EXPRESSION_KINDS = {"min", "max", "regex", "reconcile"}` → the
  `bloomery_expression_is_true` generic test, whose body is the shared audit
  predicate rendered through the dialect port,
- anything else → `UnsupportedByTarget`.

**The generic test is bloomery's own, and that precedent is load-bearing here.**
`macros/bloomery_expression_is_true.sql` is emitted rather than referencing
`dbt_utils` (Spec 0025 row 18) because "a package reference leaves the emitted
project *incomplete*, declaring a test no `dbt compile` can build until someone
runs `dbt deps` against the network". A singular test needs no macro and no
package at all — it is a file of SQL — so it is *further* inside that boundary,
not a new exception to it.

**The audit bodies are already singular tests in every respect but their path.**
The SQLMesh envelope is verbatim:

```sql
SELECT * FROM @this_model WHERE {{ predicate }}
```

and the collision audit's is a `GROUP BY <key…> HAVING COUNT(DISTINCT _source) > 1`
([`emit/lower/silver.py:1037`](src/bloomery/emit/lower/silver.py)). Both
return the offending rows. A dbt singular test is a query that returns the
offending rows. The only substitution is `@this_model` → a model reference, and
**`_reference_map` already builds those strings**
([`emit/dbt/__init__.py:524-562`](src/bloomery/emit/dbt/__init__.py)),
producing `{{ ref('<model>') }}` for exactly this purpose.

**`ArtifactKind.AUDIT` already exists** and is documented as "custom audit
bodies" ([`emit/base.py:67`](src/bloomery/emit/base.py)). No new kind is
needed; today no dbt artifact carries it.

**One verified fact that narrows a sixth refusal rather than lifting it.**
`_refuse_reconcile` ([`emit/dbt/__init__.py:266`](src/bloomery/emit/dbt/__init__.py))
argues in part that "dbt's test surface has no non-blocking equivalent that would
not silently turn 'report the disagreement' into 'fail the build'". dbt tests do
carry `severity: warn`, so that half of the argument does not survive. The other
half does: a reconcile check is "a model **and** a non-blocking audit", and this
RFC gives dbt no models. See §5.6 and D8.

## 4. Goals / Non-goals

**Goals**

**Goals**

- Emit singular tests, so that a check which groups or joins has an honest dbt
  home.
- Lift the five refusals that exist only because that home was missing —
  including Spec 0041 row 30, which is the one a user meets soonest.
- Keep the emitted project self-contained: no package dependency, no
  `dbt deps`, no network (Spec 0025 row 18).
- Keep every refusal that has a reason of its own, and say which is which.

**Non-goals**

- **Reject and replay tables** — Spec 0033 (the)-disposition-model (§5.4.) Those are models and a
  statement-to-run, not tests; a test surface does not touch them.
- **Tier 3 Python models** — refused because no adapter bloomery ships can run
  one ([`emit/steps.py:74`](src/bloomery/emit/steps.py)), which is a fact
  about adapters, not about tests.
- **Composite-key SCD2 snapshots** — dbt's snapshot `unique_key` is one
  expression; unrelated.
- **Making dbt reach parity with SQLMesh.** This closes one gap. Target
  coverage stays partial and stays stated.
- **Changing any audit body.** The bodies are already correct; they are
  currently written to one target.

## 5. Design

### 5.1 What-a-singular-test-is

A `.sql` file under `test-paths`. dbt runs the query; **any row it returns is a
failure**. There is no shape constraint — no per-column binding, no requirement
that it be a row predicate. The file's name is the test's name.

That is the entire contract, and it is the contract every bloomery audit body
already satisfies. Nothing needs translating; the bodies need a destination.

### 5.2 What-is-emitted

`tests/<audit-name>.sql`, one file per audit that has no schema-test mapping,
carried as `ArtifactKind.AUDIT`:

```sql
-- Generated by bloomery — do not edit.
-- fingerprint: <fingerprint>
{{ config(severity='error') }}

SELECT <key…>, COUNT(DISTINCT _source) AS sources
FROM {{ ref('order_line') }}
GROUP BY <key…>
HAVING COUNT(DISTINCT _source) > 1
```

`dbt_project.yml` gains `test-paths: ["tests"]`, declared for the same reason
`macro-paths` is: the emitted project states its own layout rather than relying
on a default.

**The `@this_model` substitution is the only difference from the SQLMesh
artifact**, and it goes through `_reference_map` rather than string formatting,
so a singular test participates in dbt's DAG exactly as a model does — which is
what makes it run against the right relation in the right order.

### 5.3 Where-the-audits-come-from-and-the-one-thing-that-has-to-mov

"One file per audit" is not a routing contract, and the audits do not come from
one place. Six producers reach the five lifted refusals, and they do not agree
today about what they return:

| Producer | Where | Returns today |
| --- | --- | --- |
| `EntityIR.audits` | walked by `_entity_tests` | an IR node the emitter maps |
| `collision_audit_select` | [`emit/lower/silver.py:1037`](src/bloomery/emit/lower/silver.py) | an `exp.Select` |
| `_quality_audits` | [`emit/sqlmesh/__init__.py:597`](src/bloomery/emit/sqlmesh/__init__.py) | SQLMesh artifacts, in the SQLMesh emitter |
| `quality_audits` | [`emit/steps.py:598`](src/bloomery/emit/steps.py) | an **`EmittedArtifact`**, from shared code |
| `consistency_audits` | [`emit/steps.py:660`](src/bloomery/emit/steps.py) | an **`EmittedArtifact`**, from shared code |
| Mart `asserts` / `coverage` | `ir.marts[].asserts`, `ir.coverage` | refused before lowering |

**The last two are the problem, and they are why §12's "a template, a path, and
turning four raises into routes" was too glib.** `emit/steps.py` is
target-neutral by position and is not by content: `_AUDIT`
([`emit/steps.py:267`](src/bloomery/emit/steps.py)) bakes SQLMesh's
`AUDIT (name …);` header into the shared module, so a producer that both targets
need already hands back a SQLMesh artifact. A dbt caller cannot use it, and
adding a second template beside it would give one audit body two spellings
maintained in parallel — the divergence the shared lowering exists to prevent.

**So the envelope separates from the body.** A producer returns a *named body* —
the rendered SELECT and the audit's name and disposition — and each target wraps
it: SQLMesh in `AUDIT (…);`, dbt in a `tests/<name>.sql` with its `config()`
header. That is the one structural change in this RFC, and it is what makes the
rest a template and a path.

It also fixes a smaller thing on the way. `@this_model` is SQLMesh's spelling
and appears inside those shared bodies; the relation has to arrive as a
parameter the target fills — `@this_model` for one, `_reference_map`'s
`{{ ref('…') }}` for the other — rather than as a literal the dbt side would
have to rewrite by substitution.

### 5.4 Which-refusals-lift-and-which-do-not

| Construct | After this RFC |
| --- | --- |
| Merged entity (collision audit) | **Emitted** — lifts Spec 0041 row 30 |
| Mart assertions | **Emitted** |
| Coverage checks | **Emitted** |
| Step audits | **Emitted** |
| Unmapped entity audit kinds | **Emitted** — the `else` branch becomes a singular test rather than a raise |
| `reconcile:` | Still refused — needs a *model* (§5.6) |
| `quarantine:` (reject/replay) | Still refused — models and a replay statement |
| Tier 3 Python models | Still refused — no adapter |
| Composite-key SCD2 | Still refused — snapshot `unique_key` |

**`_entity_tests`'s `else` branch stops being a refusal and becomes a route.**
That is the shape of the whole change: the schema test remains the *preferred*
lowering where dbt has a native equivalent, because a native `not_null` reads
better in `dbt docs` and in test output than a hand-rolled query, and the
singular test is the fallback rather than the replacement.

### 5.5 Blocking-and-the-two-honest-weakenings

**This is the decision the RFC turns on.** A SQLMesh audit blocks because the
framework evaluates it as part of the model's own materialization. A dbt test
blocks under `dbt build`, which interleaves tests with models and skips
downstream models when one fails — and does **not** run at all under `dbt run`.

Spec 0041 row 5 makes the collision audit blocking and not configurable. Does a test
that a particular invocation can skip satisfy that?

**Yes, and the argument is consistency rather than indulgence.** Every schema
test bloomery emits today has exactly this property: a `not_null` on a required
column does not block `dbt run` either. If a `dbt build`-conditional check is
too weak to carry the collision audit, then it is too weak to carry the
`not_null` audits this emitter has shipped since Spec 0025 — and no one has
argued that. Refusing the merge for a property shared by every check already
emitted to this target would be a standard applied once.

What that buys has to be *stated*, not assumed, and it belongs in the operator
contract the emitted project already carries: **on dbt, bloomery's blocking
audits are blocking under `dbt build`.** That sentence is the cost of this RFC,
and writing it down is what keeps this from being a silent degradation under
Spec 0025 row 3.

### 5.6 Severity-and-why-reconcile-stays-refused

`on_fail` maps to dbt's `severity`: `fail` → `error` (the default, written
explicitly), `flag` → `warn`. The mapping is exact, and it corrects half of
`_refuse_reconcile`'s argument (§3).

**But the *disposition* is invocation-dependent in both directions, and §5.5
only found one of them.** `--warn-error` promotes every warning to an error, so
a `flag` audit — which the whole disposition vocabulary defines as "record it
and keep the row" — stops the build under that flag. That is the exact mirror
of `dbt run` skipping a `fail` audit: neither is a mapping error, and both are
the same fact about dbt, that a test's consequence is chosen by the invocation
rather than by the artifact.

So the operator contract carries **two** sentences, not one, and they belong
together because a reader who gets one and not the other has the wrong model:

> On dbt, a blocking audit blocks under `dbt build`. A flagging audit does not
> block, unless the run passes `--warn-error`, which promotes it.

SQLMesh needs neither sentence, because there the artifact carries its own
disposition (`blocking false`) and no invocation flag overrides it. Recording
the asymmetry is the point: it is the one place where bloomery's three-value
disposition model does not survive intact to a target, and it survives as far
as it does only because the operator is told where the boundary is.

`reconcile:` stays refused anyway, on the half that survives: a reconcile check
lowers to a **comparison model** plus a non-blocking audit over it. This RFC
emits no models. Lifting it means deciding what a reconcile model is on dbt,
which is a separate question with a separate answer, and folding it in here
would let one decision ride on another's argument — which is how D58 came to
carry a claim about severity it did not need.

## 6. Tests

- **A fixture per lifted refusal**, each asserting the emitted `tests/*.sql` and
  each *without* the construct compiling clean — so the test discriminates the
  construct rather than the fixture.
- **`multi_source` gains dbt to its target set.** It is the fixture Spec 0041 (phasing) (P-1)
  built and could only emit to SQLMesh; the collision audit landing on both
  targets is the assertion that D30 is actually lifted rather than routed around.
- **The two targets' audit bodies are compared, not merely both asserted.** The
  SQLMesh audit and the dbt singular test are the same SELECT modulo the model
  reference and the envelope; a test that pins each independently would pass
  through a divergence. This is the `reading-isnt-proof` shape: one contract,
  two implementations, one battery.
- **Severity round-trip**: `on_fail: flag` emits `severity='warn'`,
  `on_fail: fail` emits `severity='error'` — asserted separately, since a single
  test of one proves nothing about the other.
- **The refusals that stay** get tests proving they still fire, and naming their
  own reason rather than the lifted one. `reconcile:` is the sharp case: its
  message must stop citing the missing test surface (§3) and cite the missing
  model.
- **Both invocation modes, for both dispositions** (§5.6): a `fail` audit under
  `dbt run` and a `flag` audit under `--warn-error` are the two cases where the
  emitted disposition and the observed one differ, and the contract sentences
  are only true if someone has run them.
- Sabotage: **not** "remove `test-paths` and watch discovery break". dbt's
  default for `test-paths` is already `["tests"]`, so removing the declaration
  changes nothing about whether the tests run — an earlier draft of this line
  claimed otherwise and was wrong. Two assertions replace it, because the
  declaration and the discovery are separate claims: that `dbt_project.yml`
  states `test-paths` explicitly, which is the same self-describing-layout
  contract `macro-paths` is held to; and that the e2e tier sees a seeded
  collision actually fail `dbt build`, which is the only evidence that the file
  is a test dbt runs rather than SQL in a directory.

## 7. Docs

- The target-coverage table, wherever it states what dbt cannot do — five rows
  come out, and the operator-contract sentences from §5.5 go in.
- `pages/docs/how-to/merge-sources.md` loses its SQLMesh-only note.
- The operator contract gains the `dbt build` requirement, stated as a
  requirement rather than a recommendation.
- **No page may describe dbt as reaching parity.** Reject tables, replay,
  reconcile and Tier 3 remain refused, and a docs page that implies otherwise is
  the defect Spec 0040 (docs) names in another form.

## 8. Out of scope

- **Reject/replay on dbt** — Spec 0033 (fixed)-pipeline-order-and-lowering and D10. Models and a statement to
  run; unrelated to tests. Would change if someone designs the dbt reject
  lowering.
- **`reconcile:` on dbt** — §5.6. Needs the comparison model. Would change with
  a decision about what that model is.
- **Tier 3 Python models** — no adapter in reach runs one.
- **Test selection, tags, or `store_failures`.** dbt offers all three; none is
  needed to make a check exist, and each is a choice about *operating* the
  emitted project rather than compiling it.
- **Making the dbt target's audits blocking under `dbt run`.** Not possible, and
  §5.5 accepts it rather than working around it.

## 9. Risks

- **`dbt build` vs `dbt run` is missed by a reader**, and a project runs with its
  audits silently unevaluated. This is the RFC's real risk and §5.5 is the
  mitigation — but a sentence in a contract is weaker than a mechanism, and there
  is no mechanism available. Stated rather than solved.
- **The lifted refusals were load-bearing for something else.** Each of the five
  was written independently; this RFC claims they share one cause. If one of them
  turns out to have a second reason, lifting it ships a check that compiles and
  does not mean what it says. §6's per-refusal fixtures exist for this.
- **Test-name collisions.** A singular test's name is its filename, and it shares
  a namespace with generic tests. Audit names are already unique per project and
  constrained to `[a-z0-9_]+`, so this is a risk of the naming *scheme* rather
  than of the data — but it needs a prefix decision (D6).
- **Read as "dbt is now supported".** The most likely misreading, and it would
  undo Spec 0033 (fixed)-pipeline-order-and-lowering's honesty about partial coverage. Mitigated by §7's last
  bullet and by the refusals that stay.

## 10. About

- **Status:** 📝 Draft — design proposed, not scheduled. The trigger is a dbt
  consumer; see §12.
- **Scope:** Giving the dbt emitter the one artifact it has never had — a
  **singular test**, a `.sql` file under `tests/` whose query returns the rows
  that fail. Five separate refusals in that emitter give the same reason in
  different words: dbt's schema tests are per-column or per-model *predicates*,
  and a check that groups, joins or aggregates is none of those. A singular test
  is exactly that missing shape, and bloomery's audit bodies are already written
  in it. Touches `emit/dbt/__init__.py`, `emit/steps.py` (four refusal helpers),
  and the emitted `dbt_project.yml`. Adds no IR node, no new `ArtifactKind`, and
  no spec surface. Deliberately does **not** give dbt the reject/replay tables,
  Tier 3 Python models, or composite-key SCD2 snapshots: those need artifacts
  that are *models*, not tests, and each is refused for a reason this RFC does
  not touch.
- **Related:**
  [`src/bloomery/emit/dbt/__init__.py`](src/bloomery/emit/dbt/__init__.py)
  (the emitter and five of the refusals),
  [`src/bloomery/emit/steps.py`](src/bloomery/emit/steps.py)
  (`refuse_step_audits`, `refuse_coverage`, `refuse_mart_asserts`),
  [`src/bloomery/emit/lower/silver.py`](src/bloomery/emit/lower/silver.py)
  (`collision_audit_select`),
  [`src/bloomery/emit/sqlmesh/__init__.py`](src/bloomery/emit/sqlmesh/__init__.py)
  (the audit envelopes this mirrors), Spec 0025 (`DialectPort`, `Feature`,
  `UnsupportedByTarget`, and D3 — fail loud, never degrade silently), Spec 0033
  (dispositions, blocking audits, §5.4's target-coverage sentence), Spec 0041 row 5
  and **D30** (the collision audit, and the refusal this lifts).
- **Origin:** Spec 0041 row 30, which refused merged entities on dbt and said the
  fix "is its own change and not P2's". Writing that row down surfaced that the
  missing surface was never about the union merge.

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Phasing

**One phase.** The five refusals share a cause, and lifting them separately would
mean five changes each re-arguing the same premise. The work is D10's envelope
split first — the shared producers have to stop returning SQLMesh artifacts
before any dbt caller can use them — then a template, a path, and turning four
raises into routes. The fixtures in §6 are the bulk of it.

**Gated on a dbt consumer**, and the gate is worth naming precisely because it is
weaker than Spec 0040 (phasing) (P-2)'s or Spec 0041 (phasing) (P-2)'s. Those wait for someone to need a
feature. This waits only for someone to use **dbt at all** with an ordinary
quality declaration — one `assert:`, one `coverage:`, one merged entity. So the
question is not "does anyone want singular tests" but "does anyone target dbt",
and if the answer is yes this is already costing them.

**Not sequenced against Spec 0041 (phasing) (P-2).** They touch different things — P2 is the
quality system on a merged entity in the shared lowering, this is one emitter's
artifact set — and the only contact is D30, which this lifts and P2 does not
read.

## 13. Alternatives

- Widen `bloomery_expression_is_true` to take a whole query. Rejected because The macro exists, so this looks cheaper. Rejected: a generic test is bound to a model and a column-or-model scope by dbt's own semantics, and a "generic test" whose argument is an arbitrary SELECT is a singular test wearing a macro's clothes — with worse error messages, since a failure reports the macro rather than the check.
- Emit the checks as models with a `WHERE` that yields zero rows in the good case. Rejected because Works, and it is how some projects fake assertions. Rejected: it puts check output into the warehouse as tables, makes `dbt run` build them, and gives an operator no way to tell a check from a dataset. dbt already distinguishes the two; using the wrong one to avoid writing to a new directory is not a saving.
- Reference `dbt_utils`' `expression_is_true` and its grouped variants. Rejected because Rejected on Spec 0025 row 18's existing ground: it makes the emitted project incomplete until someone runs `dbt deps` against the network. This RFC does not reopen that.
- Refuse everything that groups, permanently, and document dbt as the row-predicate target. Rejected because The honest status quo, and the one this RFC argues against: the limitation is bloomery's, not dbt's, and a compiler that refuses a construct its target supports is describing itself rather than the target.

## 14. Questions torve recorded

- **Q-1.** **Does the singular test carry the fingerprint header?** Every other artifact does, and it is what `plan()` diffs. A `.sql` file whose first line is a comment is fine for dbt; the question is whether a test's fingerprint means anything to a reader, or is noise on an artifact nobody diffs. (settled by row 7)
- **Q-2.** **Do `not_null` and `enum` stay schema tests?** §5.4 says yes, on readability grounds. Emitting *everything* as a singular test would make one mechanism where there are two, at the cost of losing dbt's native test output. Whoever builds this should confirm the readability claim against real `dbt test` output rather than take it from here. (settled by row 4)
- **Q-3.** **Where does the operator-contract sentence live?** It is a property of the emitted project, so arguably it belongs *in* the emitted project — a comment in `dbt_project.yml` — rather than only in bloomery's docs. (settled by row 11)

## 15. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 11.** The `_OPERATOR_CONTRACT` comment says the docs page is read by whoever compiled the project and `dbt_project.yml` by whoever runs it, who may not be a bloomery user, and a unit test pins the sentence because a golden would follow it out of the file silently. Cites row 2, row 3.

This spec was moved from torve's `S-0043` at commit 2356858e; its amendments and execution landings stay in git there.
