# Spec 0009 — Continuous fuzzing in CI

- **Status:** ✅ Complete
- **Scope:** design; change ci(fuzz). Moved from torve's `S-0009`.
- **Related:** informed by Spec 0001

---

## 1. Summary

Where the fuzz corpus lives between runs, which workflows run which targets for how long,
and the weekly replay job that checks byte-identical output across processes and hash
seeds — the determinism claim no in-process assertion can reach.

The lane runs plain Atheris on `actions/setup-python`, not ClusterFuzzLite: both
OSS-Fuzz base-image tags ship Python 3.11.13, `pyproject.toml` requires `>=3.12,<3.15`,
and atheris 3.1.0 ships no cp311 wheel and no source distribution — so the container path
needs a hand-maintained CPython build from day one. The corpus lives in `actions/cache`,
seeded from `examples/**` and `tests/fixtures/**` so its floor tracks the examples rather
than drifting from them. Three jobs: a weekly batch matrixed over `PYTHONHASHSEED`, a
weekly replay job that verifies rather than explores, and a short non-blocking PR job.
ClusterFuzzLite is the demand-gated upgrade, priced here and not taken now.

## 2. Motivation

**Without persistent storage, a fuzzer does nothing.** Random bytes essentially never
survive `yaml.safe_load`, so a run starting from an empty corpus spends its whole budget
rediscovering that YAML has syntax. The corpus — not the CPU — is the asset, and it is
the single highest-leverage thing here.

**The determinism promise is not testable in one process.** The retired determinism
contract (`rfcs/RETIRED.md` row 0003, readable at `33bc4f9`) requires byte-identical
artifacts across processes and across `PYTHONHASHSEED`. `tests/unit/test_determinism_guard.py`
already makes that claim, but over one hand-written fixture. The replay job is where the
headline promise finally gets tested at scale — against thousands of inputs a fuzzer
selected for being *interesting* rather than inputs a person thought of — and notably it
needs no fuzzing infrastructure at all: it is an ordinary script.

**Findings arrive on a schedule a laptop does not keep.** Fuzzing pays over weeks. A
local lane is where targets are written and debugged; continuous running is where they
earn out.

## 3. Current state

Nothing in this document has landed. There is no `fuzz/` directory, no fuzzing workflow
under `.github/workflows/` (the seven there are `ci.yml`, `codeql.yml`,
`dependency-review.yml`, `docs-dev.yaml`, `docs-release.yaml`, `release.yaml`,
`scorecard.yaml`), and no `pages/docs/contributing/` tree — `pages/docs/` holds
`concepts`, `get-started`, `how-to`, `reference` and `assets` alone. `git log` over
`fuzz`, `.github/workflows/fuzz.yml` and `pages/docs/contributing/fuzzing.md` is empty.
All four phases of the source RFC remain.

The targets this schedules do not exist either: `rfcs/0071-fuzzing-the-compile-boundary.md`
is still marked Draft in `rfcs/INDEX.md`, and this document is gated on that document's
P1 — there is no point running in CI what has not run on a laptop.

What does exist is the thing the replay job scales up: `tests/unit/test_determinism_guard.py`
parses `tests/fixtures/minimal`, builds a hand-constructed IR and runs `compile_project`
in two subprocesses under different `PYTHONHASHSEED` values, asserting byte-identical
stdout. One fixture, one shape; the replay job applies the same check to whatever the
corpus has accumulated.

The measurement the source RFC rests on, taken against the live images and package index
rather than the originating note's metadata: `base-builder-python:latest` and
`base-builder-python:ubuntu-24-04` both ship **Python 3.11.13**; `pyproject.toml`
declares `requires-python = ">=3.12,<3.15"`; `pip3 install .` in the base image **fails**
with hatchling erroring on metadata preparation under 3.11; atheris **3.0.0** is
preinstalled there and is the last release with a cp311 wheel; atheris **3.1.0** ships
cp312/cp313/cp314 wheels and **no sdist at all**. The base image is pinned to the one
interpreter bloomery cannot run on, and to the one atheris release that still supports it.

