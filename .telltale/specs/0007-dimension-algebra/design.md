# Spec 0007 — Dimension algebra

- **Status:** ✅ Complete
- **Scope:** design; change feat(semantic). Moved from torve's `S-0007`.
- **Related:** informed by Spec 0001

---

## 1. Summary

Dimensions in bloomery have no algebra, and this document gives them three declared
relations — one column determines another, a column plays a named role of a dimension,
and two columns are the same dimension — each with the rule or surface that reads it.

Measures already have an algebra: a closed vocabulary of aggregation kinds, rules about
which composes over which, and a refusal when a project claims one that is not true.
Dimensions have none. They are column names that appear in a rollup's `keep:`, in a
flatten step's `prefix:` and in a filter, and nothing in the compiler says that two of
them are related. This is deliberately a vocabulary rather than a feature: the rules that
would consume these facts are named with each relation and mostly not designed here, and
no rule lands ahead of the fact it reads. It is the dimension-side counterpart of the
measure additivity algebra, and it is larger for the reason dimensions are: they relate
to each other and values do not.

## 2. Motivation

**Hierarchy is refused at the query surface and unrepresentable at the spec surface.**
`UnsupportedHierarchy` refuses `$descendant_of` and `$ancestor_of` and tells the author
to model hierarchy as flattened level columns on the mart. They do — and the resulting
`city`, `state` and `country` columns carry no declared relation, so the advice produces
exactly the shape nothing can reason about.

**A rollup's `keep:` is a set of names with no meaning attached.** `RollupMart.keep` is
the parent's columns a rollup groups by, and R013 asks one question about the *measure*
over the dropped columns. A rollup keeping `state` while dropping `city` is a
**coarsening** — its groups are unions of the parent's. A rollup keeping `sku` while
dropping `city` is a different question entirely. The two are indistinguishable to every
rule in the registry.

**A prefix is a naming device, not a role.** `ViaStep.prefix` is mandatory and
disambiguates columns, so a mart with a billing address and a shipping address gets
`billing_region` and `shipping_region`. Nothing says both are `region`. `DateRoleStep` is
the one place a *role* is declared, and it is date-only: `{date: order_date, role:
ordered}` expanding to `ordered_day` … `ordered_year`. Dates got the concept; every other
dimension got a string prefix.

**Multi-project composition makes this worse, and soon.** A platform project exporting
`customer` and a domain project joining to it will each carry a `region`, and the composed
graph will have two. The export list is a set of names; nothing says a name means the same
thing on both sides. A dimension algebra is what a conformed dimension would be declared
in, and the first conformed-dimension bug will be a cross-project one — the worst place to
meet it.

## 3. Current state

**Implemented (2026-09-28).** Every phase landed through #142 and #209; the landing records
under `execution/` are the evidence, and `implementation: complete` above is the
status. What follows is the state as the design was accepted, kept as written.

**Nothing in this document has landed.** No phase of it has been executed: `determines:`,
`role_of:` and `same_as:` appear nowhere under `src/bloomery/`, and R020 and R021 are
names with statements and no code. `RULES` holds seventeen rules and the next free
identifier is R018. The only task log that names this design is the one that authored it
alongside two sibling documents; it carries no divergence entries, because that work
authored specs and executed none.

What exists, verified against the tree:

| What exists | Where | What it does not say |
|---|---|---|
| `DimensionRef(dimension, role)`, whose `qualified` gives `ordered_date` | `src/bloomery/ir/nodes.py` | anything relating two dimensions |
| `DateRoleStep{date, role}` | `src/bloomery/spec/marts.py` | that a non-date dimension can play a role |
| `ViaStep.prefix`, mandatory | `src/bloomery/spec/marts.py` | that two prefixes of one relationship are two roles of one dimension |
| `RollupMart.keep`, at least one and each named once | `src/bloomery/spec/marts.py` | whether the kept set is a coarsening of the parent's |
| R013 — a mart's measure is re-aggregable over the dimensions a rollup of it drops | `src/bloomery/semantic/proof.py` | anything about the dropped dimensions' own structure |
| `UnsupportedHierarchy`, with its remediation | `src/bloomery/errors.py` | how a flattened hierarchy's levels relate once flattened |

