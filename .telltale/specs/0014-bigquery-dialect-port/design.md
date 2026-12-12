# Spec 0014 — BigQuery dialect port

- **Status:** ✅ Complete
- **Scope:** design; change feat(dialects). Moved from torve's `S-0014`.
- **Related:** informed by Spec 0001

---

## 1. Summary

A `bigquery` dialect port for bloomery, its rewrite surface, and the tier ladder that
establishes it, carried across from `rfcs/0048-bigquery-dialect.md` with that document's
own grades intact. BigQuery is the cheapest of the four cloud engines to make
authoritative: a dry run is a full parse, bind and type check that executes nothing and
scans nothing, so the real service's own compiler is reachable for the cost of an API
call. The work is not test infrastructure; it is GoogleSQL's type and timestamp
semantics, and one row — row 1, the `DATETIME` against `TIMESTAMP` choice — carries most
of the risk.

## 2. Motivation

bloomery ships three dialects and every one of them runs in a container, which is the
assumption the engine tier was built on. BigQuery breaks it, and is still the first of
the four cloud engines worth taking, because it is the one whose authoritative layer is
nearly free: `goccy/bigquery-emulator` gives a local rung that executes rows, and a dry
run gives the real service's parser, binder and type resolution without executing or
scanning anything.

The gap this closes is not that bloomery cannot emit GoogleSQL — SQLGlot has a generator.
It is that nothing has decided what bloomery's zoneless UTC `timestamp` means on an
engine that distinguishes an instant from a wall clock, what its safe cast means on an
engine whose `SAFE_CAST` must survive the `Cast → TryCast` rewrite, or what a declared
`decimal(p, s)` may express on an engine with two decimal types and no floats allowed
on the way in. Each of those is answered by a default today, and a default that happens
to work on the fixture corpus is indistinguishable from a decision until the day it
stops working.

## 3. Current state

**Implemented (2026-09-27).** Every phase landed through #186; the landing records
under `execution/` are the evidence, and `implementation: complete` above is the
status. What follows is the state as the design was accepted, kept as written.

Three ports ship — `src/bloomery/dialects/duckdb.py`, `postgres.py` and `trino.py` —
behind the five-method `DialectPort` protocol in `src/bloomery/dialects/base.py`, wired
into the immutable default mapping in `src/bloomery/dialects/__init__.py`.
`DialectFeature` is the capability vocabulary a port declares against, and
`PATTERN_TARGET_DIALECTS` in `src/bloomery/quality/pattern.py` is the tuple
`("duckdb", "postgres", "trino")`.

Nothing of this design has landed. There is no `src/bloomery/dialects/bigquery.py`, no
`tests/unit/test_dialects/test_bigquery.py`, no `bigquery` directory anywhere under
`tests/golden/`, and no module under `tests/engines/` that names the engine.
`git log` over `src/bloomery/dialects/` runs from the initial dialect milestone through
the most recent landing without a commit that begins the port, and no file under
`tasks/` or `logs/` executes this design. Every phase below is therefore unbuilt.

The apparatus a fourth port would join is in place: `tests/engines/` holds the Postgres
and Trino modules, each pinning its container image by exact tag, and `tests/support/`
holds the shared batteries they run, including `type_conformance.py` — the
declared-against-produced corpus a new port has to satisfy. What is missing there is a
rung for something that is not the engine: the marker table in `pyproject.toml` declares
six tiers and `engine(name)` means Docker plus the real engine, so nothing today
distinguishes a test that ran against an engine from one that ran against something
engine-shaped.

The only mentions of BigQuery in the tree are prose. Two source modules and two
documentation pages say dbt's Python models run on Snowflake, BigQuery and Databricks
and that none of bloomery's dialects is one of them; a third page estimates the port at
a week or more and names `STRUCT` and `ARRAY` semantics and the partition model as what
makes it costlier than the shipped three.

## 4. Goals / Non-goals

**Goals**

A `bigquery` port whose every rewrite point is a decision somebody made rather than a
default somebody inherited, and a ladder under it where each rung's name states exactly
what a green run proves and nothing more.

The dry-run lane built early rather than last, because it is the cheapest authoritative
signal any of the four cloud ports has and it can validate the whole fixture corpus
rather than a subset — which is the fact that makes "no local container" a non-blocker
for this engine instead of a reason to defer it.

