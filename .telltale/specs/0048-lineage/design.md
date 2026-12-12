# Spec 0048 — Lineage

- **Status:** ✅ Complete
- **Scope:** design; change feat(resolve). Moved from torve's `S-0048`.
- **Related:** none

---

## 1. Summary

`resolve()` builds a complete dependency DAG on every call — source columns, entity
fields, canonical fields, metrics and steps, with labelled edges — uses it for cycle
detection, availability and reachability, and then throws away everything except its
topological order. `Graph`, `Edge` and `build_graph` are not exported; a caller holding a
`Resolution` gets `topo_order: tuple[Node, ...]`, which is every node in dependency order
**with no edges**, so the one question the structure exists to answer cannot be asked of
it.

This RFC adds `lineage(graph, node, direction)`, returning the **reachable sub-DAG** —
nodes and labelled edges — rather than enumerated paths, plus a `Lineage` value, a
`Resolution.graph` field, and a `bloomery lineage` subcommand. It adds no traversal the
compiler needs; every consumer is external.

## 2. Motivation

**The graph is already correct and nobody can read it.** Confirmed against the current
tree:

- `bloomery.__all__` exports `Node` and `NodeKind` — the two types you would use to *name*
  a position in the graph — and does **not** export `Graph`, `Edge` or `build_graph`. So
  the public surface hands out coordinates for a space it does not hand out.
- `Resolution.topo_order` is `tuple[Node, ...]`. A caller can see that
  `source.shopify__order_lines.$.total` precedes `metric.gross_revenue` and cannot see
  whether one has anything to do with the other.
- Measured on the fixture corpus: `ecom_basic` is 21 nodes and 16 edges; `identity_resolution`
  is 22 nodes and 21 edges. These are small, complete, and rebuilt on every `resolve()`.

**Three questions have no answer today, and each has a real caller.**

1. *Where does this metric come from?* A wrong number is debugged by walking back to the
   source columns that feed it. Today that walk is done by hand across mapping documents
   and the catalog.
2. *What breaks if I change this source column?* A source migration wants the blast radius
   before it starts. `plan()` answers what changed *after* an edit; nothing answers what
   *would*.
3. *Why is this metric unreachable, in full?* `compute_reachability` already answers a
   restricted form — `missing` names unavailable leaves and `via` names the blocked
   metrics between here and them (Spec 0022 row 3). That is a real traversal, and it is
   **negative-only**: it exists for blocked metrics, names only blocked intermediates, and
   goes silent the moment the metric is reachable. The general form is the same walk
   without the filter.

**The cost is low precisely because the hard parts are done.** Cycle detection runs before
any of this, on the same graph, and raises — so a traversal cannot fail to terminate and
does not need a visited-set for correctness, only for efficiency. Determinism is already
guaranteed by construction: `Graph.nodes` is sorted by name and `Graph.edges` by
`(src, dst, label)` (Spec 0020 (ordering)-rules). There is no new correctness argument to make. This is
the good-candidate property — the design work is choosing the **shape of the answer**, not
building the structure.

## 3. Current state

Verified against the tree, not from memory.

**The graph.** `build_graph(project, catalog, metrics) -> Graph` in
[`resolve/graph.py`](src/bloomery/resolve/graph.py). `Graph` is
`(nodes: tuple[Node, ...], edges: tuple[Edge, ...])`, both explicitly sorted. `Node` is
`(kind: NodeKind, name: str)` where `name` is a dotted id pinned by tests because it
reaches `CircularDerivation` messages. Four of the five kinds prefix it with the kind —
`source.`, `canonical.`, `metric.`, `step.` — and `ENTITY_FIELD` does not: its id is
`<entity>.<field>`, so `order_item.unit_price` is a whole node name and not a suffix.
Five kinds: `SOURCE_COLUMN`, `ENTITY_FIELD`, `CANONICAL_FIELD`, `METRIC`, `STEP`. `Edge` is `(src, dst, label)`,
pointing **dependency → dependent**.