**The measure side, for contrast.** R008 and R011 through R017 reason about measures,
aggregation kinds and time frames; R001 through R007 compose functional dependencies
**between entities**, and `src/bloomery/semantic/closure.py` keys them on the determined
reference's entity, so a determination *between two columns of one entity* has no home in
them. Read the seventeen summaries and a dimension is the object of two — R013's dropped
columns, R015's own dimension — and the subject of none. The asymmetry is not a decision
anybody recorded; it is what happens when the pressure to reason about measures arrives
first.

**A determination relation already exists one level up and is not reusable here.** R005
and R006 compose functional dependencies between *entities* and their keys. `city → state`
is the same mathematics between two *columns of one entity*, and the existing machinery is
keyed on entity grain rather than on columns, so the shape does not carry over without a
new fact.

## 4. Goals / Non-goals

**Goals**

- An author can declare that one dimension column determines another.
- An author can declare that a column plays a named role of a dimension, for any dimension
  and not only a date.
- An author can declare that two columns are the same dimension.
- Each fact has at least one named consequence — a refusal that becomes possible, or a
  proof that becomes constructible. A fact with no consumer is not added.
- Existing projects compile unchanged. Every relation here is optional and additive.

**Non-goals**

- **Dimension tables as first-class relations.** A conformed dimension materialized once
  and referenced everywhere is a build-shape change; this is about facts, not about what
  is emitted.
- **Slowly-changing dimension storage.** That design owns it and it is orthogonal: a
  versioned dimension still has levels and roles.
- **Reviving `$descendant_of`.** A declared hierarchy does not make a recursive filter
  portable, which is why the query vocabulary refused it. The refusal stands and gains a
  better remediation, not an exemption.
- **Inferring any of it.** Not from names, not from cardinality, not from the data.
- **Solving the distinct-count corpus case.** A distinct count is not additive over a
  coarsening either — a customer who buys in two cities is one customer and two city-level
  counts. Determination gives disjointness of *groups*, which is not what a distinct count
  needs. Saying so here stops a plausible-sounding claim from being made later.

## 5. Design

### 5.1 Determination

```yaml
entities:
  order:
    fields:
      city:    {type: string, determines: [state]}
      state:   {type: string, determines: [country]}
      country: {type: string}
```

One column determines another when each value of the first corresponds to exactly one
value of the second. It is declared on the **determinant**, transitively closed by the
compiler, and refused on a cycle.

It is a claim about the data that bloomery cannot check and does not try to — the same
posture as a declared `many_to_one`, which R002 already reads and which is the closest
existing relation and the one this is modelled on. A wrong `determines:` produces a
wrong rollup with full compiler blessing, which the risks say plainly.

### 5.2 Roles-for-any-dimension

```yaml
flatten:
  - {via: billing_address,  prefix: billing,  role_of: address}
  - {via: shipping_address, prefix: shipping, role_of: address}
```

`role_of:` names the dimension a prefixed column family is a role of. `DateRoleStep`
becomes the special case it always was — a date's roles expand to buckets, which is a
date-specific elaboration of a general idea — rather than the only case.

The prefix stays and stays mandatory: it is what keeps the emitted columns distinct,
and the marts design already refused an empty one. `role_of:` adds what the prefix
never carried, which is what the two prefixes have in common.

### 5.3 Conformance

```yaml
marts:
  orders:
    flatten:
      - {via: customer, prefix: customer, role_of: party}
  tickets:
    flatten:
      - {via: reporter, prefix: reporter, role_of: party, same_as: orders.customer}
```

Two roles are the same dimension when they draw from the same value set. Within a
project this is mostly derivable — two roles of one `role_of:` are conformed by
construction — so `same_as:` exists for the case that is not: two columns reaching the
same dimension by different relationships, and, once multi-project composition lands,
a local dimension conformed with an imported one.

**This is the relation most likely to be cut.** The phasing puts it last precisely
because the in-project case is derivable and the cross-project case has no consumer
until composition reaches its emitted-reference phase.

### 5.4 What-each-fact-buys

A fact with no consumer is not added, so each relation is listed with the rule that
would read it. **Every rule below is named, not designed** — that is what makes this a
vocabulary document and what the phasing is built around.

