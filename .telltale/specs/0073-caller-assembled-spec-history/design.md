# Spec 0073 — Caller-assembled spec history

- **Status:** ✅ Complete
- **Scope:** design; change feat(cli). Moved from torve's `S-0073`.
- **Related:** none

---

## 1. Summary

Spec 0068 proposed `bloomery compile --as-of <instant>`: a history resolver in front of the
loader, a git adapter behind it, and a refusal when an instant cannot be resolved.

It is not needed, because **as-of compile is not a compiler feature**. It is *fetch the
right spec text*, then *compile* — and the second half already accepts exactly that:

```python
rows = {name: yaml for name, yaml in store.fetch(as_of="2026-03-01")}
ir = build_project_ir(load_project(rows), catalog)
```

`load_project` takes `Mapping[str, str]`. Where those strings came from — a git revision, a
Postgres table, an S3 prefix, a tarball — is the caller's business, and bloomery is
better for not knowing.

This document records that decision, and ships the two things that make it a contract
rather than an accident.

## 2. Motivation

**The capability already exists; only its status was unclear.** A reader looking for
"reproduce March" finds no flag and concludes bloomery cannot do it. What is missing is a
sentence in the docs and a test holding the entry point still — not a subsystem.

**The proposed subsystem costs the corpus's central property.** Spec 0020's "compilation does
no I/O" is not a style rule; it is the premise every other document here is written on.
Spec 0068 kept the letter of it — the resolver sits on the CLI's side — and paid in a VCS
dependency, the first subprocess under `src/bloomery/`, and three risks it lists itself.
Its own §9 concedes that *"bloomery shells out to git" is a sentence this project has not
written before*. A design needing a `LOCKED` row to promise it is not breaking the thing it
appears to break is a design worth re-reading.

**This question already has an answer in this tree.** `StepRegistry` is a caller-assembled
compile input, and the CLI deliberately offers no `--steps` for it (Spec 0034 (purity)-the-registry-is-a-compile-input). Spec
history is the same shape: an input the caller assembles from a store bloomery should not
know about. `--as-of` would settle that question the opposite way, in the same file.

**The one real benefit is ergonomic, and it is smaller than it looks.** Spec 0068 (where)-history-comes-from's
Candidate C — "document the git recipe" — is dismissed with "it works today and nobody does
it, because the ergonomics are wrong during an incident". That is a fair observation about
people, and the fix for it is a page written against the incident, which is what §7 of that
document already asked for.

## 3. Current state

Verified against the tree, and the first two are what decide this.

- **`load_project(sources: Mapping[str, str]) -> Project`** is public, exported from the
  package root, and pure. Compiling a spec set that never touched this filesystem works
  today: `load_project` → `build_project_ir` → `compile_project`, measured on a fixture
  supplied as strings.
- **`plan(old: ProjectIR | None, new: ProjectIR) -> Plan`** takes two IRs. Comparing two
  instants — Spec 0068's P3, and the thing that makes CI comparison possible — is already
  expressible by building both sides from strings.
- **`cli/io.py` is the only module in the package that reads or writes files** (Spec 0037 row 5,
  D12), enforced by a lint rule that bans `os` and `pathlib` everywhere else with one
  `noqa` per exempted line. Its docstring states the invariant this document relies on:
  *"Everything here returns `str`. The library never sees a path."*
- **`_load(directory, catalog_path)` is one function making one call** to
  `read_spec_directory`, and it is the only call in `src/`. Spec 0068 (phasing) (P-1)'s "seam in front of
  the loader" is a name for something already there.
- **`subprocess` is absent from the banned-import list**, and nothing under
  `src/bloomery/` uses one. The guard that mechanically enforces Spec 0020 would therefore
  not have noticed the adapter Spec 0068 (phasing) (P-2) proposed (§8).
- **Spec 0069 cites Spec 0068 throughout** and does not depend on it: §5.2 needs "two compiles
  at two instants", which is two IRs however obtained, and its own §3 notes that `plan()`
  already classifies changes between two spec sets.

## 4. Goals / Non-goals

**Goals**

**Goals**

- Record that spec history is caller-assembled, with the evidence, so the question is not
  re-opened from scratch.
- Make the strings-in entry point a pinned contract rather than an implementation detail a
  refactor may quietly narrow.
- Give the incident reader the page Spec 0068 (docs) asked for, without the flag.

**Non-goals**

- **A history resolver port.** One implementation and no second caller; the extension point
  is `load_project`'s signature and has been since Spec 0019.
- **`--as-of` on any command.** §5.2 says why the CLI is the wrong place for it.
- **Telling callers how to store history.** Git, Postgres, object storage and a directory of
  tarballs are all correct answers, and choosing one for them is how a library acquires a
  dependency its users did not ask for.
- **Attribution between two compiles.** Spec 0069, unchanged.

## 5. Design

### 5.1 The-decision

bloomery compiles the spec text it is handed. It does not resolve, fetch, or version that
text, and it has no notion of when a spec was written.

That is not a limitation to be lifted later. It is what makes every artifact set
reproducible from its inputs alone, which is the promise `fingerprint` rests on.

### 5.2 Why-the-cli-is-the-wrong-place-for-the-convenience

A flag on `compile` looks like ergonomics and is actually a coupling. `--as-of` obliges
bloomery to know what a history *is*: which store holds it, how an instant maps to a
version, what to do when the mapping is ambiguous. Every one of those is a question with a
different right answer per project, and none of them is a question about compiling.

The comparison that settles it is `--steps`. A `StepRegistry` is assembled by the caller
from wherever step manifests live, and the CLI offers no flag to assemble one, for exactly
this reason. A reader who accepts that and then meets `--as-of` learns that the rule holds
except where it was inconvenient.