Also relevant: `main` runs a `Required Continuous Integration` status check, and the
repository displays an OpenSSF Scorecard badge whose `Fuzzing` check looks for
ClusterFuzzLite or OSS-Fuzz specifically. This document leaves that check unsatisfied,
deliberately.

## 4. Goals / Non-goals

**Goals**

- Persist the corpus between runs, so week two is better than week one.
- Test the determinism claim across processes and hash seeds, at corpus scale.
- Keep the weekly cost inside a public repository's free runner budget, well clear of
  the six-hour job cap.
- Report findings somewhere a person actually reads.
- Depend on nothing whose breakage silently produces a green check.

**Non-goals**

- **Crash deduplication and coverage dashboards.** Genuinely useful, genuinely
  ClusterFuzzLite's; priced in the design and revisited only on demand.
- **The Scorecard `Fuzzing` check.** A badge is not a reason to maintain a CPython build.
- **Blocking PRs.** The PR job is non-blocking on purpose, and for longer than feels
  comfortable.
- **Self-hosted runners.** A 2-vCPU runner is not the bottleneck; a bad corpus is.

## 5. Design

### 5.1 Plain-atheris-over-clusterfuzzlite

ClusterFuzzLite buys crash deduplication, a hosted coverage report on `gh-pages`,
PR-diff targeting (`mode: code-change`) and SARIF. It costs a hand-built CPython 3.12
in a Dockerfile with atheris reinstalled against it, both to be re-fixed whenever
upstream reorganises the base images, plus a managed corpus sync to a second
repository behind a PAT. Plain Atheris costs `python-version: '3.13'`, one line, and
`actions/cache`; it gives up dedup, coverage, PR-diff targeting and SARIF, and leaves
the job's own log as the only place a silent failure shows.

Every target, oracle, seed and dictionary is **unchanged** either way — they are
libFuzzer arguments and an Atheris `TestOneInput`, not ClusterFuzzLite API. That is
what makes this reversible: adopting ClusterFuzzLite later is writing a Dockerfile and
three workflows, not rewriting the lane.

What we give up is real, and coverage reporting is the loss that matters. It is the
only signal separating *"found nothing because the code is correct"* from *"found
nothing because it never reached the code"*, and row 4 keeps a locally-runnable
substitute rather than pretending the question does not exist.

### 5.2 The-corpus-and-its-seeds

`actions/cache`, keyed per target, restored at job start and saved at job end. Chosen
over a dedicated storage repository because it needs no second repository, no
fine-grained PAT, and no secret in a workflow that runs deliberately hostile input —
and the token is the part of that arrangement worth avoiding. The eviction rule (seven
days without access, 10 GB per repository) is comfortable for a nightly job; if either
bound bites, row 3 says what replaces it.

Seeds are built from the tree rather than committed twice: a script copies
`examples/**` and `tests/fixtures/**` YAML into each target's seed directory, so the
corpus floor tracks the examples instead of drifting from them.

### 5.3 The-nightly-batch

One workflow, on a schedule and on `workflow_dispatch`, matrixed over
`PYTHONHASHSEED: ['0', '1', 'random']` with `fail-fast: false`. The three entries share
one corpus, which is the point: an input discovered under one seed is replayed under the
others the following night, so a hash-order bug surfaces within a day of becoming
reachable. Roughly fifty minutes of runner time a night across the matrix.

The job prints the corpus entry count before and after, so a cache that has stopped
round-tripping is visible rather than green.

### 5.4 The-replay-job

Distinct from fuzzing, weekly, and the highest-value job here. Fuzzing explores;
**replay verifies** — it takes the accumulated corpus and applies the checks too slow
for the fuzzing loop:

