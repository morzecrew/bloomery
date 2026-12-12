# Spec 0081 — An instant is parsed as one, and a Z behind to_utc is not converted twice

- **Status:** ✅ Complete
- **Scope:** design; change fix(transforms). Moved from torve's `S-0081`.
- **Related:** depends on Spec 0052, Spec 0076; informed by Spec 0044, Spec 0045

---

## 1. Summary

`parse_ts: ISO8601` reads text as a wall clock, and a shared guard turns text carrying a numeric offset into NULL on every port while keeping a trailing `Z`. Followed by `to_utc: Europe/Paris`, a `Z` value — already UTC — is converted a second time and comes out an hour wrong. `tests/fixtures/ecom_basic` has exactly that chain. And a source that stamps instants has no format that says so (Spec 0052 Q-1).

A `to_utc` after an ISO parse makes the parse zoned: `Z` is then read like any offset and becomes NULL, because the chain states the text is a wall clock. A new format, `ISO8601_INSTANT`, parses text carrying `Z` or an offset to the UTC instant, turns zoneless text into NULL, and is never a wall clock to R018; `to_utc` after it is refused. A `%z` or `%Z` in a `parse_ts` format is refused and points at the instant format.

## 2. Motivation

Spec 0052 recorded both gaps and deferred them (§8, §9, Q-1). The first is a wrong number, not a missing feature: a `Z` row behind `to_utc` is shifted by the zone's offset on every port, silently. The second is the half of Spec 0052 an instant-stamping source has no spelling for, so such a source is either mis-read as a wall clock or needs a step.

## 3. Current state

`transforms/_builtins.py::parse_ts` lowers `ISO8601` to `CAST(BLM_ISO_TEXT(x) AS TIMESTAMP)`; any other format is `StrToTime`. `dialects/base.py::_without_offset` guards every port's replacement of the marker: text with `+` or `-` after position 11 is NULL, `Z` is kept (BigQuery trims it, because its `DATETIME` cast refuses it). `to_utc` builds `AtTimeZone`, which each port normalises. `zone_in:` (Spec 0076) is a shape check cross-checked against the chain's `to_utc` in `resolve/build.py`. R018 (`semantic/zone.py`, `guardrails/zone.py`) treats any `parse_ts` as a wall clock. `Z` is measured on PostgreSQL, Trino, DuckDB and Snowflake; not on Databricks or Redshift.

## 4. Goals / Non-goals

**Goals**

- A `Z` value behind `to_utc` is never converted twice.
- A source that stamps instants has a format that parses them, on every port.
- A format that would silently drop a zone is refused where it is written.

**Non-goals**

- Guessing a zone for zoneless text under the instant format. It is NULL, the way offset text is NULL under the wall-clock format.
- Validating `zone_in:` against the zone database, which Spec 0076 promised and the shape check does not do; it is its own change.

## 5. Design

### 5.1 Z-behind-to-utc

`to_utc` inspects its operand: when it is an ISO wall-clock marker, it replaces it with the zoned variant, `BLM_ISO_TEXT_ZONED`, which every port strips through the same guard with `Z` added to the offsets it refuses. The chain has said the text is a wall clock in a named zone, so a `Z` is a contradiction the row cannot resolve, and NULL is what the guard already does for one. No IR version moves; the expressions of projects with the chain change, so their fingerprints do. The changelog says so, because rows that read correctly as `Z`-with-a-wrong-hour become NULL, and the compiler cannot see the data.

### 5.2 The-instant-format

`parse_ts: ISO8601_INSTANT` lowers to a marker every port replaces with its spelling of "parse this zoned text to the UTC instant, zoneless text to NULL". Zoneless text needs positive detection of `Z` or an offset, because Trino's `from_iso8601_timestamp` attaches the session zone to zoneless text (Spec 0052 §5.3). Candidate spellings are listed per port in the phase and measured on each engine tier before they land. R018 reads the format: an instant parse is never a wall clock and owes no zone. `to_utc` after it is refused at resolve, since both sides are `TimestampType` and the type system cannot see the double conversion; `zone_in:` beside it may only be `UTC`.

### 5.3 Strftime-zones

A `parse_ts` format containing `%z` or `%Z` is refused at parse with a message naming `ISO8601_INSTANT`. No port's `StrToTime` spelling of those directives has been measured, and a format that parses the zone and then drops it is the wrong-hour failure again.

## 6. Tests