**Non-goals**

The validation method itself. The ladder, the surrogate marker, the credential
discipline and where a live harness may live are settled in
`rfcs/0046-validating-a-dialect-port.md`; this document applies them and does not
restate them, so a reader chasing why rung 4 is never the oracle should read that file
rather than this one.

Widening the GoogleSQL surface beyond what bloomery emits — a port covers the
constructions the compiler produces, not the dialect — and arguing that all four cloud
ports should exist. This one is taken because its authoritative layer is cheap, not
because the set is complete.

## 5. Design

### 5.1 The-rewrite-surface

The port's risk concentrates at the handful of points where bloomery's shared
rewrites meet GoogleSQL. This is the source document's own list, ordered by what
each can cost.

- **`DATETIME` against `TIMESTAMP`.** BigQuery distinguishes them, bloomery has one
  `timestamp` that is UTC and zoneless, and SQLGlot has a default. The port maps
  this deliberately — row 1.
- **`SAFE_CAST`**, on which the quality system's NULL-on-failure lowering depends.
  The `TRY_CAST`-shaped lowering needs a GoogleSQL spelling, and the shape has to
  survive the `Cast → TryCast` rewrite the way it does on the other three ports —
  row 2.
- **ISO parsing and the offset guard**, whose `SUBSTRING(x, 11)` window and two
  `LIKE`s must render natively and mean the same thing they mean elsewhere.
- **`NUMERIC` and `BIGNUMERIC`** precision and scale boundaries, against bloomery's
  no-floats rule and its declared `decimal(p, s)` — row 7.
- **`SHA256` returns `BYTES`**, so `text_sha256`'s lowercase-hex contract needs a
  hex encoding step. The same shape Trino needed, and for the same reason: the
  digest feeds `reject_id`, which has to agree across engines or the reject tables
  two ports produce cannot be compared.
- **Regexp capture behaviour**, **JSON extraction and its result types**, **Unicode
  normalization**, **array support** for the `ARRAY` dialect feature, **backtick
  identifier quoting**, division and aggregate result types, date and timestamp
  truncation, timezone conversion, and null behaviour.

Fixtures are owed for `STRING`, `INT64`, `BOOL`, `DATE`, `DATETIME` and `TIMESTAMP`,
and explicitly for the zoneless-UTC invariant.

### 5.2 Local-execution-and-the-emulator

`goccy/bigquery-emulator` runs as a container with no Google Cloud project and no
credentials:

```bash
docker run --rm -p 9050:9050 -p 9060:9060 \
  ghcr.io/goccy/bigquery-emulator:<pinned> --project=test
```

REST on `9050`, gRPC on `9060`. Wrapped in a Testcontainers fixture beside the
Postgres and Trino modules, it covers generated `SELECT` execution, seed data and
fixture marts, joins and aggregates, common date and time operations, `SAFE_CAST`
where supported, basic JSON, regexp, arrays, and the quality and quarantine queries.

It is an independent implementation with incomplete API and SQL coverage. That makes
it rung 4 — evidence, surrogate-marked, never the oracle — and it makes the version
pin non-optional: `latest` is not a lane, because a tier whose engine version can
change under it cannot tell a regression from an upgrade. row 3 records both halves,
and row 6 leaves open the one thing measurement should settle rather than argument:
whether the lane is cheap enough and catches enough to earn a slot on pull requests.

### 5.3 The-authoritative-layers

A dry run validates a query and estimates its bytes without executing it:

```python
job_config = bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
job = client.query(sql, job_config=job_config)
```

It reaches the real service, so it is a better acceptance check than SQLGlot and
better than the emulator: the engine's own parser, binder and type resolution
answering, at negligible cost and with nothing scanned. Of the four cloud ports this
is the cheapest such layer, and it is why none of them is blocked on the absence of
a container.

It only means something if there is something to resolve against. A dry run over a
query that references no table validates syntax and roughly what rung 3 already
proves, while reading in a report as the authoritative lane — so a tiny stable test
dataset exists before the lane does. That is row 5.

The small execution corpus then covers what a dry run cannot settle, because a dry
run never produces a value: exact timestamp instants, decimal results and their
scale, null propagation, `SAFE_CAST` behaviour, regexp captures, JSON extraction,
the SHA-256 hex casing, Unicode normalization, and whether a quarantined row was in
fact quarantined. Tiny tables, explicit byte limits.