- compile each input in **two separate processes** under different `PYTHONHASHSEED`
  and diff artifacts byte for byte — the full cross-process claim, which no in-process
  target can make;
- compile to all three targets across all three dialects;
- assert artifact ordering is stable independently of compile order.

`fuzz/replay.py` is an ordinary script — no instrumentation, no libFuzzer — so it runs
at full speed and can afford subprocesses. It exits non-zero with a diff on any
divergence. It is also the one job here worth keeping if everything else in this
document were deleted, which is why row 2 puts it in P1. It needs no corpus to start: it
can replay `examples/` and `tests/fixtures/` on day one and pick up the fuzz corpus when
it exists.

### 5.5 The-pr-job

A short run on pull requests touching `src/**` or `fuzz/**`, with `concurrency`
cancelling superseded runs. **Non-blocking for at least a month**, and longer if
findings are still arriving: the early weeks are when the harness is wrong, and a red
required check on every pull request during that period is how fuzzing setups get
deleted. row 5 makes promotion a deliberate act with a stated condition rather than a
thing someone eventually does.

## 6. Tests

This is infrastructure, so the tests are about whether the jobs can lie.

- **The batch job must fail on a planted crash.** Commit a deliberately escaping input to
  the seed corpus on a scratch branch and confirm the job goes red. A scheduled job that
  has never been observed failing is not known to work — and the upstream tooling this
  document declines has a *reported* silent-failure mode of exactly this shape.
- **The replay job must fail on a planted nondeterminism.** Sabotage an emitter to sort by
  a set, and confirm the cross-seed diff catches it. The same discipline
  `tests/unit/test_determinism_guard.py` already applies to one fixture, applied to the
  corpus.
- **Corpus growth is asserted, not assumed.** The batch job prints the corpus entry count
  before and after; a run where it never changes across a week is reported, since it means
  the cache is not round-tripping.
- **Not tested:** that the corpus is representative. That needs coverage measurement,
  which is row 4's locally-runnable job.

## 7. Docs

`pages/docs/contributing/fuzzing.md` — the page the targets document's first phase creates
— gains a short section on what runs when, and how to fetch a crashing input from a failed
run. No user-facing page changes; `pages/docs/` gains no other tree.

## 8. Out of scope

- **The targets themselves.** `rfcs/0071-fuzzing-the-compile-boundary.md` writes them;
  this document schedules them.
- **Schema-directed generation.** `rfcs/0073-generating-from-the-spec-schema.md`.
- **Fuzzing the container-backed examples.** A container per execution destroys
  throughput; the execution and e2e tiers own engines actually running.
- **Triage.** What a finding means is a person's call. row 10 files one issue per failed target
  and comments on it while it stays open, because a bot that files a duplicate crash every
  week is how the finding stream gets muted.
- **Any change under `src/bloomery/`.** This document adds workflows and a corpus store
  and changes no shipped code and no target.

## 9. Risks

- **The lane rots quietly.** The chief risk of every scheduled job, and the reason the
  planted-failure tests exist rather than a green badge.
- **Cache eviction resets the corpus.** Costs weeks of accumulated exploration and is
  invisible in a green run. Mitigated by the entry-count assertion; row 3 names the
  escalation.
- **Duplicate crashes drown the signal.** The concrete cost of declining dedup. If one
  defect produces dozens of inputs a night, that is a trigger for the upgrade rather than a
  reason to stop reporting.
- **No coverage report means the corpus can plateau unnoticed.** row 4's local job is the
  mitigation, and it is weaker than the hosted one — it runs when someone remembers.
- **Forgoing the Scorecard `Fuzzing` check.** The badge is visible, and this document
  leaves that check unsatisfied while the project does more fuzzing than before, which
  reads backwards to anyone reading only the badge. Accepted, and stated so it is a
  decision rather than an oversight.