| Fact | Consumer | What becomes possible |
|---|---|---|
| `determines:` | **R020** — a rollup that keeps a determinant of every dropped dimension is a coarsening | The `state`/`city` rollup gets a proof the `sku`/`city` one does not. Today R013 grades both on the measure alone. |
| `determines:` | the spec differ's impact report | Changing `city` reaches the `state` rollup built over it. Today they are unrelated nodes and the report says nobody. |
| `determines:` | `UnsupportedHierarchy`'s remediation | The refusal can name the declared levels instead of telling an author to flatten and then saying nothing about the result. |
| `role_of:` | **R021** — two roles of one dimension are comparable | A filter, a join predicate or an assertion across `billing_region` and `shipping_region` has a warrant. Today it is two strings. |
| `role_of:` | the emitters | A role-playing non-date dimension can emit one shared dimension in Cube and MetricFlow rather than two unrelated column families. |
| `same_as:` | multi-project composition | A downstream project's `region` conformed with the platform's. Nothing else needs it, which is why it is last. |

## 6. Tests

- **Unit:** `determines:` parses, closes transitively, refuses a cycle, and refuses naming
  a field the entity does not declare. `role_of:` and `same_as:` parse and refuse dangling
  names. These land in `tests/unit/test_spec/test_entity.py`,
  `tests/unit/test_spec/test_catalog.py`, `tests/unit/test_spec/test_marts.py` and
  `tests/unit/test_marts/test_flatten.py`.
- **Semantic:** R020 proves a coarsening and refutes a rollup that keeps no determinant of
  a dropped dimension; R021 proves two roles comparable and refutes two unrelated columns.
  `tests/unit/test_semantic/test_proof.py` and `tests/unit/test_semantic/test_rollup.py`.
- **Corpus:** no existing case converts. A new case is needed — *a rollup that keeps
  `state` and drops `city` alongside one that keeps `sku`* — and it belongs in the semantic
  bug corpus before it belongs here.
- **Golden:** a role-playing non-date dimension in the Cube and MetricFlow artifacts,
  because the emitter row of the consumer table is the only consequence visible in output.
  `tests/golden/test_cube.py` and `tests/golden/test_metricflow_manifest.py`.
- **Not tested:** that a declared `determines:` is true. It cannot be; it has the same
  standing as a declared `many_to_one`, and the risks say so where a reader meets it.

## 7. Docs

- A concepts page on dimensions as such. There is currently none — dimensions are
  described where marts, rollups and role-playing dates are described, which is three
  partial accounts.
- `UnsupportedHierarchy`'s remediation is rewritten once there is something better to say
  than "flatten it".
- The rollup how-to gains the coarsening distinction, which is the consequence an author
  will actually feel.

## 8. Out of scope

- **A `dimension:` document kind.** Tempting and larger: dimensions declared once,
  centrally, the way metrics are. This design attaches facts to columns where they already
  live. A central document is the escape hatch if per-column declarations prove unwieldy —
  named and not built.
- **Ragged and skip-level hierarchies.** A geography where some countries have no state is
  a real modelling problem and `determines:` states nothing about totality. Deliberately
  excluded rather than half-handled.
- **Aggregate navigation.** Answering a `state`-grain query from a `city`-grain mart by
  aggregating on the fly is the classic payoff of a hierarchy, and a planner change rather
  than a vocabulary one.
- **Dimension-level security.** The grants design is per relation; per level is a
  different design.

## 9. Risks

- **A wrong `determines:` is invisible and consequential.** It produces a rollup proof
  that does not hold, which is a wrong number with a proof attached — worse than no proof.
  It has exactly the standing of a declared `many_to_one`, which is the precedent that
  makes it acceptable and also the precedent for how loudly the docs must say it.
- **Three relations is a lot of vocabulary for facts with few consumers today.** Two of
  the six consumers named are future rules and one is a future design. The mitigation is
  the phasing order and the honest admission that `same_as:` may never be needed, which
  row 8 records as open.
- **It reads as OLAP nostalgia.** Hierarchies and conformed dimensions are Kimball
  vocabulary, and a reviewer may read the whole document as importing a modelling
  tradition rather than solving a problem. The four pointers into the tree in the
  motivation are the answer, and the document has to lead with them rather than with the
  vocabulary.