**The edge-label vocabulary is wider than the code says.** `Edge.label`'s comment reads
`"direct" | "recipe:<id>" | "requires" | "requires_metrics" | "canonical"`. Compiling all
22 loadable fixtures and collecting every label actually emitted gives:

```
canonical, direct, recipe:<id>, requires, requires_metrics, step_input, step_output
```

`step_input` and `step_output` arrived with Spec 0034's `STEP` node and the comment was not
extended. This is a stale comment rather than a defect — no code switches on the list — but
lineage **is** the first reader that must handle every label. Fixing the comment is part of
this change.

**The corpus does not enumerate the shapes, and §5.3's table is read off the builder
instead.** `_step_edges` emits `step_input` at *three* sites, and the fixture corpus
reaches one of them: `identity_resolution` is the only project wiring a step, and it wires
a single step, so every `step_input` edge in the corpus is `entity field → step`. The
other two are `step → step` — a binding naming another step's output, which the function's
own docstring calls "exactly the common case (one step feeding another)", and a
self-referencing binding, which emits a deliberate self-edge so that cycle detection has
something to find.

Reading `_mapping_edges` the same way turns up an eighth **label**, not merely an eighth
shape: a field bound to a Tier 1 `sql_macro` is labelled `step:<ref@version>`, the
non-recipe arm of the same `ALIAS_BOUND` branch that produces `recipe:<id>`. No fixture
declares one, so it appears in no measurement of the corpus at all.

Both omissions have one cause, and it is the method rather than the reading: a vocabulary
compiled from fixtures can only contain what some fixture exercises. §5.3 is therefore
derived from reading the two builders, the corpus is a witness to it rather than its
source, and §6's guard is keyed on the `(label, src kind, dst kind)` triple rather than on
the label alone.

**The traversals that exist.** `toposort(graph)` in `resolve/order.py`;
`available_canonicals(graph)` in `resolve/reach.py`, a single filter over `canonical`
edges; and `compute_reachability`'s memoised `blockage()`, which is a genuine recursive
walk over `requires_metrics` — the closest thing to lineage in the tree, and negative-only
as §2 describes.

**Provenance is computed twice, from two sources, and they agree.**
`_field_provenance(project)` in `resolve/resolution.py` walks the **project's mappings**,
not the graph, and produces one `FieldProvenance` per `(entity, field)` with kind
`DIRECT | NATIVE | RECIPE`. The graph encodes the same fact in its edges: a `recipe:<id>`
incoming label is `RECIPE`, an outgoing `canonical` edge is `DIRECT`, and its absence is
`NATIVE`. Measured across the corpus: **146 entries, 146 agreements, 0 mismatches.** They
are two accounts of one fact that happen to match today, which §5.2 and §9 treat as a risk
to pin rather than a duplication to remove here.

**Cycles raise first.** `resolve()` runs `toposort` before reachability, so everything
downstream of it — including anything this RFC adds — runs on an acyclic, reference-clean
graph. That is what makes the traversal's termination argument free.

**No lineage surface exists.** `bloomery explain` is the *metric query planner* — it emits
SQL and a query explanation for a `MetricRequest` — and has nothing to do with the
dependency DAG. `bloomery resolve` prints `SpecEvidence`, which carries reachability and
refusals and, under Spec 0047 row 8, will carry field-level `provenance`. Neither carries an
edge.

## 4. Goals / Non-goals

**Goals**

**Goals**

- Answer "what does X depend on" and "what depends on X" for any node in the DAG, with the
  **labels** that say *how* — a lineage without labels is connectivity, and connectivity
  does not distinguish a direct mapping from a recipe.
- Return a value, not a rendering. The same discipline as Spec 0047: the report is data, and
  the CLI is one consumer of it.
- Stay a pure function over a graph that is already built. No I/O, no new inputs, no
  ambient nondeterminism, sorted tuples out (Spec 0020).
- Make the existing `Graph` and `Edge` types public, since a traversal that returns a
  sub-DAG is unusable if its return type is private.

**Non-goals**

- **Not column-level lineage inside SQL.** A recipe body is arbitrary SQL and a step is an
  opaque implementation; parsing either to find which input column reached which output
  column is a different project with a different failure mode. The graph's granularity is
  the granularity of the answer. Named in §8 as the escape hatch.