### 5.4 Ci-identity

Workload Identity Federation with GitHub OIDC, not a long-lived service-account JSON
key — row 4. The CI identity needs three things and no more: issue query jobs and dry
runs, read metadata for the dedicated test dataset, and execute the tiny live corpus
where it is enabled.

The dry-run job and the execution job are separate jobs, so the default cloud lane
cannot scan or bill a large dataset by accident. Neither is reachable from an
untrusted pull request and both sit behind a GitHub Environment, which is the method
document's rule and this port's first use of it.

Both lanes skip with a stated reason when their variables are absent rather than
failing. That is what keeps a fork's pull request green without a credential, and it
is also what makes the acceptance command of the phases that build them run quiet in
a sandbox that has no credential at all.

## 6. Tests

`tests/unit/test_dialects/test_bigquery.py` — the port's rewrites, its declared
capabilities, and the rung-3 sanity that every rendered statement re-parses under
SQLGlot's `bigquery` reader.

`tests/golden/test_sqlmesh_dialects.py`, with checked-in artifacts under
`tests/golden/<fixture>/sqlmesh/bigquery/` — byte-stable output per fixture, on the
shared corpus and not a port-native one.

`tests/support/bigquery.py` — connection, submission, polling and row canonicalization
for the live lanes. Test apparatus, never `src/`.

`tests/engines/test_bigquery_surrogate.py` — the emulator rung, marked so that a green
run cannot read as engine conformance.

`tests/engines/test_bigquery_live.py` — the dry-run lane, and after it the small
execution corpus.

Fixtures are owed for `STRING`, `INT64`, `BOOL`, `DATE`, `DATETIME` and `TIMESTAMP`, and
explicitly for the zoneless-UTC invariant: that is the one case a port can be green on
everything else and still be wrong about.

## 7. Docs

None the design names, and one it implies. The pages that mention BigQuery today say
only that dbt's Python models run there and bloomery's dialects do not, and a reference
page carries a porting-cost estimate for an engine bloomery does not target. A shipped
port makes both stale, and the phase that lands the port owns the edit rather than
leaving it to whoever next reads the page.

## 8. Out of scope

The other three cloud ports. Snowflake, Redshift and Databricks share this document's
method and none of them shares its risks; each is its own document, none depends on
another, and nothing here should be read as scheduling them.

Any engine driver, SDK or Spark session inside `src/bloomery`. The package is a pure
compiler with no I/O and a live harness is test apparatus — the method document's
boundary, not this port's to revisit, and the reason the harness paths above all begin
with `tests/`.

## 9. Risks

**The `DATETIME` against `TIMESTAMP` choice is the highest-risk line, and its failure
mode is silence.** A SQLGlot default that happens to work on the fixture corpus reads as
a decision until a value crosses a zone under aggregation or comparison, at which point
the wrong answer is already in somebody's mart. row 1 locks the choice; the mitigation is
that the zoneless-UTC invariant gets its own fixture rather than riding on one that
happens to exercise it.

**A green emulator run is the second.** The emulator is an independent implementation
with incomplete API and SQL coverage, and the damage is not a wrong result — it is a
right-looking one quoted six months later as engine conformance. row 3 keeps it off the
oracle seat, and the surrogate marking keeps the claim out of the test's name, which is
where the claim actually gets made.

**A dry-run lane built before a dataset exists validates syntax and little else** while
reading as authoritative, which is the worst of both. row 5 requires the dataset first.

**A `SAFE_CAST` that does not survive the `Cast → TryCast` rewrite** turns a
quality-carrying entity back into produce-or-raise on one engine, silently: the bad row
aborts the run instead of landing in quarantine. row 2 locks the contract, and the
coercion fixtures in the execution corpus are what catch a regression in it.

## 10. Provenance

This document is a translation of `rfcs/0048-bigquery-dialect.md`, bloomery's own
design authority for the port, carried into the corpus so that a minted task can
inherit it. Nothing here is a redesign.

- **Source.** The file `rfcs/0048-bigquery-dialect.md`, listed in `rfcs/INDEX.md`
  with status *Draft* — proposed, not scheduled. Its validation method is
  `rfcs/0046-validating-a-dialect-port.md`, itself a draft; that document's rows
  D1 through D5 are applied here rather than restated, and its rows D8 and D9 are
  the two open questions below.