- **The large-and-unscheduled combination rots.** A vocabulary nobody executes goes stale
  while looking authoritative. The source document's status line says not scheduled and
  should keep saying so until a consumer is scheduled first; this document stays a draft
  for the same reason.

## 10. Provenance

This document is a backfill of `rfcs/0076-dimension-algebra.md`, carried across into
the specification corpus without redesign. That document's status line reads
**Draft — not scheduled**, and its index row in `rfcs/INDEX.md` says the same. Its
eight decision rows are carried here one for one with the grades its own table gives
them: rows 1 to 3 `LOCKED`, rows 4 and 5 `ASSUMED`, rows 6 to 8 `OPEN`. Only `paths`
and `consequence` are new, and both are read from the working tree rather than
invented; nothing has been re-graded and no row has been added.

**No phase of it has landed, so nothing is dropped from the phasing.** Its three
phases — the determination relation with R020, the general role with R021, and
conformance — are all carried as mintable units. `git log` over the paths those phases
name shows the last landings there belonging to other designs: the ratio-over-one-row-set
work and the declared-source-timezone work, neither of which touches this vocabulary.

The source document names four related designs the corpus does not yet hold: the
measure additivity algebra, the marts and role-playing dates design, the rollup marts
design and the query vocabulary, all four retired on landing and readable at the
commits `rfcs/RETIRED.md` names. Multi-project composition and the semantic bug corpus
are named for sequencing. None of them is cited as an identifier here, because none of
them is in this corpus; where the argument needs one it is named in prose instead.

## 11. Alternatives

- Declare hierarchy as an ordered list on the mart — `levels: [country, state, city]`. Rejected because A hierarchy is a property of the *entity's* columns, not of a mart that happens to carry them, so the same fact would be restated on every mart and the restatements would disagree. A list also cannot express a column determining two others independently: a `postcode` determining both `state` and `delivery_zone` is a lattice, and a list is exactly the shape that makes a lattice unrepresentable.
- Infer determination from the data — one `GROUP BY` answers it exactly. Rejected because An inference is indistinguishable from a declaration once written down, and this one would be inferred from *one* load of a source that happens not to have a counterexample yet. Refused by row 1, and by the compiler's standing refusal to read data at compile time.
- Reuse the entity relationship vocabulary — model `city` and `state` as entities with a declared `many_to_one` and let R002 do the work. Rejected because Genuinely tempting, because the mathematics is identical and the rules exist. It forces a dimension to be an entity with a grain, a key and a mapping, which is a large modelling tax for a fact about two columns, and it would make every hierarchy level a node in the lineage graph: a project with a five-level geography would gain five entities nobody builds. Refused by row 3.
- Do nothing, and let `keep:` mean whatever it means. Rejected because Defensible — no wrong number is currently attributed to this gap, unlike the two sibling designs it was written beside. What argues against it is composition: two projects' dimensions are composed by name alone, so the first conformed-dimension bug will be a cross-project one.

## 12. Questions torve recorded

- **Q-1.** Whether `determines:` belongs on the entity model or on the catalog's canonical field. A canonical field is shared across mappings and a determination is a property of the values rather than of a feed, which argues for the catalog; the entity model is where fields are otherwise described. (settled by row 6)
- **Q-2.** Whether R020 should require a determinant of every dropped dimension, or merely prove more when one is present. Requiring it refuses today's legal rollups; proving more leaves the `sku`/`city` rollup exactly where it is, which may be the honest answer. (settled by row 7)
- **Q-3.** Whether two roles of one dimension are conformed by construction or need `same_as:` anyway. The conformance section assumes the former, which is what makes `same_as:` small; if it is wrong, `same_as:` becomes the primary relation and the phasing order inverts. (settled by row 8)
- **Q-4.** What a date is under this vocabulary. `DateRoleStep` already does roles and the date dimension already has levels — `day`, `month` and `year` are a declared hierarchy in all but name. Whether the general vocabulary absorbs it or sits beside it is a real choice, and absorbing it touches every existing project. (settled by row 5)