- `ISO8601` then `to_utc: Europe/Paris` over `2025-01-01T12:00:00Z` is NULL on every port with an engine tier; zoneless text converts as today.
- `ISO8601_INSTANT` over `Z`, `+02:00` and zoneless text gives 12:00 UTC, 10:00 UTC and NULL on PostgreSQL, Trino, DuckDB, Snowflake and BigQuery, and on Databricks and Redshift where their lanes run.
- `to_utc` after an instant parse is refused; `zone_in: Europe/Paris` beside one is refused.
- R018 does not ask an instant parse for a zone.
- `%z` in a format is refused.
- `%%z` in a format is literal text and parses; `%z` is refused.

## 7. Docs

`reference/transforms.md` gains `ISO8601_INSTANT` and the `Z` rule; the changelog carries the migration note.

## 8. Out of scope

- `zone_in:` validation against the zone database.
- A per-port DialectFeature for the instant parse; a port that cannot spell it refuses by name.

## 9. Risks

- Rows that were silently wrong become NULL on upgrade; only the changelog can warn.
- Two ports' `Z` handling is unmeasured until their lanes run.
- A spelling measured on one engine version may change on another; each engine tier pins its version.

## 10. Alternatives

- Refuse `Z` everywhere under `ISO8601` Rejected because Spec 0052 row 4 keeps `Z` legal until an instant format exists, and a `Z` value with no `to_utc` behind it is read correctly today
- Rewrite the chain in `resolve/build.py` instead of in `to_utc` Rejected because the fact is local to the two transforms, and a resolve-time rewrite is a second place that must know the marker's vocabulary

## 11. Questions torve recorded

- **Q-1.** Should phase 1 ship alone as a 0.4.x patch, given it changes rows from wrong to NULL, or wait for the instant format so an affected author has somewhere to go? (settled by row 4)

## 12. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** a `Z` row behind `to_utc: Europe/Paris` comes out an hour wrong today, silently, on every port. Cites Spec 0052 row 4.
- **Row 2.** Spec 0052 deferred the instant format with its mechanism recorded; Trino's session-zone trap makes positive zone detection necessary. Cites Spec 0052 row 4, Spec 0076 row 1.
- **Row 3.** no port's handling of those directives is measured, and dropping a parsed zone is the wrong-hour failure.
- **Row 4.** phase 1 alone replaces an hour-wrong value with NULL and leaves no spelling for an instant, and while bloomery is 0.x a change to produced values is a minor release, not a patch. Cites row 1, row 2.

## 13. Phasing

- **P1 — A Z behind to_utc is NULL, not an hour wrong.** `to_utc` swaps an ISO wall-clock marker in its operand for the zoned variant, and `dialects/base.py`'s guard refuses `Z` for the zoned variant on every port. `ecom_basic`'s goldens move; the changelog carries the migration note. Settles row 1. Scope: `src/bloomery/transforms/_builtins.py`, `src/bloomery/dialects/base.py`, `tests/unit/test_transforms/**`, `tests/unit/test_dialects/**`, `tests/execution/test_zoneless_utc.py`, `tests/golden/**`, `CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_transforms tests/unit/test_dialects tests/execution/test_zoneless_utc.py tests/golden -q`.
- **P2 — The instant format, on every port.** `ISO8601_INSTANT` and its marker; each port's spelling, measured on its engine tier where one runs; R018 reads the format; resolve refuses `to_utc` after it and a non-UTC `zone_in:` beside it; `%z`/`%Z` refused at parse. Settles row 2 and row 3. Scope: `src/bloomery/transforms/_builtins.py`, `src/bloomery/dialects/**`, `src/bloomery/semantic/zone.py`, `src/bloomery/guardrails/zone.py`, `src/bloomery/resolve/build.py`, `tests/unit/**`, `tests/engines/test_zoneless_utc.py`, `tests/golden/**`. Acceptance: `uv run pytest tests/unit -q`. Waits on P1.
- **P3 — The docs name the instant format.** `reference/transforms.md` gains `ISO8601_INSTANT`, the `Z` rule and the `%z` refusal. The changelog's Unreleased section records the `Z`-to-NULL change under Changed and the instant format under Added (row 4). Scope: `pages/docs/reference/transforms.md`, `CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_docs_floor.py tests/unit/test_docs_snippets.py -q`. Waits on P2.

This spec was moved from torve's `S-0081` at commit 2356858e; its amendments and execution landings stay in git there.