- **Grades.** All seven rows are the source document's own, in its own order and at
  its own grades: its rows D1, D2 and D3 are `LOCKED`, D4 and D5 are `ASSUMED`, D6
  and D7 are `OPEN`. No grade was raised or lowered in the carry, and no row was
  added that the source did not write.
- **What landed.** Nothing, in no pull request. `git log` over
  `src/bloomery/dialects/` holds no commit that begins the port, the tree holds no
  file the design calls for, and `implementation` therefore stands at `none` with
  every phase below unbuilt.
- **Tasks and logs.** No file under `tasks/` or `logs/` executes this design.
  `T-0048` shares its number by coincidence and executes an unrelated design about
  logging and the advisory channel.
- **Citations.** The source document's rows are named in prose as `D1` through `D7`
  of that file, in words rather than in the corpus grammar, because that file is
  outside the corpus and a citation into it would resolve to nothing. `cites` is
  empty on every row for the same reason, and `informed_by` names only the standing
  baseline this repository already carries.

## 11. Alternatives

- Accept whatever SQLGlot's `bigquery` generator produces for bloomery's `timestamp`, and document the DATETIME/TIMESTAMP distinction as a caveat. Rejected because The default is not wrong on the fixture corpus, which is exactly the problem: it is indistinguishable from a decision right up until a value crosses a zone under aggregation or comparison, and by then the wrong instant has been computed rather than refused. One spec meaning two things on two engines, announced nowhere, is the failure the port layer exists to prevent.
- Validate the port against `goccy/bigquery-emulator` alone and skip the dry-run lane, since the emulator actually executes rows and a dry run does not. Rejected because The emulator is an independent implementation with incomplete API and SQL coverage, so it can only ever be evidence; the dry run is the real service's own compiler and costs an API call. On this engine the tempting shortcut is the opposite of the usual one — skipping the emulator is defensible, skipping the dry run leaves the port with no authoritative layer at all.
- Authenticate the CI lanes with a long-lived service-account JSON key held in repository secrets. Rejected because It is the credential most likely to outlive the maintainer who created it, and it buys only setup time. The trade is operational rather than semantic, so a project without federation configured may start with a scoped key and a rotation note — that is the departure row 4's grade licenses, not a second way of doing it forever.

## 12. Questions torve recorded

- **Q-1.** Whether this port ships in-tree or as an extension package registered through `register_dialect`. The method document leaves it open for the corpus and this is the first port that forces an answer, since moving a shipped dialect between the two is a breaking change either way. (settled by Spec 0012 row 8)
- **Q-2.** Whether rung 4's surrogate claim is a new pytest marker or a parameter on the existing `engine` marker. The requirement is fixed — a surrogate run may not be named like an engine run — and only the spelling is open; whoever builds the emulator lane decides and updates the marker table in `pyproject.toml` with the reason. (settled by Spec 0012 row 9)

## 13. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** The single highest-risk line in the port and the one whose failure is silent; carried at the grade row D1 of `rfcs/0048-bigquery-dialect.md` gives it.
- **Row 2.** The quality system's entire coercion story is that a bad value becomes NULL rather than aborting a run; carried at the grade row D2 of `rfcs/0048-bigquery-dialect.md` gives it.
- **Row 3.** Rows D1 and D3 of `rfcs/0046-validating-a-dialect-port.md` applied. Recorded on this port because BigQuery's emulator is good enough and its dry run cheap enough that the tempting shortcut is the opposite of the usual one: skipping the emulator is defensible, skipping the dry run is not.
- **Row 4.** Not `LOCKED` because the trade is operational rather than semantic — a project without federation configured may start with a scoped key and a rotation note, and that is the departure this grade licenses; carried at the grade row D4 of `rfcs/0048-bigquery-dialect.md` gives it.
- **Row 5.** Carried at the grade row D5 of `rfcs/0048-bigquery-dialect.md` gives it; departing means a lane that names its own weaker claim rather than one that quietly inherits the stronger one.
- **Row 6.** The row's two inputs were measured: a push run on `main` put the four surrogate lanes at 1 min 3 s (2026-09-28), and the lane caught value defects rungs 1 to 3 missed (#191, #192), so #201 moved it onto pull requests that touch engine code.
- **Row 7.** Left open by row D7 of `rfcs/0048-bigquery-dialect.md`; the battery is what can answer it, and the declared-against-produced corpus exists because `to_utc` declared one type and produced another on all three shipped ports for the whole life of the project without any tier noticing.