- **Findings arrive faster than they are triaged.** Then the schedule is wrong, not the
  targets: reduce the cadence rather than widening the expected-exception tuple, which the
  targets document forbids anyway.

## 10. Provenance

This document carries `rfcs/0072-continuous-fuzzing-in-ci.md` across unchanged in
substance. That RFC is numbered 0072, is marked **📝 Draft** in `rfcs/INDEX.md` line
125, and has landed nothing: no phase of it appears in any pull request, `tasks/` holds
no task naming it, and `logs/` holds no entry naming it. Its decision table's seven
rows are carried here as row 1 … row 7 in the same order and with the grades it gives
them; their text is tightened, not re-graded, and no row was added that it did not
write. Its four unresolved questions become Q-1 … Q-3 (its first two questions share
one subject and stay two rows; its third is Q-3).

It is gated on the first phase of `rfcs/0071-fuzzing-the-compile-boundary.md`, also
Draft and also unlanded, which supplies the targets, oracles and seeds this schedules.
The cross-process determinism claim the replay job tests belongs to the retired
determinism contract, `rfcs/RETIRED.md` row 0003, readable at `33bc4f9`.

Both documents descend from one external design note that proposed ClusterFuzzLite on
the OSS-Fuzz base image. Its compatibility branch was written as a contingency;
measurement showed it is the only branch, and that changed the recommendation rather
than the plan.

## 11. The-upgrade-path

The source RFC's fourth phase — revisiting ClusterFuzzLite — is demand-gated and mints
nothing. It has no files to touch and no acceptance to run until one of three triggers
fires: duplicate crashes becoming the dominant triage cost, the corpus plateauing with
no way to see where it reaches, or the base image gaining a tag on Python 3.12 or
later. It is therefore carried here as prose and as row 1's stated route back, not as a
phase; when a trigger fires, the response is to re-measure the interpreter and wheel
facts recorded in `current_state` rather than to trust them, since they have a shelf
life.

## 12. Alternatives

- ClusterFuzzLite now, source-build and all. Rejected because Rejected on the measurement in `current_state`, not on principle. It buys dedup, coverage and PR-diff targeting for a hand-maintained interpreter build that must be built once and maintained thereafter; taken *after* the lane has proven it finds things, the same purchase is much easier to justify.
- Nightly runs with no persistence. Rejected because It is the shape that produces a green check every night having discovered nothing, which is worse than no job, because it reads as coverage.
- A dedicated corpus repository and a fine-grained PAT from the start. Rejected because Premature. It is row 3's answer if `actions/cache` proves too small — a real possibility, just not one to build for before it happens — and it puts a token in a workflow that runs deliberately hostile input.

## 13. Questions torve recorded

- **Q-1.** Does `actions/cache` hold a fuzzing corpus comfortably? The bounds look ample on paper; nobody has run it here. One month of nightly runs answers it, and row 3 pre-commits the response either way. (settled by row 9)
- **Q-2.** What cadence does the replay job want? Weekly is a guess. Its runtime grows with the corpus, and the first month's numbers settle it. (settled by row 8)
- **Q-3.** Where does a finding get reported? A failed scheduled job notifies whoever owns the repository and nobody else. Whether that is enough, or whether it wants an issue, is unsettled — and deliberately not answered by filing one automatically. (settled by row 10)