## 13. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** Carried from row 1 of the source document, which grades it `LOCKED` and takes the same posture the declared-source-timezone design takes for a zone. It also rests on the compiler's own purity boundary, which is what makes an inference impossible to write here without crossing a line that is already defended.
- **Row 2.** Carried from row 2 of the source document, which grades it `LOCKED`. It is the reason the phasing is ordered by consumer rather than by how easy each relation is to build.
- **Row 3.** Carried from row 3 of the source document, which grades it `LOCKED`. The existing composition rules key on the determined reference's entity, so the reuse is not merely unattractive — it does not fit without changing what those rules are keyed on.
- **Row 4.** Carried from row 4 of the source document, which grades it `ASSUMED`. The trade is stated in the alternatives rather than left to be rediscovered by whoever builds it.
- **Row 5.** Carried from row 5 of the source document, which grades it `ASSUMED`. Q-4 is the question this row answers provisionally, and the two move together.
- **Row 6.** Carried from row 6 of the source document, which grades it `OPEN`; Q-1 states the same question in the document's own words.
- **Row 7.** Carried from row 7 of the source document, which grades it `OPEN`; Q-2 states the same question. The coarsening corpus case the tests section asks for is what settles it.
- **Row 8.** Carried from row 8 of the source document, which grades it `OPEN`; Q-3 is the question whose answer decides it. row 2 is why an unneeded relation is dropped rather than landed.

## 14. Phasing