## 14. Phasing

- **P1 — The port and its offline rungs.** Add a `bigquery` port beside the three that ship and establish it on the rungs that need no backend: the rewrites, the declared capabilities, byte-stable artifacts, and the sanity that every rendered statement re-parses under SQLGlot's `bigquery` reader. This is where the two locked semantic choices are actually made — what a bloomery `timestamp` becomes on an engine that separates an instant from a wall clock, and what a safe cast spells so that it still yields NULL after the `Cast → TryCast` rewrite — and where the open decimal mapping is measured against the declared-type battery rather than read off the documentation. The zoneless-UTC invariant gets its own fixture rather than riding on one that happens to exercise it, because that is the case the port can be wrong about while everything else is green. Scope: `src/bloomery/dialects/bigquery.py`, `src/bloomery/dialects/__init__.py`, `src/bloomery/quality/pattern.py`, `tests/unit/test_dialects/test_bigquery.py`, `tests/golden/test_sqlmesh_dialects.py`, `tests/golden/**/bigquery/**`. Acceptance: `uv run pytest tests/unit/test_dialects/test_bigquery.py tests/golden/test_sqlmesh_dialects.py -q`; `uv run mypy src`.
- **P2 — The dry-run lane.** Build the authoritative layer, which on this engine is the cheap one: a dry run is a full parse, bind and type check that executes nothing and scans nothing, so the real service's own compiler can answer for the whole fixture corpus rather than a subset. The harness lives under `tests/support/` because no cloud SDK enters the package, the dedicated test dataset exists before the lane does so that name and type resolution actually run, and the workflow authenticates by federated identity with the dry-run job kept separate from any job that can scan. The lane skips with a stated reason when its variables are absent rather than failing, which is what keeps it green on a fork's pull request and in a sandbox with no credential. Scope: `tests/support/bigquery.py`, `tests/engines/test_bigquery_live.py`, `.github/workflows/ci.yml`, `pyproject.toml`. Acceptance: `uv run pytest tests/engines/test_bigquery_live.py -q`. Waits on P1.
- **P3 — The surrogate emulator lane.** Wrap `goccy/bigquery-emulator` in a Testcontainers fixture pinned to an exact tag and run the generated `SELECT`s, the fixture marts, the date and time operations, the JSON, regexp and array cases, and the quarantine queries against it. The point of the phase is as much naming as coverage: the lane gets a marker that says surrogate, distinct from the one that means the real engine, so that a green run in a CI log six months from now cannot be read as BigQuery conformance. Whether the lane earns a slot on pull requests is left to this phase to decide and log, on measured runtime and on whether it catches anything the offline rungs miss. Its acceptance is collection rather than execution because the lane needs Docker, which a sandbox does not have; what the command proves is that the module imports and its cases are discoverable, and the lane itself is proven where Docker exists. Scope: `tests/engines/test_bigquery_surrogate.py`, `.github/workflows/ci.yml`, `pyproject.toml`. Acceptance: `uv run pytest tests/engines/test_bigquery_surrogate.py -q --collect-only`. Waits on P1.
- **P4 — The live execution corpus.** Add the small execution lane for what a dry run cannot settle, because a dry run never produces a value: exact timestamp instants, decimal results and their scale, null propagation, `SAFE_CAST` behaviour, regexp captures, JSON extraction, the SHA-256 hex casing, Unicode normalization, and whether a quarantined row was in fact quarantined. Tiny tables and explicit byte limits, on the shared fixture corpus so that a divergence presents as one fixture behaving differently across ports rather than as two suites nobody can diff. It runs in its own job, separate from the dry-run lane, and skips with a stated reason when its variables are absent. Scope: `tests/engines/test_bigquery_live.py`, `tests/support/bigquery.py`. Acceptance: `uv run pytest tests/engines/test_bigquery_live.py -q`. Waits on P2.

This spec was moved from torve's `S-0014` at commit 2356858e; its amendments and execution landings stay in git there.