- **Not runtime or data lineage.** This is lineage of the *spec*, computed without touching
  a warehouse. What actually ran is the engine's business — SQLMesh and dbt both keep their
  own.
- **Not a replacement for `plan()`.** `plan()` compares two compiled projects and
  classifies what changed; lineage says what is connected in one. "What would break" and
  "what did change" are different questions and both are worth having.
- **Not a visualisation.** No DOT, no Mermaid, no HTML. A caller with the sub-DAG can
  render it however it likes; shipping one renderer means owning its taste forever.

## 5. Design

### 5.1 The-traversal-returns-a-sub-dag-not-paths

```python
class Direction(StrEnum):
    UPSTREAM = "upstream"      # follow edges dependent -> dependency
    DOWNSTREAM = "downstream"  # follow edges dependency -> dependent
    BOTH = "both"          # P2 — its return shape is D4, still open


@dataclass(frozen=True, slots=True)
class Lineage:
    """The sub-DAG reachable from ``root`` in ``direction`` (Spec 0048 row 1)."""

    root: Node
    direction: Direction
    nodes: tuple[Node, ...]   # sorted by name; includes root
    edges: tuple[Edge, ...]   # sorted by (src.name, dst.name, label)
    truncated: bool = False   # True iff max_depth cut the walk short


def lineage(
    graph: Graph,
    root: Node,
    direction: Direction = Direction.UPSTREAM,
    *,
    max_depth: int | None = None,
) -> Lineage: ...
```

**The load-bearing choice is sub-DAG over paths.** A DAG's path count is exponential in
its width: a metric requiring three canonical fields, each mapped from four mappings, has
64 root-to-leaf paths through twelve edges. Returning paths makes the output size a
property the caller cannot predict from the graph size; returning the reachable sub-DAG
bounds it by the graph itself — at worst every node and every edge, which for the measured
corpus is 21 nodes and 16 edges. A caller that genuinely wants paths enumerates them from
the sub-DAG under its own budget, which is where a budget belongs.

`truncated` exists because `max_depth` is the one way this can return a *partial* answer,
and a partial answer that does not say so is the failure Spec 0039 row 5 is about: an empty
result must never be readable as "nothing found" when it means "we stopped looking".

**The depth boundary, stated so two implementations cannot disagree.** The root is at
depth **0**. `max_depth=N` includes every node at distance ≤ N from the root, and every
edge whose *both* endpoints are included — an edge to a node at depth N+1 is not in
`edges`, because a `Lineage` whose edges name nodes it does not carry is not a sub-DAG.
`max_depth=0` therefore returns `nodes=(root,)` and `edges=()`. `truncated` is `True` iff
at least one edge was dropped for depth, so `max_depth=0` on a root with no lineage in
that direction is `truncated=False` — the same empty result the unbounded call gives, and
honestly not a truncation. A **negative** `max_depth` is a `ValueError`, not an empty
result: there is no depth below the root, so the caller has asked for something with no
answer rather than for nothing.

**Termination is free and stated anyway.** Cycles raise in `toposort` before this can run,
so the walk terminates on graph structure alone; the visited set is there for complexity,
not correctness. Stating it matters because a future caller may want lineage on a graph
that has *not* been through `resolve()` — see D5.

### 5.2 The-boundary-with-rfc-0030-s-provenance

Spec 0047 row 8 restores `provenance: tuple[FieldProvenance, ...]` to `SpecEvidence`: one
record per `(entity, field)` saying whether it is `DIRECT`, `NATIVE` or `RECIPE`, with the
recipe id. That is **one hop, every field, flat**. This RFC is **many hops, one node,
walked**. They are not the same product and neither subsumes the other:

- A chooser deciding what to record next wants the flat table — it asks "which fields have
  no recipe", never "walk me back from this metric".
- A debugger wants the walk — it has one wrong number and needs the chain, not a census.