## 14. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** Measurement, not preference: both base-image tags ship Python 3.11.13, `pyproject.toml` requires `>=3.12,<3.15` and `pip3 install .` fails there under hatchling, and atheris 3.1.0 ships no cp311 wheel and no source distribution — so the container path needs a hand-maintained CPython build from day one, in a base image whose layout is upstream's to reorganise. Revisited by re-measuring those facts, never by re-arguing them.
- **Row 2.** It is the only thing in this document that tests the retired determinism contract's cross-process claim, which no in-process target can make, and it needs no fuzzing infrastructure at all — an ordinary script and a workflow.
- **Row 3.** Assumed on stated bounds — seven days without access, 10 GB per repository — that nobody has exercised here. If eviction or size bites, the departure is a dedicated corpus repository with a token scoped to that repository alone, never one that can write to bloomery.
- **Row 4.** Weaker than the hosted report, and accepted because the alternative is row 1's container. Depart if the corpus plateaus and nobody can say which modules it reaches.
- **Row 5.** The actual condition is a judgement about whether a red check would be believed; execution states the condition it used.
- **Row 6.** The per-entry budget in the source RFC is a guess, and a guess that is never replaced by a measurement is how a job comes to run for nothing.
- **Row 7.** Depart if generation proves slower than the run it seeds.
- **Row 8.** The replay job has no event guard, so it rides every path-filtered pull request as well as the weekly schedule, which answers the cadence question more often than weekly.
- **Row 9.** The 2026-09-28 run restored 0 entries after 2026-09-21 saved them, while the repository's cache held eight unpruned uv entries of about 2 GB each, several saved by pull requests. Shrinking those is cheaper than a repository that needs a write credential.
- **Row 10.** The scheduled runs of 2026-09-21 and 2026-09-28 went red with uncaught exceptions in `cli` and `parse_doors` and an out-of-memory in `parse_doors`, and nobody read them for ten days: a red scheduled job notifies no one who acts.
- **Row 11.** The workflow chose it at implementation: the jobs are exploratory, and a lane that reports on Monday is one someone reads. The design's own text still said nightly.

## 15. Phasing

- **P1 — The replay job.** Ship `fuzz/replay.py` and its weekly workflow: an ordinary script, no instrumentation and no libFuzzer, that compiles each corpus input in two separate processes under different `PYTHONHASHSEED` values and diffs artifacts byte for byte, compiles to all three targets across all three dialects, and asserts artifact ordering is stable independently of compile order. It needs no corpus to start — it replays `examples/` and `tests/fixtures/` on day one and picks up the fuzz corpus when it exists — and it is the whole of row 2, which is why it lands first. This is the cross-process determinism check the project has never had at scale, and `tests/unit/test_determinism_guard.py` is the one-fixture version of it already in the tree. Scope: `fuzz/replay.py`, `.github/workflows/**`, `tests/unit/test_fuzz_replay.py`, `pages/docs/contributing/fuzzing.md`. Acceptance: `uv run pytest tests/unit/test_fuzz_replay.py tests/unit/test_determinism_guard.py -q`.
- **P2 — The nightly batch.** Ship the scheduled batch workflow: a `PYTHONHASHSEED` matrix of `'0'`, `'1'` and `'random'` with `fail-fast: false`, sharing one `actions/cache` corpus keyed per target and restored at job start and saved at job end, plus the seed generator that copies `examples/**` and `tests/fixtures/**` YAML into each target's seed directory. The job prints the corpus entry count before and after so a cache that has stopped round-tripping is visible rather than green, and the planted-crash test confirms the job can actually go red. Scope: `fuzz/seeds.py`, `fuzz/corpus.py`, `.github/workflows/**`, `tests/unit/test_fuzz_corpus.py`. Acceptance: `uv run pytest tests/unit/test_fuzz_corpus.py -q`. Waits on P1.
- **P3 — The non-blocking pull-request job.** Ship the short pull-request run: path-filtered to `src/**` and `fuzz/**`, with `concurrency` cancelling superseded runs, and non-blocking. Promotion to a required check is row 5 and is deliberately not part of this phase — the early weeks are when the harness is wrong, and a red required check during them is how fuzzing setups get deleted. Scope: `.github/workflows/**`, `tests/unit/test_fuzz_workflows.py`. Acceptance: `uv run pytest tests/unit/test_fuzz_workflows.py -q`. Waits on P2.

This spec was moved from torve's `S-0009` at commit 2356858e; its amendments and execution landings stay in git there.