### 5.3 What-ships-instead

- **A test** that compiles a fixture supplied as a `dict[str, str]` with no filesystem
  access in the path, asserting the artifacts are byte-identical to the same project
  compiled from disk. It pins the entry point's shape: a refactor narrowing `load_project`
  to something path-shaped fails here rather than in a user's pipeline.
- **A how-to** — *reproduce a past artifact set* — written against the incident. Fetch the
  spec text as it stood, compile, compare fingerprints. It shows a git recipe and a
  query-shaped one, because those are the two stores readers actually have, and it says
  plainly that bloomery neither knows nor cares which.

## 6. Tests

- **The strings-in path compiles.** A project assembled as a `dict[str, str]` produces the
  same artifacts as the same project read from disk, byte for byte.
- **No filesystem in that path.** The compile half runs with `pathlib` and `os` unavailable
  to it, which is the property the lint rule asserts statically and this asserts at runtime.
- **Two spec sets still diff.** `plan()` over two IRs built from two string sets classifies
  changes — the P3 capability, shown to exist.
- **The docs page's recipe is the one that runs.** Its code block is checked against the
  library's actual signatures, so the page cannot drift from the API the way a documented
  refusal drifted from its template in T-0041.

## 7. Docs

`pages/docs/how-to/reproduce-a-past-artifact-set.md`. Task-shaped, written against the
incident. It must say which question is being answered — "what did your store say the
definitions were", not "what was true on that date" — because Spec 0068 (risks)'s first risk is a
property of any history, not of git.

## 8. Out of scope

- **Banning `subprocess` under `src/bloomery/`.** §3 records that the guard has this hole;
  closing it is a change to the lint configuration with its own blast radius, and it is not
  needed to decide this question. Worth doing, separately.
- **Spec 0069.** It cites 0063 and needs two IRs, which it can have.
- **Whether `fingerprint` should record the compiler version.** Spec 0068 row 3 and §10 raise
  it; it is a real question about `fingerprint` and survives this rejection untouched.

## 9. Risks

- **An incident reader still has to do two steps.** Fetch, then compile. The page is the
  mitigation and it is a weaker mitigation than a flag would be; this document accepts that
  trade deliberately rather than pretending the gap is zero.
- **"No I/O" is a promise about the library that a reader may hear as a promise about the
  CLI.** The CLI reads files — that is its job. The line is `cli/io.py`, and the how-to
  should show the boundary rather than assert it.
- **A rejected RFC's number keeps being cited.** Spec 0069 cites 0063 nine times. That is
  what `RETIRED.md` is for, and those citations stay readable; but a reader of 0064 will
  meet a premise that no longer holds, and only the retirement row tells them so.

## 10. About

- **Status:** 📝 Draft — supersedes Spec 0068 (as-of compile; rejected and retired at `074a571`), in
  the change that lands this. What 0063 wanted is already reachable; what it proposed to
  build would have cost the property the rest of this corpus is written on top of.
- **Scope:** A decision and its evidence: bloomery does not read spec history, because the
  caller already hands it spec text and the compiler has no notion of time. Plus the two
  small things that turn "happens to work" into "supported" — a test pinning the
  strings-in entry point, and a how-to written against the incident. No new flag, no
  adapter, no dependency.
- **Related:** [`src/bloomery/spec/project.py`](src/bloomery/spec/project.py)
  (`load_project`), [`src/bloomery/cli/io.py`](src/bloomery/cli/io.py) (the one door to a
  disk), [`src/bloomery/cli/__init__.py`](src/bloomery/cli/__init__.py) (`_load`, and the
  `--steps` precedent at its `resolve` body), Spec 0020 (determinism — the property this
  protects), Spec 0034 (steps — where this question was answered the first time),
  Spec 0069 (supersession — the document that cited 0063 and does not need it),
  Spec 0037 (the CLI's I/O boundary).
- **Origin:** Reviewing Spec 0068 before executing its P1 and finding that P1's capability
  delta was zero, that the seam it added already existed, and that this repository had
  already decided the same question the other way for `StepRegistry`.

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Phasing

One change: the rejection, the test, and the page. There is no half of this worth landing
alone — the test without the page leaves the capability undiscoverable, and the page
without the rejection leaves two documents in the corpus proposing to build it anyway.

## 13. Alternatives

- Build Spec 0068 (phasing) (P-1) anyway, as a seam for later. Rejected because A Protocol with one implementation, in front of a function with one caller, for a flag that does not exist. If P2 never lands it is pure cost; if P2 lands, the seam it needs is one parameter away either way.
- Keep 0063 open but unscheduled. Rejected because Rejected because an unscheduled document still shapes the ones that cite it: Spec 0069 was written believing this was coming, and Spec 0067's status line justifies a decision by what "Spec 0068 reads". Leaving a design in the corpus that will not be built is how the corpus stops being trustworthy.
- Ship the how-to with no RFC. Rejected because The page would answer "how", and the question that keeps coming back is "why not a flag". That belongs in a decision table, once.

## 14. Questions torve recorded

- **Q-1.** Whether the how-to should ship a runnable example under `examples/`, which would make the recipe executable rather than quoted, at the cost of a directory that needs a git history to demonstrate anything. (settled by row 6)
- **Q-2.** Whether `plan()`'s two-IR signature deserves a documented "compare two instants" framing of its own, or whether that is the how-to's job. (settled by row 7)

## 15. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 7.** Settled at implementation: the how-to carries the sentence and the docstring does not, which holds because where an IR's text came from is outside the library (Spec 0073 row 1) and so is no part of the function's contract. Cites row 1.

This spec was moved from torve's `S-0073` at commit 2356858e; its amendments and execution landings stay in git there.