**They stay separate, and a test pins that they agree** (§6). The alternative — deriving
`_field_provenance` from the graph and deleting the second account — is the right long-term
shape and is **out of scope here** (§8): Spec 0047 row 8 is a live, ungraded-by-this-document
decision, and re-deciding another RFC's row from inside this one is exactly what the
corpus's amendment rules forbid. What this RFC does instead is make the duplication
*visible and checked*, so whoever unifies them later starts from a green test rather than
from an assumption.

### 5.3 Every-label-is-handled-and-the-vocabulary-is-closed-here

The traversal does not switch on labels — it follows edges — but it **carries** them, and
§3 showed the documented list is short by two. This RFC closes the vocabulary in one place:

| Label | From → To | Means |
| --- | --- | --- |
| `direct` | source column → entity field | a mapped field, no recipe |
| `recipe:<id>` | source column → entity field | a validated catalog recipe, id recorded |
| `step:<ref@version>` | source column → entity field | a field computed by a Tier 1 `sql_macro` (Spec 0034 row 50) — parameterised like `recipe:`, and in no fixture |
| `canonical` | entity field → canonical field | the field links to a catalog canonical |
| `requires` | canonical field → metric | a metric's leaf requirement |
| `requires_metrics` | metric → metric | a metric composed of metrics |
| `step_input` | entity field → step | a step reading a mapped entity, whole |
| `step_input` | step → step | a step reading another step's output — or, as a self-edge, a self-referencing binding |
| `step_output` | step → entity field | a step's declared output |

`Edge.label`'s comment is corrected to match, and §6 pins the *triples* so the next label
— or the next shape of an existing label — fails a test instead of a reader.

The `step → step` self-edge is a cycle, so `toposort` raises on any project that produces
one and `lineage()` never sees it (D5). It is in the table because the table describes what
`_step_edges` builds, and a reader who meets one while debugging a `CircularDerivation`
should find it named here.

### 5.4 Resolution-carries-the-graph

```python
@dataclass(frozen=True, slots=True)
class Resolution:
    reachable_metrics: tuple[str, ...]
    unreachable_metrics: tuple[UnreachableMetric, ...]
    provenance: tuple[FieldProvenance, ...]
    topo_order: tuple[Node, ...]
    graph: Graph                          # new, no default (D2)
```

`resolve()` passes it from the build it already does, rather than calling `build_graph`
a second time:

```python
    graph = build_graph(project, catalog, metrics)
    ...
    return Resolution(..., topo_order=topo_order, graph=graph)
```

That the field has no default makes this construction mandatory rather than optional,
which is the point of D2: a `Resolution` carrying a graph that disagrees with the one its
reachability came from is not a state worth being able to represent.

The graph is built on every `resolve()` today and discarded. Keeping it is a field
assignment, not a computation, and it is what makes `lineage()` reachable from the public
API without a second `build_graph` call that could — with a different catalog argument —
build a *different* graph than the one the reachability answer came from.

`topo_order` stays. It is derivable from `graph` but it is a **published** field with
callers, and Spec 0022 row 6 names it as part of the resolve stage's product; deriving it away
is a breaking change for a benefit this RFC does not need.

### 5.5 Cli

```
bloomery lineage <node-id> [--direction upstream|downstream|both] [--max-depth N]
                           [--format text|json] [-d DIR] [--catalog PATH]
```

`<node-id>` is the node's own `name` — `metric.gross_revenue`,
`source.shopify__order_lines.$.total`, and, unprefixed because entity fields are the one
kind that carries no prefix (§3), `order_item.unit_price`. These ids are already
pinned by tests because they appear in `CircularDerivation` messages, so the CLI is
naming things the user has already seen in an error.

An id that names no node is a refusal that **lists the near misses** rather than exiting
with "not found": the ids are long, dotted and easy to mistype, and the graph is right
there to search. An id naming a node with no lineage in the requested direction is an
empty result and **not** an error — a source column has no upstream, and that is an answer.

**Text format is a deterministic edge list, not a tree.** One line per edge, in
`Lineage.edges` order, spelled `<src>  --<label>-->  <dst>`. A tree cannot render a DAG:
a node reachable by two paths is either repeated — which re-creates exactly the
exponential output D1 exists to avoid — or shown once and its second edge silently
dropped, which loses the fact that two things feed it. The diamond in §6 is the case that
forces this, and it is a fixture of the text format's test rather than only the
traversal's.