- **P1 — Determination and the coarsening proof.** Add `determines:` to the field vocabulary — declared on the determinant, transitively closed by the compiler, refused on a cycle and refused when it names a field the entity does not declare — and the one rule that reads it, R020: a rollup that keeps a determinant of every dropped dimension is a coarsening, so its groups are unions of the parent's. This is the only relation with a consumer that exists today, over a rollup vocabulary that is already shipped, which is why it goes first and why it is worth doing alone: if nothing else here is ever built, `determines:` plus R020 still closes the gap the motivation opens with — a rollup that coarsens proving more than one that merely drops. The relation and the rule are the whole of this phase; the two other surfaces that could read the new fact — the spec differ's impact report and `UnsupportedHierarchy`'s remediation — are named consequences and not work here, and the remediation rewrite is a docs change that follows rather than leads. row 6 is the open question this phase settles first, because where the field lives decides where the parse, the cycle refusal and the closure live; row 7 is settled by building R020 against a real rollup. Scope: `src/bloomery/spec/entity.py`, `src/bloomery/spec/catalog.py`, `src/bloomery/semantic/closure.py`, `src/bloomery/semantic/proof.py`, `src/bloomery/semantic/rollup.py`, `tests/unit/test_spec/test_entity.py`, `tests/unit/test_spec/test_catalog.py`, `tests/unit/test_semantic/test_closure.py`, `tests/unit/test_semantic/test_proof.py`, `tests/unit/test_semantic/test_rollup.py`. Acceptance: `uv run pytest tests/unit/test_spec/test_entity.py tests/unit/test_spec/test_catalog.py tests/unit/test_semantic/test_closure.py tests/unit/test_semantic/test_proof.py tests/unit/test_semantic/test_rollup.py -q`; `uv run mypy src`.
- **P2 — A role for any dimension.** Generalize the role: `role_of:` on a flatten step names the dimension a prefixed column family is a role of, for any dimension and not only a date, with `DateRoleStep` kept beside it as the special case whose roles expand into buckets. The prefix stays mandatory — it is what keeps the emitted columns distinct — and `role_of:` adds what the prefix never carried, which is what two prefixes have in common. R021 is the rule that reads it: two roles of one dimension are comparable, so a filter, a join predicate or an assertion across `billing_region` and `shipping_region` has a warrant where today it has two strings. The emitters are the visible half and the only consequence of this document that reaches an artifact — a role-playing non-date dimension emits one shared dimension in Cube and MetricFlow rather than two unrelated column families — so the golden artifacts are where this phase is judged as much as the unit tier. row 5 is what keeps the date path intact: the general role is additive beside `DateRoleStep`, and a project that compiles today compiles unchanged. Scope: `src/bloomery/spec/marts.py`, `src/bloomery/ir/nodes.py`, `src/bloomery/marts/flatten.py`, `src/bloomery/semantic/proof.py`, `src/bloomery/emit/**`, `tests/unit/test_spec/test_marts.py`, `tests/unit/test_marts/**`, `tests/unit/test_semantic/test_proof.py`, `tests/unit/test_emit/**`, `tests/golden/**`. Acceptance: `uv run pytest tests/unit/test_spec/test_marts.py tests/unit/test_marts/test_flatten.py tests/unit/test_semantic/test_proof.py tests/unit/test_emit/test_cube.py tests/unit/test_emit/test_metricflow.py tests/golden/test_cube.py tests/golden/test_metricflow_manifest.py -q`; `uv run mypy src`. Waits on P1.
- **P3 — Conformance between two roles.** Add `same_as:` on a flatten step, naming another mart's role that draws from the same value set, and refuse a dangling name. This phase runs only if row 8 resolves that the relation is needed: the in-project case is derivable from `role_of:` and the cross-project case has no consumer until multi-project composition reaches the phase that emits a reference across a project boundary. It is last for that reason and is the relation most likely to be cut, which row 2 makes an outcome rather than a failure — a fact whose consumer never arrives is dropped rather than landed, and this document can complete on its first two phases. Scope: `src/bloomery/spec/marts.py`, `tests/unit/test_spec/test_marts.py`. Acceptance: `uv run pytest tests/unit/test_spec/test_marts.py -q`; `uv run mypy src`. Waits on P2.
- **P4 — R021 reaches the compile.** Implement row 9. Phase 2 landed `role_of:` with the two consumers that read it as metadata and R021 as a library call (`prove_comparable`) no compile path asks; the first attempt found that no surface for an author-written two-column predicate exists, and row 9 names one. `MetricFilter` gains `column:` — a `DimensionName` of the same mart — exclusive with `values:` and admitted with `=` and `!=` only; the grammar refuses both keys, neither, or another operator with `column:`. `MetricFilterIR` carries the column, so `bloomery_ir_version` moves and every fingerprint with it. The metrics guard (`_check_filter`) asks R021 for every `column:` filter with the mart's `role_of` map: a proof admits the filter and joins the plan's derivation, so `bloomery explain` shows the warrant; a refutation — two columns with no declared roles, or roles of different dimensions — refuses with R021's own remediation. The predicate lowering renders `dimension op column` for every target that renders metric filters; where a target cannot spell a column-to-column filter it is refused by name, never approximated. The structural join `mart_select` emits from `MartJoinIR.on` stays what it is, the relationship's own key equality, out of R021's scope and pinned so by a test. The semantic corpus gains the case comparing `billing_region` to `shipping_region` under both declarations; the docs' metric filter grammar carries the form. Scope: `src/bloomery/spec/metrics.py`, `src/bloomery/ir/nodes.py`, `src/bloomery/resolve/build.py`, `src/bloomery/guardrails/metrics.py`, `src/bloomery/semantic/proof.py`, `src/bloomery/planner/explain.py`, `src/bloomery/planner/request.py`, `src/bloomery/planner/coverage.py`, `src/bloomery/planner/policy.py`, `src/bloomery/planner/metricflow_planner.py`, `src/bloomery/emit/lower/__init__.py`, `src/bloomery/emit/lower/marts.py`, `src/bloomery/emit/lower/predicates.py`, `src/bloomery/emit/cube/__init__.py`, `src/bloomery/emit/metricflow/__init__.py`, `src/bloomery/plan/diff.py`, `pages/docs/reference/spec-schemas.md`, `pages/docs/how-to/plan-a-metric-request.md`, `pages/docs/concepts/what-bloomery-proves.md`, `tests/unit/test_spec/test_metrics.py`, `tests/unit/test_guardrails/test_metrics.py`, `tests/unit/test_semantic/test_proof.py`, `tests/unit/test_planner/test_filters.py`, `tests/unit/test_planner/test_metricflow_planner.py`, `tests/unit/test_emit/test_cube.py`, `tests/unit/test_emit/test_metricflow.py`, `tests/unit/test_ir/**`, `tests/fixtures/semantic_corpus/**`, `tests/golden/**`. Acceptance: `uv run pytest tests/unit tests/golden -q`; `uv run mypy src`. Waits on P2.

This spec was moved from torve's `S-0007` at commit 2356858e; its amendments and execution landings stay in git there.