An indented tree stays available as a *second* format precisely because it is lossy in a
bounded, statable way: it may be added only if a revisited node is marked as a reference
(`↪ order_item.unit_price (above)`) instead of re-expanded, so every edge is still
accounted for and no subtree is drawn twice. That is a P2 question, alongside D4.

JSON emits the `Lineage` value through `serialize.as_json_value`, like every other
command.

## 6. Tests

- **Traversal correctness, unit.** Hand-built graphs: a diamond (one node reachable by two
  paths appears once in `nodes`, twice in `edges`), a chain, a disconnected node, a root
  that is a leaf. **No `BOTH` case in P1** — a test for a return shape D4 has not chosen
  would pin whichever one the implementation happened to pick, which is the opposite of
  what a test is for.
- **`max_depth` and `truncated`, at the boundary.** `max_depth=0` returns the root alone
  with no edges; `N` and `N+1` over a chain of known depth differ by exactly one node and
  one edge; the depth that first reaches a leaf is `truncated=False` while `depth-1` is
  `True`; `max_depth=0` on a root with no lineage is `truncated=False`, which is the case
  that separates "bounded to nothing" from "nothing there"; a negative value raises
  `ValueError`. Asserted red first — a `truncated` that is always `False` passes a weak
  test and is exactly the degradation this flag exists to prevent.
- **Determinism.** Same graph, repeated calls, and across processes with `PYTHONHASHSEED`
  varied: byte-identical `nodes` and `edges` order. This is the standing corpus rule
  (Spec 0020) and the traversal's visited set is the obvious place to break it.
- **The label vocabulary is complete, keyed by triple.** Collect
  `{(e.label.split(":")[0], e.src.kind, e.dst.kind) for e in graph.edges}` — the label
  *families*, in which the parameterised `recipe:<id>` and `step:<ref@version>` contribute
  `recipe` and `step` — and assert it is a **subset** of the rows in §5.3's table. Subset,
  not equality: equality fails the moment a shape exists in code that nothing exercises,
  which is the state this RFC found the tree in twice. **The two suffixes are asserted
  separately**: a `recipe:` suffix must name a recipe the catalog defines and a `step:`
  suffix must name a wired macro, which is the half a family comparison cannot see.

  **Keyed by the label alone, this guard cannot see a new shape of an existing label** —
  which is how `step_input`'s two `step → step` forms went unlisted in the first draft of
  §5.3. The triple is the fix for that half; reading the builders rather than the corpus is
  the fix for the other half, which is how `step:<ref@version>` went unlisted. A separate
  test asserts the table's own rows against the builders, so a row added to `_mapping_edges`
  or `_step_edges` and not to §5.3 fails even when no fixture reaches it.

- **The shapes the corpus cannot reach get hand-built projects.** `identity_resolution` is
  the corpus's only step fixture and it wires one step, so `step → step` never occurs, and
  no fixture declares a `sql_macro` field, so `step:<ref@version>` never occurs either.
  Three projects are built for them: one step consuming another's output; a
  self-referencing binding, asserted to raise `CircularDerivation` from `toposort` rather
  than to reach `lineage()` at all, which is the evidence for D5's precondition rather than
  an assumption of it; and one macro-bound field.
- **Graph and `_field_provenance` agree.** For every fixture and every `FieldProvenance`:
  `RECIPE` iff the field's incoming edges include a `recipe:` label, `DIRECT` iff it has an
  outgoing `canonical` edge, `NATIVE` iff it does not. Measured today across the corpus:
  **146 entries, 0 mismatches.** This is the test §5.2 promises, and it is what makes the
  eventual unification a refactor rather than a rediscovery.
- **Reachability agrees with lineage.** For every unreachable metric, its `missing` leaves
  are exactly the unavailable canonical fields in its upstream lineage. Two implementations
  of one relationship, so this is a `reading-isnt-proof` battery rather than a spot check —
  and if they ever disagree, one of them is wrong about the graph both read.
- **CLI.** A known id in each direction; an unknown id refuses and names near misses; a
  source column's upstream is empty and exits `0`.
- **Not tested:** that the rendered tree is pretty. Text output is asserted for content —
  the nodes and labels present — not for layout, which would pin whitespace and buy nothing.

## 7. Docs

- A **how-to** — "Trace where a metric comes from" — in `pages/docs/how-to/`, built around
  the three §2 questions, since every one of them is a task rather than a concept.
- A **reference** entry for `lineage()`, `Lineage`, `Direction`, and the closed label table
  from §5.3. The label table is the part a reader will come back to.
- `stability.md` gains the four new `__all__` names. `Graph` and `Edge` becoming public is
  an **additive** surface change and a changelog entry: they exist today and move from
  private to published, which binds their shape to SemVer from that point on. That is the
  real cost of this RFC and it should be stated as a cost, not buried as a convenience.
- The docs must **not** claim column-level lineage. A reader who sees `recipe:from_total`
  on an edge will reasonably ask which column inside that recipe fed the result, and the
  honest answer is that bloomery does not parse recipe bodies for this (§4, §8).

## 8. Out of scope

- **Column-level lineage through recipe bodies and steps.** Would need SQL parsing of
  arbitrary recipe expressions and a contract steps do not offer. What would change it: a
  recipe grammar narrow enough to analyse, which is its own RFC.
- **Unifying `_field_provenance` with the graph.** The duplication is measured (§3) and
  pinned by a test (§6); removing it re-decides Spec 0047 row 8 and belongs in whichever
  document owns that row after 0030 lands.
- **Lineage across projects.** `plan()` takes two projects; nothing here does. A cross-project
  question is a `plan()` question.
- **Caching.** Every graph in the corpus is under 25 nodes. If a project arrives where the
  traversal is measurably slow, memoising `blockage()` is the precedent to follow — but
  building a cache against no measurement is the thing this project's determinism rules
  make most expensive to get wrong.
- **A `--format dot` renderer.** Named as the escape hatch: if two consumers ask, the
  `Lineage` value has everything a renderer needs and it can ship without touching this
  design.

## 9. Risks

- **Making `Graph` and `Edge` public binds them.** They are internal today and can change
  freely; after this they are `__all__` members under `stability.md`'s SemVer rule. The
  mitigation is that both are frozen two- and three-field dataclasses that have not changed
  shape since Spec 0022, and `Node`/`NodeKind` are *already* public — so the surface is
  being completed rather than opened.
- **Lineage read as an authority on data.** A user shown a clean upstream chain may conclude
  the numbers are right. Lineage says what the spec connects, and nothing about whether the
  source column holds what it claims — the quality system answers that. Mitigated in §7's
  wording and by naming the boundary in the reference page, accepted as residual.
- **The `truncated` flag ignored.** `max_depth` is a convenience and a truncated sub-DAG
  read as complete is a wrong answer that looks right. Mitigated by defaulting `max_depth`
  to `None`, so the flag can only be `True` if the caller asked for a bound.
- **A new edge label, or a new shape of an existing one, silently outside the table.** The
  §6 completeness test is the mitigation and it fails closed. This is the same hole
  Spec 0046's conformance battery had per-branch (see `logs/T-0002.md` (`logs/T-0002.md`, in history)
  D005): a guard keyed by one dimension misses a second — and it recurred twice while this
  RFC was being written. A label-keyed reading of the corpus listed one of `step_input`'s
  three source shapes, and the same reading missed `step:<ref@version>` entirely, because
  no fixture declares a `sql_macro` field. The triple is the key for the first failure and
  reading the builders is the answer to the second: **a vocabulary compiled from fixtures
  can only contain what some fixture exercises**, which makes the corpus a witness to this
  table and never its source.
- **`Resolution` grows a field.** It is a frozen dataclass with positional construction in
  tests. Adding `graph` last with no default is a source break for any caller constructing
  one by hand; giving it a default hides a missing graph. Chosen: **no default**, and the
  break is a changelog line — a `Resolution` without its graph is not a thing this design
  wants to exist.

## 10. About

- **Status:** 📝 Draft — design proposed, not scheduled. The trigger is a consumer that
  needs to answer "where does this number come from" or "what breaks if I change this
  column": an impact check before a source migration, a debugging session over a wrong
  metric, or a catalogue UI. Nothing in the compiler needs it.
- **Scope:** A **traversal** over the dependency DAG `resolve()` already builds, exposed
  as a value. New module `resolve/lineage.py`, four new names on `bloomery.__all__`
  (`Graph`, `Edge`, `Lineage`, `Direction`), one new field on
  [`Resolution`](src/bloomery/resolve/resolution.py), and one new CLI subcommand. **No
  change to how the graph is built**, no new node kinds, no new edges, no change to
  reachability, ordering, refusals or emitted artifacts. The blast radius is additive: the
  structure is already correct, already deterministic and already discarded, and this
  document is about giving it a reader.
- **Related:**
  - [`src/bloomery/resolve/graph.py`](src/bloomery/resolve/graph.py) — the DAG, its five
    node kinds and its edge labels
  - [`src/bloomery/resolve/reach.py`](src/bloomery/resolve/reach.py) — the one traversal
    that exists today, and the shape this generalises
  - [`src/bloomery/resolve/resolution.py`](src/bloomery/resolve/resolution.py) —
    `Resolution`, `FieldProvenance`, `_field_provenance`
  - Spec 0022 — the single dependency DAG (D1), unreachable metrics as results (D3), the
    resolve stage's product (D6)
  - Spec 0047 — the unresolved-work report; its D8 restores field-level `provenance` to
    `SpecEvidence`, and §5.2 below draws the boundary between that and this
  - Spec 0039 — `SpecEvidence`, `Stage`, and D5's stage-first rule

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Phasing

**P1 — the value and the traversal.** `resolve/lineage.py`, `Lineage`, `Direction` with
`UPSTREAM` and `DOWNSTREAM`, `Resolution.graph`, the four `__all__` additions, the
corrected label comment, and every §6 test except the CLI ones. One PR.

**P2 — the CLI, `BOTH`, and the docs.** `bloomery lineage`, its near-miss refusal, the
edge-list renderer, `Direction.BOTH` in whatever shape D4 settles on, the how-to and the
reference entry. Separable because P1 is a complete, testable library capability without
`BOTH`, and the renderer is what forces D4's answer — splitting them means the answer is
informed by a real consumer rather than guessed at design time. What P1 must **not** do is
ship a `BOTH` whose shape P2 then changes: `Lineage` is public from P1 (D2), so that would
be a breaking change to a published type rather than an addition to it.

Neither phase is demand-gated: the trigger named in the status line is the whole
justification, and if no such consumer exists the RFC should stay Draft rather than ship a
surface nobody asked for.

## 13. Alternatives

- Return enumerated paths. Rejected because Reads better for a shallow graph and is what a user asking "where does this come from" pictures. Rejected on output size: exponential in graph width, with no bound the caller can compute in advance. The sub-DAG is a superset of the information and linear in the graph.
- Put lineage on `SpecEvidence` instead of `Resolution`. Rejected because `SpecEvidence` is the "everything knowable without touching data" product (Spec 0039 row 1) and is where a spec-author-facing report belongs. Rejected because lineage is *per node* and `SpecEvidence` is *per project*: putting it there means either computing every node's lineage eagerly — quadratic, and thrown away — or putting a lazy accessor on a frozen value type, which stops it being a value. `Resolution.graph` gives the caller what it needs to ask its own question.
- Expose `build_graph` and no traversal. Rejected because Cheapest possible change: make the graph public and let callers walk it. Rejected because it exports a data structure and a hand-walk obligation, and every caller then writes the same visited-set, the same direction handling and the same determinism bug — sets iterating into output is precisely what Spec 0020 bans. One correct traversal in the library is the smaller total surface.
- Derive `_field_provenance` from the graph in this RFC. Rejected because Removes the duplication §3 measured. Rejected as scope: it re-decides Spec 0047 row 8 from inside another document. §8 names it as the follow-up.

## 14. Questions torve recorded

- **Q-1.** **Does `BOTH` return one sub-DAG or two?** A single merged sub-DAG is simpler to type and loses the fact that a node was reached upstream rather than downstream — which matters for rendering, since a tree drawn from a merged DAG has no root direction. Settled by the first renderer; D4 delegates it, and P1 ships without the member rather than shipping a shape that would have to change. (settled by row 4)
- **Q-2.** **Should `lineage()` accept a node *name* as well as a `Node`?** The CLI must accept a string and the library takes a `Node`. Whether the string form belongs in the library or stays a CLI concern is genuinely open; the risk of putting it in the library is a second, looser way to name a node. (settled by row 8)
- **Q-3.** **Does anything want lineage on an unresolved graph?** The termination argument depends on cycles having raised. D5 states the precondition; whether a caller ever wants to violate it — to *see* a cycle rather than be refused by it — is unknown and would need a cycle-safe walk. (settled by row 5)
- **Q-4.** **Should a field change reach an expression metric in `plan().downstream_impact`?** row 9's `expr` edge is lineage only, because `MetricIR.depends_on` holds canonical and metric names and `plan()` compares it as part of a metric's definition. Reaching the metric needs either qualified field names in `depends_on`, which redefines every expression metric once, or an impact walk over the graph instead of `depends_on`. (open)

## 15. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 9.** Most real metrics are an `expr` over the grain entity with no `requires:`, and the graph had no edge from them to anything (#330). A measure's `expr` is emitted verbatim and read against the mart's columns, which keep the base entity's field names, so the grain entity's fields are what it reads. `depends_on` holds canonical and metric names, and `plan()` compares it as part of a metric's definition, so field names there would redefine every expression metric: that reach is a separate decision. Imported entities have no field nodes here, because this graph is built from the imports document rather than the upstream IR. Cites row 6, Spec 0022 row 1, Spec 0002 row 6.
- **Row 10.** Only the manifest says what a step produces, and resolve never saw a manifest, so a step was a dead end for lineage (#365): its one out-edge went to a node named after the output, and a metric over the output read nothing. The registry is a compile input the caller assembles (Spec 0034 (purity)-the-registry-is-a-compile-input), so resolve takes it as an argument rather than finding it. A step's input is still drawn from every column of the relation it binds rather than from its `requires`, which is a lower bound the compile checks (Spec 0034 row 57) and can be empty, so narrowing to it could cut a step off from what it reads. The node named after the output first stayed beside the columns, as the whole relation a timeline compared, and a walk then showed a field the entity does not have (#381). Once the columns are known it says nothing they and the step's own node do not: a timeline compares each produced column, and the step's node carries the outputs and the `quality:` rules its wiring declares on them, which live on the produced entity and on nothing else the graph has a node for. Without a manifest it is the only thing the wiring says the step writes, so it stays there. The owner kept it an `entity_field` node, documented as the relation (2026-10-30), over a node kind of its own: a new kind would add a node-id prefix, and every prefix is a reserved entity name (Spec 0059 row 6), so a project with an entity of that name would stop compiling. Cites row 6, row 9, Spec 0034 row 11, Spec 0034 row 57.
- **Row 11.** A filter shapes the number as much as its expression does, and "where does this number come from?" left out which rows count (#410). A label of its own lets a reader tell what is summed from which rows count. A filter dimension names a mart column, and a measure's `expr` is read against the mart's columns, where a `via:` step names a related entity's field as its prefix followed by the field (Spec 0027 row 3). That is read off the authored marts document, so the graph still answers on a project the flattener refuses (Spec 0072 row 2). Two marts carrying one metric can flatten one name from different fields, and an edge from either would claim a source that the other mart's number does not read. A carrying mart that does not flatten the name serves no number of the metric at all, since the guardrail refuses its filter or its `expr` there, so the field the other marts agree on is the name's only reading. Cites row 6, row 9, Spec 0050 row 8, Spec 0072 row 2, Spec 0027 row 3.

This spec was moved from torve's `S-0048` at commit 2356858e; its amendments and execution landings stay in git there.
