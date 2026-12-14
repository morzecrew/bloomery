# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **The MetricFlow manifest no longer carries `project_configuration.dsi_package_version`.**
  MetricFlow stamps that field with the installed metricflow version, so the same specs
  gave different `semantic_manifest.json` bytes under different metricflow releases.
  Nothing reads the field, and MetricFlow fills in its own version when it loads the
  file. A tool that diffed the manifest across a metricflow upgrade no longer sees that
  block change. (S-0031/D-10)

## [0.14.0] - 2026-12-13

### Added

- **`evaluate()` says which declared exposures can be built, and what blocks each.**
  `SpecEvidence.exposures` lists every consumer in the `exposures:` document with a
  `state` of `ready`, `blocked` or `undetermined`, the unreachable metrics it reads
  (directly or as a named mart's measures), the open decisions that would unblock them,
  the leaves no single edit closes, and the refusals about it. `ready` is reported only
  once analysis completes, so a partial analysis never reads as ready.
  `bloomery resolve` prints an `Exposures` section last. Exit codes are unchanged; a CI
  gate is `bloomery resolve specs/ --format json | jq -e '[.exposures[] | select(.state != "ready")] == []'`.
  New public names: `ExposureReadiness`, `Readiness`. (#439)

- **A planner request can read history at one instant.** `MetricRequest(valid_at=...)`
  groups and filters every `scd: type2` dimension by the version valid at that date or
  time, instead of the version the mart filed each fact under. Revenue moves between
  groups and never changes in total: a key with no version yet keeps its rows under a
  NULL group. The planner must be told which target built the warehouse,
  `MetricFlowPlanner(..., built_by=Target.SQLMESH)` or `Target.DBT`, because the history
  lives in a different relation on each. A metric that does not re-sum across keys
  (a distinct count, a semi-additive or cumulative measure) is refused, and so is a
  request served by more than one mart. A request that reads no historical dimension is
  answered as without `valid_at`, with a warning. On the command line it is
  `bloomery explain specs/ --metrics revenue --by customer_segment --valid-at 2024-06-01
  --built-by sqlmesh`. Checked on DuckDB,
  PostgreSQL and Trino, with the instant inline and bound. (S-0100, #440)

### Changed

- **A `non_additive` metric needs a `derived:` block; an `expr:` no longer stands in for
  one.** A `non_additive` metric with an `expr:` and `requires_metrics:` but no `derived:`
  block passed the guardrail as "an expression over additive dependencies", though on a
  mart an `expr` names columns, never the metrics it depends on. Nothing could serve it:
  MetricFlow left it out of the manifest without a word, and Cube and the planner refused
  it. It is now `NonAdditiveWithoutComponents` at the guardrail stage, for every target.
  **Migration:** give the metric a `derived:` block over the metrics it is recomputed
  from, or declare a quotient as `additivity: ratio`. An aggregate with no decomposition,
  such as a median, has no `non_additive` form; drop it. (S-0053, #455)

- **A ratio metric may no longer declare `agg:` or `expr:`.** A `ratio:` block beside either
  key is refused as `InvalidMetricShape`, naming each one, as the same keys beside
  `derived:` already were. A ratio is recomputed from its numerator and denominator, so
  the emitter ignored both keys, and a reader of the IR that skips the shape could act
  on them: #448's planner had to exclude ratios by hand. A template that supplies either
  key is refused too, and `additivity: ratio` with no `ratio:` block hears both refusals
  in one run. This refuses projects that compiled before. **Migration:** delete the key; no artifact changes when
  you do. (S-0053, #449)

- **A planner count of nothing answers 0, not NULL.** A `count` or `count_distinct`
  metric that no row reaches now answers `0`, on a single mart and in a statement joining
  several marts, cumulative counts included, and so does a `count` with `valid_at` (a
  `count_distinct` is refused there, as before). Before, an empty
  `count` answered `NULL`. An empty `count_distinct` already answered `0` on one mart,
  but answered `NULL` for a group its own mart had no rows for in a statement joining
  several marts. A consumer that tested a count for `NULL` should test for `0`. `sum`,
  `min` and `max` still answer `NULL` over no rows. A ratio or derived metric is not
  coalesced: it answers what its expression gives over its inputs, which a count
  read as an input does not change. The planner still adds no group of its own. The
  emitted MetricFlow manifest is unchanged, so MetricFlow queried directly still answers
  `NULL`. (S-0101, #446)

- **SQL that SQLGlot cannot read back is refused where it enters, not mid-compile.**
  SQLGlot parses `SUM(a) OVER (w) OVER (PARTITION BY b)` but writes it back as
  `SUM(a) OVER w OVER (PARTITION BY b)`, which it cannot parse. A metric or catalog
  `expr:`, a Tier 2 step body or a `sql_macro` body of that kind crashed the compile
  with a raw `ParseError`, and a quality rule's `expr:` compiled into a reject model
  that no engine could read. Each is now refused at load or IR build, naming the field
  or step, as `SpecParseError` or `StepError`. A document carrying such an `expr:`
  loaded before and now does not, which the
  [stability promise](https://morzecrew.github.io/bloomery/latest/reference/stability/)
  files under Changed. (S-0102, #438)

## [0.13.0] - 2026-11-23

### Added

- **Lineage reaches the columns a metric's `filter:` reads.** Walking upstream from a
  metric now shows each column a `dimension:` or `column:` names, on a `filter` edge of
  its own, so "where does this number come from?" includes which rows count. A column
  that a mart carrying the metric flattens in from a related entity, such as
  `order_customer_id`, now leads to that entity's field, in an `expr` as in a filter,
  where the marts that flatten it agree on the field. `plan().downstream_impact` is
  unchanged. (#410)

## [0.12.0] - 2026-11-06

### Added

- **A string step parameter can list the values it takes.** A manifest declares
  `allocate: {type: string, values: [none, revenue, units], default: none}`, and a value
  outside the list, such as `allocate: revenu`, is refused with a `StepError` that names
  the allowed values, whether a step wiring sets it or a field mapping or repair recipe
  calling a `sql_macro` does. Before, a misspelled value compiled and the
  step ran whichever branch its body fell through to. A manifest is refused if its
  `default` is not one of its `values`, or if a parameter that is not a `string` declares
  them. (#403)
- **A step input can be optional, so one step serves projects with and without a
  source.** A `sql_model` declares it `optional: true` with typed `columns:`,
  and a wiring may leave it out. The body reads it by name, as the bound relation,
  which must carry those columns, or unbound as an empty relation of them. (#402)

### Fixed

- **An entity field no mapping produces is a NULL column of its silver model.** It was
  left out, so a step whose input `requires` it compiled and then failed on the engine
  (`Binder Error: … does not have a column named …`). The column is now typed NULL, as a
  field only some of a merged entity's sources map already was, so marts and the semantic
  layers carry it too. Three kinds stay out: a required field the one mapping omits, a
  vector field, and a field spelled as a canonical that a mapped field links, which a
  metric's filter would otherwise read as written. A step that requires one of them is
  refused at compile. (#404)

## [0.11.2] - 2026-11-05

### Fixed

- **A spec value YAML cannot build is a `SpecParseError` naming its line.** An unquoted
  date the calendar does not have, such as `2026-13-01`, a type tag over text it cannot
  read, such as `!!int ""` or `!!bool maybe`, or a `\U` escape past U+10FFFF raised a
  bare Python exception out of `load_project` and the CLI. The refusal now names the
  document and the line, and says to quote the value and drop any `!!` tag if it is
  meant as text. (#398)

## [0.11.1] - 2026-11-02

### Fixed

- **A transform applied to another transform's output renders for its engine.** On
  PostgreSQL, a `strip_suffix` or `regex_extract` over a `strip_suffix` or
  `regex_extract` failed at run time (`function ends_with(text, unknown) does not
  exist`, and likewise `regexp_extract`), and Redshift failed the same way on a
  `strip_suffix` of a `strip_suffix`. On Redshift a `strip_prefix` of a `strip_prefix`
  read the inner prefix through `LIKE`, where `_` and `%` are wildcards, and a
  `regex_extract` of a `regex_extract` took the inner one's whole match rather than its
  group. On Databricks the inner `regex_extract` lost its group index and read the
  engine's default, group 1. Each step now renders as it does alone, and so a nested
  `regex_extract` naming a group above 1 is refused on Redshift at compile, as a single
  one is, where it used to compile to a call that read the group as a start position.
- **`regex_extract` is NULL on DuckDB where the pattern does not match**, as it already
  was on PostgreSQL and Trino, rather than `''`. A `coalesce` or `enum_map` after the
  extract now sees the miss on DuckDB too, so a mapping that falls back to a default
  lands the same silver on both engines, and a missing reference is NULL rather than an
  id spelled `''`. A capture group that takes no part in the match is NULL too, as on
  PostgreSQL and Trino, while a group that matches the empty text is still `''`. Only
  the emitted SQL changes, so IR fingerprints stay the same, but DuckDB silver rebuilt
  from the same bronze moves from `''` to NULL on those rows. (#392)

## [0.11.0] - 2026-11-01

### Added

- **A naming policy can name a relation's catalog.** `relation()` may return
  `(catalog, namespace, relation)` as well as `(namespace, relation)`, and every target
  renders the catalog as a real third part: `lake.silver.order` in the SQL and the SQLMesh
  model name, `+database` and a source's `database` on dbt, `node_relation.database` on
  MetricFlow, and Cube's `sql_table`. One DuckDB project can read bronze from an attached
  Postgres and write silver and gold to a DuckLake without rewriting the emitted files,
  and plans read the same relations. A policy that returns a pair compiles exactly as
  before. (#389)

## [0.10.0] - 2026-10-30

### Added

- **A key part can be a constant.** `key: {marketplace: {const: Ozon}, order_id: {from: …}}`
  keys each mapping's rows by a value fixed for that mapping beside the source's own id,
  so two sources feeding one merged entity land as distinct rows where their ids overlap,
  and the collision audit stays silent on them. It is typed and lowered as a field's
  constant is, and a quarantined row replays with it. A mapping that sets every key
  column of the entity as a constant is refused, since every row of it would carry one
  key. (#380)

- **A plan change says what happened, and to which column, as values.** `Change` gains
  `action` (`added`, `removed`, `renamed`, `retyped` or `changed`, the new `ChangeAction`
  enum), `member` (the column, measure, dimension column or judged field, where `subject`
  names the mart or entity holding it) and `advice` (per-target advice as
  `(target, sentence)` pairs). A program showing a plan in another language, or grouped by
  column, no longer reads them off `detail`'s English, and a new mart column reported as a
  flattened column and as a dimension carries one `member` in both. `bloomery plan
  --format json` carries the three fields. (#383)

### Changed

- **A `per_unit` field can be read through a chain of many-to-one relationships**, not
  only one: a marketplace sale reading the product's unit cost through its item compiles,
  and each mart reads the column it flattened the cost into. A hop read one-to-many, from
  a parent to its children, anywhere in the chain still refuses it, and a refusal now
  names the chain it was reached by rather than "no declared relationship". (#382)

- **`Change.detail` no longer carries the dbt full-refresh advice.** A field added to,
  dropped from or renamed on an incremental entity used to end its `detail` with `; on dbt,
  run …`; that sentence is now in `advice` under `dbt`, so a project shipped to SQLMesh is
  not told to run a dbt command. A reader matching the old `detail` text must read
  `advice`. `bloomery plan`'s text output still prints it after the sentence. A flattened
  mart column whose type alone moved now reads `flattened column '…' retyped`, with the two
  types in `old`/`new`, and a new `quarantine:` block reads `quarantine block added`;
  both read `changed` before. (#383)
  
### Fixed

- **Lineage through a step no longer shows a column named after the step's output.**
  Given the step registry, a step feeds only the columns its manifest produces, so a
  walk or a rendered graph no longer carries `customer_profile.profile` beside
  `customer_profile.segment`. Without a registry, as in `bloomery lineage`, that node
  is still the step's one out-edge, standing for the whole relation it writes. In
  `timeline()`, a change to a `quality:` rule a wiring declares on its output is now
  reported on the step's node. (#381)

- **A field one mapping reads and another sets as a constant no longer refuses the merge.**
  On a merged entity in the quality system, the reading mapping's implicit `coercible`
  rule was taken for a `quality:` disagreement with the constant, which has no rule to
  agree with, and nothing either mapping declared could fix it. The rule now applies to
  the reading source's rows only. (#386)

## [0.9.0] - 2026-10-29

### Added

- **Entities, marts and step-produced columns take a `label:`.** An entity's label reaches
  the MetricFlow entity that stands for it, a mart's becomes MetricFlow's semantic model
  `label` and Cube's cube and view `title`, and a manifest's `produces:` column label
  reaches the output entity's column as a mapped field's does. No SQL changes, and
  changing one is metadata only in `plan()` and `timeline()`; a step whose column label
  changed is not restated. (#373)

- **A field mapping can set a constant.** `marketplace: {const: Wildberries}` sets the field to
  one literal for every row the mapping lands, typed against the field's declaration when
  the project compiles and reading no source path. Two marketplaces feeding one merged
  entity each name their rows, and a single mapping can too. Lineage shows no source
  column for the field, and a value outside the field's type is refused with its path.
  (#375)

- **`unit: ratio` for a dimensionless factor.** A canonical field holding a percentage, a
  VAT rate, a ±1 sign or a 0/1 flag declares `unit: ratio`, and like a count it carries no
  tax basis. So `price * (100 - discount) / 100 - cost` compiles instead of being refused
  as an unknown basis beside money, and `price + discount` is still a `UnitMismatch`.
  (#367)

- **A metric template can read a per-unit field of a many-to-one parent.** A catalog field
  that is a rate rather than an amount, such as a product's unit cost, declares
  `per_unit: true`. A template at order-line grain can then compute
  `product_cost * line_quantity`: the grain guard admits the field read down one
  many-to-one relationship, and each mart reads the column it flattened the field into,
  under its own prefix. An amount of the parent, such as order shipping read per line, is
  refused as before. (#366)

- **A metric says which direction of change is good news.** `better: higher`, `lower` or
  `neither` on a metric or its catalog template reaches MetricFlow as `config.meta.better`
  and Cube as the measure's `meta.better`, so a dashboard colouring a delta or reading a
  target on a cost as a ceiling takes it from the spec. A metric that does not say emits
  nothing, and a ratio or derived metric does not take it from its parts. No SQL changes.
  (#364)

### Changed

- **`bloomery_ir_version` is 31.** The IR gains `MetricIR.better` (#364), and `EntityIR.label`,
  `MartIR.label` and `StepColumnIR.label` (#373). Every project re-fingerprints once on
  upgrade, and `plan()` refuses to diff an artifact set compiled by 0.8 against one compiled
  by this version: re-baseline after upgrading.

### Fixed

- **A relationship may name a step output**, so a mart can flatten what a step computes,
  such as revenue by the buyer's segment. Its `via` columns are checked against the step's
  `produces`, and a `referential` rule or `coverage:` check through one is refused when
  the step reads the dependent entity, a cycle. (#362)

- **Two entities whose referential rules join each other are refused.** Each rule is a
  LEFT JOIN inside its entity's model, so the pair compiled to two models that each read
  the other, which no engine can build. The refusal names the chain of reads. (#363)

- **Lineage runs through a `sql_model` step.** `resolve()` takes the step registry as
  `steps=`, and with it the graph draws the step to each column it produces, a metric over
  a step output to the columns its `expr` reads, and a step reading another step's output
  from each of that output's columns. A walk from a step's input now reaches the metrics
  over its output, and back. Without a registry, as in `bloomery lineage`, the graph is as
  before. (#365)

- **A metric template's filter and `semi_additive.over` read the project's columns.** Both
  were read as one project's literal column names, so a template filtering on
  `deal_outcome` or reading a snapshot over `stock_at` could not be used by a project
  that spells those columns otherwise. A filter name that no mart listing the metric
  carries, or an `over` the grain entity has no column for, now reads the one grain column
  that links it as its canonical, as the template's `expr` already did. A name that is
  already a column keeps it, so every spec that compiled reads what it read. (#368)

## [0.8.0] - 2026-10-28

### Added

- **Epoch timestamps: `parse_ts: UNIX_SECONDS` and `UNIX_MILLIS`.** A count since 1970,
  as amoCRM and many other APIs send times, maps to a `timestamp` in one step. It is an
  instant, so `to_utc` after it is refused and `zone_in:` may only be `UTC`. The count must
  be an integer of at most fifteen digits in year 1 to 9999; anything else is NULL, which
  a quality-carrying entity quarantines. It lowers to integer arithmetic from 1970 and
  reads the same under any session zone on DuckDB, PostgreSQL and Trino, held to one set
  of answers by an engine differential; other ports refuse it until measured. (#324)

- **An `enum_map` fallback.** A `"*"` last pair maps every non-NULL value no earlier pair
  lists to its target: `{enum_map: ["142", won, "143", lost, "*", open]}` reads an open-ended
  status id as one of three outcomes in one step. NULL stays NULL. Before, unlisted values
  passed through, so the chain needed a nulling step and a `coalesce`, and the nulling step
  turned the field's implicit `coercible` rule off. A `"*"` anywhere but the last pair is
  refused, and so is `in_enum` over a field whose map has a fallback. (#323)

- **The planner binds request values.** `plan(..., paramstyle="pyformat")`, or any of PEP
  249's five styles, puts a placeholder where each request filter value and the row
  policy's value went, and `QueryPlan.params` carries the values in placeholder order. Each
  value is typed as its dimension is, so a driver binds a `date` as a date. A runtime on
  psycopg, which reads every `%` once it is given parameters, can now pass them: under the
  percent styles a `%` in the text is doubled. `QueryPlan.shape` is `sha256(sql)`, shared
  by requests that differ only in values; `fingerprint` still covers the values. Without a
  `paramstyle`, nothing changes. A metric filter's literal that happens to spell a bind
  marker stays text. (#304)

- **Descriptions, labels and synonyms on fields and metrics.** A field takes
  `description:`, `label:` and `synonyms:`, and a metric `label:` and `synonyms:` beside its
  description, merged from a template as the description is. Each reaches the slot every
  target has for it and no other: MetricFlow's `description`, `label` and
  `config.meta.synonyms`, Cube's `description`, `title` and `meta.synonyms`, dbt's column
  `description` and `meta.synonyms`. A mart column carries the annotations of the column it
  was flattened from. The planner labels a measure column by the metric's label, falling
  back to its description. None changes SQL, and a change to any is ADDITIVE, metadata
  only. Cube carries descriptions for the first time. (#311, #313, #343)

- **A `pick` transform for name/value lists.** `{pick: [name, "Источник заказа", value]}`
  reads one attribute of a list of objects, such as МойСклад's, amoCRM's or Bitrix24's
  custom fields: the take path of the first object whose scalar field reads as the text, or
  NULL. It reads the JSON text a `from:` extraction yields or a `variant`, is `nullifies`, and
  names its selection in lineage (`source.<relation>.$.attributes[name=…].value`), so two
  attributes from one list are two nodes. On DuckDB, PostgreSQL and Trino, held to one set of
  answers by an engine differential; other ports refuse it. (#312)

- **Expression metrics have lineage.** `lineage()` walked upstream from a metric defined
  by an `expr` with no `requires:` to nothing. An `expr` edge now runs from each field of the
  metric's grain entity that its `expr` names, so the walk reaches the entity column and,
  through its mapping, bronze. The edge is lineage only: `depends_on`, reachability and
  `plan()` are unchanged, and no artifact or fingerprint moves. (#330)

- **A `prepend` transform.** `{prepend: "amocrm:"}` puts a literal in front of a string,
  as `concat` puts one after it, so a key two sources feed can be namespaced as
  `amocrm:31234567`, which sorts and groups by source. NULL stays NULL. (#325)

- **A date role may name a column flattened through a to-one step.** A line-grain mart
  flattening its order can declare `{date: order_placed_at, role: placed}`, where before a
  role had to name a base column and projects copied the order's date onto every line at
  ingestion. The buckets trace to the joined entity's column, so the zone guard reads that
  entity's clock, and `MartColumnIR.via` records the join that owns them. A `date:` step
  naming a column a later step flattens is refused. (#310)

### Changed

- **`bloomery_ir_version` is 29 (it was 26 in 0.7.0).** The IR gains `MartColumnIR.via` (#310), the
  annotation fields on columns and metrics (#311, #313, #343) and `MetricFilterIR.nulls`
  (#357). Every project re-fingerprints once on upgrade, and `plan()` refuses to diff an
  artifact set compiled by 0.7 against one compiled by 0.8: re-baseline after upgrading.
  The annotations and `via` change no SQL.

- **A metric filter's `ne` or `not_in` on a dimension that can be NULL says what NULL
  means.** `{dimension: order_channel, op: ne, values: [Маркетплейс]}` read as "every
  channel but the marketplace", but SQL's `<>` drops every row whose channel is NULL, so
  orders with an unmapped channel vanished from the metric with no warning. Such a filter
  now takes `nulls: include` (keep those rows: `(order_channel IS NULL OR order_channel <>
  'Маркетплейс')`) or `nulls: exclude` (drop them, as before), and is refused as
  `MetricFilterInvalid` without one. A key or a `required` field of the mart's base
  entity cannot be NULL and needs neither. A column flattened from a joined entity always
  can. (#357)

  **Upgrade note.** A project with such a filter stops compiling until each one says
  `nulls:`; `nulls: exclude` keeps today's numbers.

- **A ratio's numerator may range over a subset of its denominator's rows.** A conversion
  rate, `converted_leads` filtered to `outcome eq converted` over an unfiltered `leads`, was
  refused as `RatioOperandsDisagree`, because the two operands had to be restricted
  identically. Each clause of the denominator's restriction now only has to be implied by
  one of the numerator's, on the same column: the same clause, an `eq` whose value an `in`
  list holds, or an `in` list inside another. Orderings and negations must still be the same
  clause on both sides. A win rate, `status eq won` over `status in [won, lost]`, is a subset
  too; won over lost is not. (#309)

### Fixed

- **A join key is a dimension the planner can group by.** Every flattened column is a
  requestable mart dimension, and `MartIR.dimensions` and the planner say so. But the
  MetricFlow manifest made a join key only a foreign entity, so `dimensions: [customer_id]`
  (or a non-key `via: {article: sku}`) planned and MetricFlow refused it as an unknown
  group-by. A join key is now a categorical dimension as well, unless an entity of the
  model already has its name, in which case the entity serves it. The MetricFlow manifest of
  every mart with a join gains these dimensions; no other artifact changes. (#355)

- **A `sql_model` body reads its bound inputs through the naming policy.** Under a scoping
  policy such as `PrefixNaming("t0")` the model was written as `t0_silver.<output>` but its
  body still read `silver.<input>`, a relation a prefixed deployment does not have. Each
  table naming a bound input is now spelled by the policy on SQLMesh and dbt, as a Tier 3
  wrapper's read already was. A table the wiring does not bind is emitted as written.
  (#348)

- **A request filter on a date or a timestamp runs on Trino.** The planner wrote the value
  as quoted ISO text, which Trino reads as a `varchar` and refuses to compare with a date
  (`TYPE_MISMATCH: Cannot apply operator: date <= varchar(10)`). A row policy on a date did
  the same. DuckDB and PostgreSQL coerced the text, so nothing else saw it. The value is
  now a typed literal, `DATE '2024-03-04'` or `TIMESTAMP '2024-03-05 09:00:00'`, on every
  planner dialect. (#351)

- **A chain may parse ISO 8601 twice.** `[{parse_ts: ISO8601}, to_string, {parse_ts:
  ISO8601}]` was refused on every port as an unmeasured parse: the rewrite that spells the
  outer parse did not reach the inner one inside its operand. Every marker is now spelled
  however deep it sits, which also covers an epoch parse inside another and a `pick` of a
  `pick`. (#345)

- **A zoned timestamp in a request filter reads its instant.** `booked_at <
  "2024-03-05T11:00:00+02:00"` was rendered as zoned text, which DuckDB and PostgreSQL cast
  to a zoneless `timestamp` by dropping the offset, so it compared against 11:00 UTC instead
  of 09:00. A zoned value is now converted to the UTC wall clock a timestamp dimension
  holds. (#354)

- **A metric's `expr` reads the field its canonical links.** A catalog template is
  written in canonical names, and nothing bound them: with the line's field mapped as `qty`
  (`canonical: quantity`), Cube and MetricFlow emitted `unit_price * quantity` over a mart
  whose column is `qty`. It compiled clean and failed at query time, and the
  `identity_resolution` fixture's MetricFlow measure counted a `customer_ref` its mart lacks.
  Each `requires:` canonical is now bound to the grain entity's linking field, and a measure
  whose `expr` still names a column a carrying mart lacks is refused as
  `InvalidMetricShape`. (#338)

  **Upgrade note.** A project whose field is spelled differently from its canonical
  re-fingerprints once. A measure naming a column its mart does not carry, which failed at
  query time before, no longer compiles.

- **Every row whose dedupe key fails to cast reaches quarantine.** The dedupe window
  partitioned by the coerced key, and every key that fails its cast coerces to the same
  NULL. Two bronze rows with different uncastable keys therefore shared a partition: one was
  quarantined and the other was dropped as a dedupe loser, in neither the entity nor its
  reject table. Such a row is now partitioned by its own identity as well, so each failure
  is recorded. Genuine duplicates still collapse to their latest row. (#315)

- **A ratio's operands are lineage edges.** `lineage()` walked upstream from a ratio to
  nothing unless `requires_metrics` repeated its numerator and denominator, and
  `plan().downstream_impact` could not reach it from a change to either. The operands are
  now unioned into `requires_metrics`, as a derived metric's inputs already were, and an
  operand naming no metric is a `MissingReference` at `metrics.<name>.ratio.<operand>`,
  where before it compiled clean. A ratio over an unreachable operand is now unreachable
  itself. (#330)

- **A dimension added to a mart is ADDITIVE in `plan()`.** One more optional field on an
  entity a mart flattens reported `dimensions changed` as BREAKING beside the additive
  `flattened column … added`, so `plan().breaking` was non-empty for a change no query
  could notice. A mart's dimensions now classify by presence, as its columns do:
  `dimension '<name>' added` is ADDITIVE, and `removed` or `re-pointed` (the same
  dimension reading another column) is BREAKING. (#331)

- **PostgreSQL reads bronze landed as text or typed.** A single-key JSON read
  (`$.payload.channel`) over a `text` column failed with `operator does not exist: text
  ->> unknown`; every read's operand is now cast to `json`, as deeper paths already were.
  The `TRY_CAST` guard handed `pg_input_is_valid`, which takes text only, an operand of any
  type, so a quality-carrying entity whose chain ends in arithmetic, or whose `_ingested_at`
  is a `timestamp`, aborted the run with `42883`. The guard now reads the operand's text,
  and over a typed operand it keeps the cast's own result: a fractional number cast to an
  integer rounds, and a cast between `boolean` and `int` stays plain. A zone-aware
  `_ingested_at` stays refused, as on DuckDB: the metadata audit flags every row. (#305,
  #306, #307)

- **Every cast in a quality-carrying chain is NULL-on-failure, not only the last.** The
  `Cast → TryCast` shaping rewrote only a chain's outermost cast, because SQLGlot's
  `transform` does not descend into a node it has replaced. A bad value at an inner cast,
  such as `'abc'` under `{to_decimal: [16, 0]}` then `{multiply: "0.01"}`, therefore
  aborted the run on every engine instead of being quarantined. PostgreSQL's guard and
  Snowflake's string source had the same blind spot for a nested `TRY_CAST`. A cast from a
  boolean keeps its plain spelling on both, since it cannot fail and its string is not
  numeric input.

- **A cast over a constant is not shaped.** A `coalesce` fallback after a cast, as in
  `[to_int, {coalesce: 0}]`, became `TRY_CAST(0 AS BIGINT)` on a quality-carrying entity.
  On PostgreSQL 0.7.0 that put `pg_input_is_valid` around the literal and the run failed
  with `42883`. Elsewhere, a fallback the engine cannot cast (`{coalesce: abc}` over an
  `int`) went NULL silently. A cast that reads no column now stays a `CAST`, so a bad
  fallback fails the run, as it already did on an entity without quality rules. (#322)

- **A semi-additive metric's `over:` is checked at `check`.** Nothing validated it before
  emission: `over: snapshot_day` (the bucket a `snapshot` role produces, not the column
  it is declared over) and `over: warehouse_id` (not a date) both checked clean, and only
  the MetricFlow emitter refused them, for the owning mart alone. The guardrail stage now
  refuses a semi-additive metric on every mart that lists it without a date role over the
  column `over:` names, as `MartMissingTimeDimension`, naming the mart's date-role
  columns.

  **Upgrade note.** A spec whose `over:` names a bucket or a non-date column, or that lists
  a semi-additive metric on a mart without the role, no longer compiles; set `over:` to
  the column the date role is declared over.

## [0.7.0] - 2026-10-17

### Added

- **An agent skill for writing bloomery projects.** `npx skills add morzecrew/bloomery`
  installs `bloomery-skills`: a routing index from a task to the references it needs,
  covering specs, compiling, planning a change, quality rules, targets and the Python API.
  Every spec example validates against the exported JSON Schema, every Python import is in
  `bloomery.__all__`, and every `bloomery` command line names a command and flags the CLI
  accepts. A census, `skills/coverage.toml`, gives every spec kind, emit target, CLI command
  and quality-rule kind a reference that shows it or a reason it is out of scope, so a new
  one cannot land unrecorded. Retrieval is out of scope until a project outside bloomery's
  own examples declares a `RetrievalSpec`.

### Changed

- **A catalog recipe's operands carry types.** A recipe may declare `types:`, a mapping
  from names in its `requires` to logical types written as a canonical field's `type:`
  is. Before a recipe's `expr:` is evaluated, each operand's extraction is cast to the
  type `types:` names it, or else to the declared type of the canonical field of the same
  name, so arithmetic runs on declared types rather than on whatever an engine infers
  from a text-shaped extraction. A recipe whose `expr:` applies `+`, `-` (unary too), `*`
  or `/` to an operand typed neither way, or to a name `requires` does not bind, is now
  refused at compile time with `UntypedRecipeOperand`, naming the recipe, the operand and
  the fix; a `types:` key that `requires` does not name is refused at load.

  **Upgrade note.** This is breaking for a catalog whose recipe arithmetic uses an
  untyped non-canonical operand: its compile is refused until the recipe's `types:` gains
  the entry the refusal names. Every recipe whose `expr:` reads a typed operand now casts
  it, canonical ones included, so its silver model and the project's fingerprint move
  even where the catalog needs no edit; recompile and re-plan.

- **A catalog recipe's `/` is exact.** A recipe's `expr:` is parsed SQL rather than a built
  transform, so its division carried no exactness marker: SQLGlot rendered it as a float
  division — an explicit `CAST(x AS DOUBLE PRECISION)` on PostgreSQL and `CAST(x AS DOUBLE)`
  on Trino — narrowed back to the declared decimal, so values needing more than ~15
  significant digits could round. Every `/` in the recipe, nested ones included, is now
  lowered through the `divide` transform's marker. Its dividend is cast to a decimal at least
  29 integer digits and 9 fractional wide, so integer operands divide fractionally, a
  dividend wider than the quotient does not overflow, and a nested quotient is not rounded
  before the next division; the result is narrowed to the declared type once. The division
  is the transform's —
  exact on PostgreSQL and Trino and rendered per dialect like any other division. DuckDB,
  which has no exact decimal division, is unchanged in being inexact there.

  **Upgrade note.** A project whose catalog carries a dividing recipe compiles a different
  silver model, so its fingerprint moves; recompile the project and re-plan against the new
  fingerprint. A project with no dividing recipe is unaffected.

### Removed

- **The `inexact_division` advisory.** A recipe's division is now lowered through the
  `divide` transform's marker, so no advisory stands where the reference's own rule says a
  refusal belongs; `AdvisoryCode` carries `undeclared_audience` only.

### Fixed

- **A SQL expression SQLGlot cannot convert is refused as an unparseable one.** SQLGlot's
  JSON-arrow path parser calls `int()` on a number token, so a text such as `x->1e5` or
  `x->>8e` makes `parse_one` raise a bare `ValueError` rather than a `SqlglotError`. Every
  handler around a parse caught the latter (and `RecursionError`), so a step body or a
  `sql_macro` body carrying one crossed the compile boundary as a raw `ValueError`
  (#281), and an authored `expr:` was refused at load with SQLGlot's own text instead of
  bloomery's. The classes are now named once, `(SqlglotError, ValueError)`, in
  `spec/common.py`, and caught at each of the five parse doors, so such a text is a
  `StepError` naming the step or a `SpecParseError` naming the field, as any other
  unparseable text is. `DepthCappedSql` still passes it on for the later stage that owns
  that field's refusals.

- **A definition's timeline shows an exact division as a division.** Its changes printed
  the internal `BLM_EXACT_DIV(...)` marker wherever a `divide` transform or a catalog
  recipe's `/` moved a body. They now print the division it renders as:
  `CAST(CAST(total AS DECIMAL(38, 9)) / qty AS DECIMAL(12, 4))` for `ecom_basic`'s
  `unit_price`. The comparison still reads the IR's own text, so a body that changed
  still reports as changed.

- **A declared `tax_basis: unknown` is refused beside money.** The tax-basis check
  tripped only on an absent `tax_basis`, so a field that declared `tax_basis: unknown`
  explicitly passed it: `amount + adj` compiled and added a figure whose canonical field
  says nothing usable about tax. `unknown` now poisons additive arithmetic by being
  absent *or* declared, exactly as the guardrails page states.

- **`InvariantViolated` reaches the shell as an internal error.** It subclasses
  `BloomeryError`, so the command line's refusal arm claimed it and exited `1` — reading a
  bloomery bug as though the spec were at fault. It is now handled ahead of that arm: exit
  `3`, the traceback on stderr under the report line, as any other defect is.

## [0.6.0] - 2026-10-03

### Added

- **A late row reaches SQLMesh.** An `incremental_by_partition` entity at `scd: type1` may
  declare `arrival_lag:` (`30h`, `2d`, `1w`). Its SQLMesh model pins `interval_unit 'day'`
  and sets `lookback` to the lag in whole days, rounded up, so a row that lands after its
  interval ran is loaded on a later run. A cron more frequent than daily on such a model is
  refused by SQLMesh unless the caller also sets `allow_partials`. Declared on any other
  entity, a type 2 entity included, it is refused. dbt emits nothing for it. A project that
  declares no lag compiles as before, apart from the fingerprint header.

- **A declared key is checked, not only trusted.** Every entity with a `key:` and no
  `dedupe:` gets a generated blocking audit, `<entity>_key_unique`: no two rows share the
  key, among the current versions on an `scd: type2` entity and among all rows otherwise.
  `dedupe:` enforces the key by construction and removes the audit; a `unique` rule or an
  incremental merge does not. On SQLMesh an `incremental_by_partition` entity checks only
  the run's own range of keys against the whole model; every other entity, and every
  entity on dbt, audits the whole model.

  **Upgrade note.** A source that repeats keys now stops the build: declare `dedupe:` on
  the entity or fix the source. History written before the audit existed is not re-checked
  by a scheduled run: `sqlmesh run` audits only the range it builds, and adding an audit is
  a metadata-only change that `sqlmesh plan` checks over the plan's own start..end range. To
  cover it, run the audit's query once over the whole model after upgrading, or deploy the
  upgrade with a `plan` whose range spans the history.

### Changed

- **The MetricFlow manifest carries owners.** A mart's `owner:` reaches its semantic model
  and a metric's `owner:` its metric, both as `config.meta.owner`; with no owner, `config`
  stays null. An entity's owner is not carried: an entity reaches MetricFlow only as entity
  elements inside a mart's semantic model, which carries the mart's owner. An exposure
  still emits no `saved_query` — a saved query is a request someone wrote, an exposure a
  consumer — and the manifest's `saved_queries` stays empty.

  **Upgrade note.** A project that declares an owner on a mart, or on a metric the
  manifest emits, compiles a different `semantic_manifest.json`, so its manifest hash
  moves; a metric MetricFlow cannot serve is omitted, owner and all.

- **`bloomery_ir_version` is 26 (it was 25 in 0.5.0).** `EntityIR` carries the declared
  arrival lag, `None` where none is declared, so every project's fingerprint moves, and with
  it the header of every artifact that carries one. An IR written by 0.5.0 is refused by
  `plan()` and `ir_from_json` with the version mismatch message; recompile the project.

### Fixed

- **A replayed parent brings its children back.** When a change lets a quarantined parent's
  rows back in, `bloomery plan` also names in `replay_scope` every child that quarantined
  on it before the change, parents first, with a cycle of `referential` rules broken at its first
  member by name; a child that rewrote or flagged its orphans
  (`on_missing: unknown_member` or `flag`) is named in `backfill_scope`. Before, the child
  stayed orphaned and a blocking `coverage:` check on the parent failed every run. Rows
  bronze no longer holds keep their rewrite; the quality docs name the remedy.

- **A fact from an upstream project grades as imported.** The evidence guard now reads the
  composed project, so a strict (`requires_evidence: locked`) mart over an imported base,
  a strict mart listing an imported metric, and a strict exposure naming an imported mart
  are refused, naming the upstream alias and fingerprint. The fix is
  `requires_evidence: assumed` on the consumer, or carrying the requirement on the
  upstream's mart.

  **Upgrade note.** A strict consumer resting on an imported fact compiled before and is
  refused now.

- **A dbt replay runs only against the project it was compiled with.** `dbt_project.yml`
  carries `vars: {bloomery_fingerprint: ...}`, and each replay macro refuses before its
  first statement when that var differs from the fingerprint it was emitted under, or when
  the entity or its reject table lacks a column the statements write. The refusal names
  the missing columns and the rebuild that adds them: `dbt run --full-refresh` for an
  incremental model, which a plain run never widens. A fingerprint mismatch is fixed by
  compiling again with bloomery into a clean directory, not by a rebuild.

- **A schema change fails loudly on dbt.** Every incremental dbt model, an entity's and its
  reject table's, carries `on_schema_change='fail'`, so a field added, dropped or renamed
  stops the build instead of leaving the table silently without the column. `bloomery
  plan` names the fix beside each such field change: `dbt build --full-refresh -s` over the
  relations that fail, which are the entity when it is an incremental type 1 model and its
  `<entity>__reject` table whenever it quarantines. A `full` table rebuilds whole and a
  type 2 snapshot widens itself, so neither is named. The refresh recomputes history as
  SQLMesh's rebuild does; a refreshed reject table loses its resolved rows, as the dbt
  how-to says.

  **Upgrade note.** On dbt, a field change on an incremental entity, or on any entity that
  quarantines, now needs the full refresh the plan names.

- **A partition transform builds on Trino.** The SQLMesh model spells `days(...)`,
  `months(...)`, `years(...)` and `hours(...)` in Trino's singular form (`day`, `month`,
  `year`, `hour`), which Trino's Iceberg connector requires; it refused the plural. A
  Hive catalog takes no transform at all: partition by a date column there. Measured on
  Trino 483: a daily interval over a coarse partition overwrites nothing outside its own
  range, so no interval unit is derived.

- **A mapped vector is refused at the field.** A mapping key or field, recipe or macro aimed
  at a `vector(...)` column is refused at type-check with its path. It reached emit and
  failed there with no address; a vector comes from a step's declared output.

- **The fuzz lane's first findings are closed.** A refused spec no longer keeps its whole
  validation graph alive, which grew a long-running caller's memory with every refusal;
  `WHILE*2` and `IF a`, which sqlglot parses as a statement or gives up on as a `Command`,
  are refused as SQL text; and authored SQL text nests at most 32 levels, refused at load
  for a spec field or a quality rule's expression, and at compile for a step body, a
  registered macro body or the expression a chain of macros composes, instead of
  overflowing the stack at a later re-parse.

  **Upgrade note.** SQL text nested deeper than 32 levels, or that only parses as a
  statement, is refused now.

## [0.5.0] - 2026-09-30

### Added

- **A mart can read the current version of a type2 entity.** `reading: current` on a
  mart's `base`, or on a flatten step's `via:` in place of `as_of:`, reads only the rows
  whose `valid_to` is NULL, so the mart's grain is the entity key again and its measures
  count keys, not revisions. A rollup over such a mart proves as one over a type1 entity
  would (S-0017/A-1, A-2). The reading is refused on a non-historical entity, beside
  `as_of:` on the same hop, and on an incremental mart; a type2 base with no reading is
  refused as before, and the `HistoricalFanout` fix text now names the current reading
  first.
- **A metric's own `filter` composes across marts.** A request whose metrics live on
  different marts now admits a metric carrying its own filter: each branch states it as a
  `Filter` scoped to that metric's measures, and a group the filtered metric's branch
  lacks reads NULL for that metric. A request filter or row policy that does not reach
  every branch is still refused, and the refusal now names the filter and the branches
  that lack it.
- **The capability matrix measures dbt Core, MetricFlow and SQLMesh on every corpus
  case.** `comparisons/` gains a reproduction bundle per system for the seven cases that
  had none, and `comparisons/MATRIX.md` reads its cells from those bundles alone.
- **`parse_ts: ISO8601_INSTANT` parses text that states its own offset.** Text carrying
  `Z` or a numeric offset becomes the UTC instant it names, identically on every port,
  and zoneless text is NULL. The value is never a wall clock: a `to_utc` after it is
  refused at resolve, and a `zone_in:` beside it may only be `UTC`. A `parse_ts` format
  carrying `%z` or `%Z` is now refused at parse and names this format; an escaped `%%z`
  is literal text and passes.

### Changed

- **A `derived:` metric whose inputs are restricted differently is refused.** Inputs
  carrying different filters, or a filter on one and none on another, fold rows about
  different things into one number; R019 refuses the case as it already refused a ratio
  (`operands_disagree`), on the single-mart and the composed path, naming each input and
  its restriction. **Migration:** restrict every input the same way, or none.
- **`bloomery_ir_version` is 25 (it was 24 in 0.4.0).** `MartIR` and `MartJoinIR` carry
  the current reading; every compiled artifact's fingerprint header moves.
- **`to_utc` after `parse_ts: ISO8601` yields NULL for text ending in `Z`.** The chain
  declares the text a wall clock in the named zone, so a `Z` contradicts it exactly as
  `+01:00` does, and every port now refuses it the same way rather than shifting a UTC
  value by the zone's offset a second time. A bare `parse_ts: ISO8601` still reads `Z`
  as UTC. **Migration:** a source that stamps instants should parse them with
  `parse_ts: ISO8601_INSTANT`, released beside this change, and drop the `to_utc`; the
  NULL rows are visible to the `coercible` rule and the reject table meanwhile.
  `ecom_basic`'s compiled output moves by the added guard.

## [0.4.0] - 2026-09-29

### Added

- **`bloomery compile` composes projects from the command line.** `--emit-ir <path>`
  also writes the compiled IR to that path as canonical JSON, and `--upstream
  <alias>=<path>` (repeatable) reads one back per alias and hands it to the compile, as
  `compile_project(upstream=...)` does from Python. A project with an imports document
  was refused at the command line with `UnknownUpstream` before. The path is yours to
  give: no discovery and no registry. `bloomery.ir.ir_json` and `ir_from_json` are the
  file form, and the loader refuses an IR from another `bloomery_ir_version`.

- **Import cycles are refused, across any number of projects.** A project that both
  imports and exports must name itself on its exports document (`NamelessImporter`
  otherwise), because that name is what survives recompilation. An upstream whose
  ancestry carries the importer's own name is refused as `ImportCycle`, and the message
  names the chain alias by alias. Decide which project owns the shared concept.

- **Retrieval fusion states its constants, and the lexical side its analyser.** `fusion:`
  takes `k` (default 60) and `depth` (default 100), and the retrieval manifest carries
  the effective values, so two consumers of one profile rank alike. A lexical side may
  declare an `analyser` (`{family, model}`, compared for equality and never resolved), and
  a profile whose analyser differs from its corpus relation's is refused. The additions
  are additive: the manifest version does not move.

- **A metric filter can compare two dimension columns.** `column:` in place of `values:`,
  with `=` or `!=`, admits the filter only when R021 proves the two columns are roles of
  the same dimension (`role_of:`); the proof joins the plan and `bloomery explain` shows
  it. Two columns with no declared roles, or roles of different dimensions, are refused
  with R021's remediation, and a target that cannot spell the predicate refuses it by name.

### Changed

- **A step input's `requires` is checked at compile.** When the wiring binds the input
  to an entity the project declares, or to another step's output, every required column
  has to be one of that relation's columns, or the compile refuses with a `StepError`
  naming what is missing; the manifest had always said so and nothing read it. A silver
  table kept outside bloomery, and a reserved column such as `_source_row_id`, are not
  checked.

- **`normalize` and `charset` accept `string` columns only.** On an `int`, `bool`,
  `date`, `timestamp` or `decimal` column they compiled to SQL that PostgreSQL, Trino and
  DuckDB refuse at execution; the declaration is now a `SpecParseError` at load, naming
  the field and its type. A project that declared one there has to move it to a text
  column or drop it.

- **`bloomery_ir_version` is 24 (it was 22 in 0.3.0).** An IR records its upstreams'
  ancestry, and a metric filter its compared column, so every fingerprint moves once.
  An IR written by 0.3.0 is refused by `plan()` and `ir_from_json` with the version
  mismatch message; recompile the project.

- **The MetricFlow manifest follows MetricFlow 0.213.0.** `minor_version` is `213`, and
  metrics and semantic-model entries carry the `datatype` key the newer schema adds, as
  `null` where bloomery states none.

## [0.3.0] - 2026-09-27

### Added

- **Four cloud dialect ports: `snowflake`, `bigquery`, `redshift` and `databricks`.**
  Seven dialects ship, and every emitter renders through the same port, so
  `--target dbt --dialect bigquery` and `--target sqlmesh --dialect bigquery` share every
  line of dialect logic. Each port decides its own spellings rather than inheriting
  SQLGlot's, and refuses by name what its engine cannot express:

    - **`snowflake`** — `int` is `NUMBER(38, 0)`, which is what the engine stores;
      `timestamp` is `TIMESTAMP_NTZ` by name, never the alias bare `TIMESTAMP` may point
      at a session-zoned type; a `decimal` past 38 digits is refused; every current
      instant, the replay's `resolved_at` stamps included, is `SYSDATE()`; the reject
      payload uses `OBJECT_CONSTRUCT_KEEP_NULL`, because the plain builder drops NULL
      pairs; and the calendar's row source is a `GENERATOR`, not the scalar
      `ARRAY_GENERATE_RANGE` SQLGlot spells. Unicode normalization is withheld.
    - **`bigquery`** — `timestamp` is `DATETIME`, chosen over the instant type
      `TIMESTAMP`; `decimal(p, s)` lands on `NUMERIC` or `BIGNUMERIC` by its integer
      digits and is refused past both rather than widened; `SAFE_CAST` is the
      null-on-failure cast, a wide decimal's included; the replay's row-value `IN`
      becomes a correlated `EXISTS`, since GoogleSQL's `IN` takes one column;
      `begin_transaction` is `BEGIN TRANSACTION`. Every capability is declared.
    - **`redshift`** — not a subclass of the PostgreSQL port, and inherits none of its
      rewrites: `string` is `VARCHAR(MAX)`, `variant` is `SUPER`, built by `JSON_PARSE`
      and guarded by `CAN_JSON_PARSE`; a bronze path reads through
      `JSON_EXTRACT_PATH_TEXT(…, TRUE)`, so a malformed payload yields NULL for the
      `coercible` rule instead of aborting the load; the current instant is
      `CONVERT_TIMEZONE('UTC', GETDATE())`; and the calendar is a cross-joined ten-row
      generator, because `GENERATE_SERIES` is leader-node-only there. Arrays, Unicode
      normalization and the `json_path` transform are withheld, so `_quality_flags`
      takes the delimited-string shape on this port.
    - **`databricks`** — Databricks SQL and nothing else: the port renders text, and no
      Spark session, driver or SDK enters the package. `timestamp` is `TIMESTAMP_NTZ`,
      `variant` is `STRING` read with the colon accessor, `DATE_TRUNC` replaces
      SQLGlot's `TRUNC`, and there is no transaction — `begin_transaction` is empty,
      every statement is its own Delta commit, and the dbt replay envelope says so in
      its header. Unicode normalization is withheld.

  [Dialects](pages/docs/reference/dialects.md) carries every port's type map and its
  spellings side by side. Two things changed for every dialect on the way: a `pattern`
  rule is checked against BigQuery's and Snowflake's grammars too
  (`PATTERN_TARGET_DIALECTS`), and a repetition bound above 1000 — `a{1001}` — is refused
  at parse as outside the portable regex subset, because RE2 refuses it on DuckDB, Trino
  and BigQuery alike.

  None of the four runs in a container, so each is established by a ladder rather than a
  cell (S-0012): the offline rungs — unit, golden, and a re-parse of every rendered
  statement by the engine's own grammar — run on every pull request; a *surrogate* lane,
  marked `surrogate` and never `engine`, runs on `main` (the `sivchari/snowflake-emulator`
  and `goccy/bigquery-emulator` images at pinned tags, a PostgreSQL container for
  Redshift's postgres-compatible fixtures, local Spark for Databricks); and the engine's
  own compiler is the oracle — `EXPLAIN USING JSON` on Snowflake and a dry run on BigQuery
  run on `main` under repository credentials, `EXPLAIN EXTENDED` and `DESCRIBE QUERY` run
  weekly against a Databricks warehouse, and Redshift's `EXPLAIN` lane waits on a cluster.
  A green surrogate says the emulator accepted the statements, and its test names say so.

- **Multi-project composition: one project reads what another publishes.** An upstream
  declares what crosses its boundary in an exports document, and nothing else does:

  ```yaml
  exports_version: 1
  exports:
    name: ecom_platform          # optional — the producer's dbt project name
    entities: [order_item, order]
    marts: [order_items]
    metrics: [order_count, gross_revenue]
  ```

  A downstream declares each upstream under a local alias and names what it reads:

  ```yaml
  imports_version: 1
  imports:
    platform:
      entities: [order]
      marts: [order_items]
      metrics: [gross_revenue, order_count]
  ```

  What crosses is the upstream's *compiled IR*, handed to the compile the way a step
  registry already is — `compile_project(project, catalog, upstream={"platform":
  platform_ir})` — never its documents, and never a path bloomery resolves: how the
  artifact reaches the compile is the caller's (S-0002/D-8). Imported nodes join the
  lineage graph as `<kind>.<alias>.<name>`; local ids keep their spelling. Every refusal
  names its side — `UnknownUpstream` when an alias was not passed, `UnexportedImport`
  when the upstream does not export the name (or exports it and never built it),
  `ImportCollision` when a local declaration or a second upstream answers to the same
  name, `DanglingExport` when an export list names something the project does not
  declare, `ReservedEntityName` when an entity is named like an imported alias. Quality
  surfaces do not cross: an upstream entity's reject table, replay and audits stay
  upstream, and a guard that judges a local declaration reads the composed view — this
  project's nodes plus the ones it imported (S-0002/D-9).

  The downstream fingerprint takes the upstream fingerprint **whole**, so any upstream
  change moves it, whether or not the downstream reads what changed. Two IR versions came
  with this — 21 for `ProjectIR.upstream`, 22 for `ExportsIR.name` and `UpstreamIR.name`
  — so **every project's fingerprint moved**, and `plan()` refuses to diff across either;
  recompile both sides first.

  On the targets: dbt emits `{{ ref('<producer name>', '<model>') }}` for an imported
  relation and a `dependencies.yml` naming each producer, names the project itself from
  the export `name` (`bloomery` when it has none), marks exported models `access: public`,
  and refuses an upstream that exports no name or two that export the same one, since dbt
  resolves a cross-project `ref()` by project name; SQLMesh names the relation directly;
  Cube and MetricFlow read an imported mart as a mart, and refuse one whose measures name
  metrics the import did not bring. `bloomery schema --kind exports` and `--kind imports`
  export the two grammars. The CLI passes no upstream yet: composition is reachable from
  Python.

- **Retrieval semantics — an embedding corpus is refused when its dimensions, its space
  or its grain disagree.** An optional document kind, `retrieval_version: 1`, declares
  semantic spaces and retrieval profiles:

  ```yaml
  retrieval_version: 1
  semantic_spaces:
    chunk_text:
      dimensions: 1536
      scalar: float32            # or float16
      distance: cosine           # dot, l2
      document_encoder: {family: openai, model: text-embedding-3-small, input_kind: document}
      query_encoder: {family: openai, model: text-embedding-3-small, input_kind: query}
  profiles:
    chunk_hybrid:
      relation: {entity: chunk}  # or {mart: …}
      grain: [chunk_id]
      vector: {field: embedding, space: chunk_text}
      lexical: {fields: [body]}
      fusion: {method: rrf}
      filterable: [document_id]
      return: [chunk_id, document_id, body]
  ```

  bloomery never computes, reads or validates an embedding value, and never resolves an
  encoder identity: the encoders are opaque strings compared for equality. A declared
  vector dimension is a new logical type — `vector(float32, 1536)`, the eighth — that no
  transform accepts and no port spells: a vector column arrives as a step's declared
  output, and asking a warehouse port for its DDL is refused by name. Six guardrails,
  every one a `RetrievalViolation` addressed `retrieval: profiles.<name>`: the dimensions
  differ, the scalar differs, the field is not a vector, the profile's producer differs
  from the space's document encoder ("dimensions agreeing is not spaces agreeing"), the
  grain differs from the relation's key, and a named field is absent. `--target retrieval`
  emits one deterministic `retrieval_manifest.json` with every profile's space inlined,
  and Cube refuses a vector as a dimension. A worked example lives under
  `examples/retrieval/`, the concept page is [Retrieval](pages/docs/concepts/retrieval.md).
  Two things are recorded rather than declared: the rank-fusion constant and per-side
  depth, and the lexical side's analyser — two consumers can rank the same query
  differently.

- **`role_of:` on a flatten step — say which dimension a prefixed column family plays a
  role of.**

  ```yaml
  flatten:
    - {via: order_of_billing_address, prefix: billing_, role_of: address}
    - {via: order_of_shipping_address, prefix: shipping_, role_of: address}
  ```

  Cube carries it as `meta.role_of` on each role column and MetricFlow as the entity's
  `role`; rule R021 — two columns declared roles of one dimension draw from one value set
  and compare — reads it through `prove_comparable`, a library call no compile path asks
  yet. `same_as:` was considered and not built (S-0007/D-8); `determines:`, below, is the
  third relation of the same algebra.

- **`bloomery explain` renders the derivation.** After the evidence grades, the text
  output prints `Derivation (n proof(s))`, each proof deepest premise first as
  `<conclusion>  [<rule id>: <summary>]`, and `--format json` carries the same under a
  `derivation` key — `rule`, `conclusion`, `facts` with their provenance, `premises`
  recursively. Rule ids are a public contract. *What bloomery proves* shows a guardrail
  that stayed silent beside the proof that closed, and names the two provenances —
  `inferred_heuristic` and `unknown` — that may never close an obligation.

- **A fuzz lane over the compile boundary, and continuous fuzzing in CI.** Six Atheris
  targets under `fuzz/` — `parse_doors`, `cli`, `load_project`, `cross_dialect`,
  `compile_determinism`, `metric_request` — try to falsify two promises: only
  `BloomeryError` crosses `load_project`, `compile_project` and `cli.main`, and `main()`
  never returns the reserved internal exit code. `just fuzz`, `just fuzz-repro` and
  `just fuzz-min` run them; atheris is layered per run rather than added as a dependency.
  In CI a weekly batch runs every target under three hash seeds, a replay job compiles
  the whole corpus under different `PYTHONHASHSEED`s and in reverse order and asserts
  byte-identical output, and a short non-blocking job runs on pull requests that touch
  `src/`, `fuzz/`, the examples or the fixtures; the corpus lives in `actions/cache`,
  seeded from `examples/` and `tests/fixtures/`. Two findings closed on the way: a
  `RecursionError` out of an over-nested SQL expression in the additivity check and in a
  step body's parse surfaces as the refusal it is. Contributing page:
  [Fuzzing](pages/docs/contributing/fuzzing.md).

- **Schema-directed generation in the property tier.** A hand-written Hypothesis strategy
  over bloomery's exported JSON Schema draws whole project document sets and asserts
  totality — every generated project compiles or is refused somewhere addressable — and
  one direction of agreement: what the parser refuses, the schema refuses too, over three
  mutation classes. Two divergences are named rather than fixed: the schema accepts a
  `seeds:` block the parser refuses, and an entity name no author can spell.
  `hypothesis-jsonschema` was measured and declined, at a quarter of the reach for
  sixteen times the cost.

- **`determines:` — say that a column fixes another's value, and a rollup that
  coarsens along it proves more.** An entity field may now declare what it
  determines:

  ```yaml
  fields:
    city: {type: string, determines: [state]}
    state: {type: string}
  ```

  Every row of a city sits in one state, so a rollup of a mart that keeps
  `billing_state` and drops `billing_city` groups whole cities together rather
  than splitting them — a coarsening, which the rollup obligation now carries
  as a premise beside the additivity question.

  Two things worth knowing before you declare one:

    - **It refuses nothing.** A rollup that declares no determination is
      answered exactly as it was before, so no project that compiles today
      stops compiling and no emitted SQL changes. What a declaration buys is a
      stronger proof, not a new error.
    - **A determination belongs to a column family, not to an entity.** One
      entity flattened under `billing_` and `shipping_` relates
      `billing_city` to `billing_state` and to nothing of the shipping family.
      A mart column that cannot be placed in exactly one family contributes
      nothing, because a coarsening may only ever fail by proving less.

  `determines:` names this entity's own fields and may not close a cycle —
  each value of a determinant fixes one value of what it determines, so a
  cycle says the two columns are one.

  The declaration is stored on the IR, so **every project's fingerprint
  moves**: `bloomery_ir_version` is 20, and `plan()` refuses to diff a version
  19 IR against a version 20 one. Recompile both sides before you diff them.

- **A historical entity can quarantine, and a recovered row gets back in.**
  `scd: type2` with `quarantine:` was refused outright, because replay's merge
  named the entity's own columns and a type 2 relation carries a validity
  interval its framework maintains — the merge inserted a version with a NULL
  interval, reported success, and every as-of join stepped over the row.

  Replay now writes the recovered row **back to bronze** as a new delivery, and
  your framework versions it on its next build. Two consequences worth knowing
  before you declare the pair:

    - **The entity does not change when you run replay.** The row appears on
      the next `dbt snapshot` or SQLMesh run, with the interval the framework
      assigns, and its reject row resolves on the replay after that. The
      artifact's own header says so.
    - **The route needs `dedupe:` and refuses `redact:`.** The re-delivery
      keeps the original row's `_source_row_id` — that is what lets the reject
      row resolve rather than being re-delivered forever — so without a dedupe
      one source row becomes two. And what replay re-delivers is the stored
      payload, which has the redacted columns removed; writing it back would
      put a row into your landing zone whose redacted column is NULL and whose
      metadata says it was delivered.

  The re-delivery carries a reserved `_load_id` of `__replay__`, which is what
  to grep for to find the rows replay delivered.


- **`bloomery import` — relationships out of a MetricFlow semantic manifest.**
  If your team already runs MetricFlow, the relationships between your tables
  are written down; this reads them out rather than asking you to type them
  again.

  ```bash
  bloomery import metricflow target/semantic_manifest.json specs/ \
      --entity order_items=order_item --entity customers=customer
  ```

  It prints a `relationships:` block and writes nothing — a project holds
  exactly one entity model, so what you get is a fragment of the document you
  already have, and you paste it in and commit it. That keeps compilation a
  function of the specs on disk.

  A `foreign` entity element in one semantic model paired with a `primary` or
  `unique` one of the same name in another becomes one `many_to_one`, joined on
  the two elements' `expr` columns. Both halves are stated in the artifact, so
  nothing is inferred — and where either is missing the import refuses rather
  than emitting a weaker edge: a target nothing declares unique, two models
  claiming one target, an absent `expr`, an `expr` that is an expression rather
  than a column. A `natural` element contributes nothing, because it is a key
  that is explicitly not unique. Every refusal is collected, so one run tells
  you everything to fix.

  `--entity` says which bloomery entity a semantic model names, because a
  MetricFlow project names its models after source relations and yours are
  named for your business. Nothing guesses the pairing.

  The relationships it produces carry `imported_from:`, which is what makes
  `requires_evidence: locked` mean something: a mart or exposure asking for it
  is now refused over a fact read out of an artifact, and the refusal names the
  artifact. Until now no project could trip that requirement without a
  relationship somebody marked by hand.

  Two statements that agree are not a contradiction: a relationship you already
  declare with the same `from`, `to` and `via` is not printed. One that
  disagrees about cardinality is refused, naming both.

  New: `bloomery.imports`, and `ArtifactImportError` for every refusal above.
  There is no dbt importer — a `relationships` test states referential
  integrity and never cardinality, and reading it as `many_to_one` would invent
  the fact that makes the edge worth having.

- **A timeline change names what it reaches.** `bloomery timeline` already said
  what moved between two spec versions; each change now also names the
  exposures and marts downstream of the node that moved.

  ```text
  mar -> apr  metric.gross_revenue  (name)
      body  expr  unit_price * quantity  ->  quantity * unit_price
      reaches  exposure.finance_extract, exposure.weekly_revenue_review, mart.order_items
  ```

  That is `TimelineChange.reaches`, a sorted tuple of graph node ids, and it is
  in `--format json` too. It is **transitive**: `finance_extract` above declares
  no metric, only the mart, and shows up because the walk follows the graph
  rather than reading each exposure's `depends_on`.

  It reports the **later** version's answer. A boundary has two graphs and they
  disagree whenever consumers were added or removed across it; `reaches` names
  who reads the definition now, which is who an incident is about. A node is
  never its own sink.

  The walk itself is unchanged — still the upstream closure, still what the node
  is built *from*. `reaches` is what is built *on* it, on the same row.

- **`requires_evidence:` on an exposure, applied to everything it reads.** The
  key a mart already carries, on the consumer S-0070 calls its truest owner:
  a dashboard is the thing somebody signs off, and it usually reads several
  marts none of which knows it is feeding a statutory report.

  ```yaml
  exposures:
    exec_dashboard:
      kind: dashboard
      owner: finance@example.com
      depends_on:
        metrics: [net_revenue]
      requires_evidence: locked
  ```

  The requirement reaches the marts named under `depends_on.marts` and **every**
  mart carrying a metric named under `depends_on.metrics` — not the one the
  compiler happens to emit the measure on. Which mart serves a query is chosen
  when the query is planned, so a guarantee that held for only one of them
  would not hold for the number on the dashboard.

  The refusal names the metric that reached the mart and sends you to the
  exposure's own key, since that is the line you would edit. A mart carrying
  its own `requires_evidence: locked` is not reported twice: its refusal says
  the same thing with the same repair.

  Absence stays byte-identical to today, fingerprints included. The key is read
  from the authored document and never enters `ExposureIR` — adding a field
  there would move every fingerprint in the corpus, including for projects that
  never type the key, which is what adding `exposures` to the IR did when it
  first landed.

- **`imported_from:` on a relationship, and the evidence grade that reads it.**
  A relationship carrying it was read out of an external artifact rather than
  written in this project, so it grades `ASSUMED` however ordinary its
  cardinality — and a mart declaring `requires_evidence: locked` over a column
  that hop carries is refused.

  ```yaml
  relationships:
    - name: item_of_order
      from: order_item
      to: order
      via: {order_id: order_id}
      cardinality: many_to_one
      imported_from: metricflow:semantic_manifest.json
  ```

  **This is what `requires_evidence: locked` was waiting for.** It shipped as a
  requirement no project could fail: every way the compile path believes a
  dependency is something an author declared or follows necessarily from one,
  so the refusal was only ever exercised against a patched table. It is now
  reachable from a project a person can write.

  The refusal says something different from the one beside it, because the
  repair is different — the relationship *is* declared, so "declare the
  relationship" would send an author to write a line that already exists.
  It names the relationship and the artifact instead.

  Nothing checks that the key was machine-written: bloomery cannot tell a
  hand-typed one from a generated one, and writing it on a relationship you
  authored silently lowers that relationship's grade. Absence stays
  byte-identical to today, fingerprints included — the key never enters the
  IR.

- **A currency conversion may read its input currency from a column.**
  `currency_in: {column: currency_code}` has parsed since the declaration
  landed and was refused as unbuilt; it now lowers. The rate lookup joins on
  the row's own code instead of a literal, which is the shape a payment
  processor actually exports — one amount column, one currency column, many
  currencies:

  ```yaml
  amount_usd:
    currency_in: {column: currency_code}
    from: "$.amount"
    transform: [{to_decimal: [12, 4]}, {convert: [currency_code, USD, paid_at]}]
  ```

  `convert`'s first argument names the declared column back, and is checked
  against the declaration exactly as a literal code is — the spelling is
  unchanged, so nothing that converts today reads differently. The column must
  be a `string` field of the same entity, mapped by a direct `from:` path, the
  same three rules the anchor has always had. Only the first step of a chain
  converts out of the column; a bridge hop after it is an ordinary
  code-to-code conversion and is checked as one.

  Two operational facts, neither a compile-time error because neither is a
  fact about the spec: a code the rate relation has no row for converts to
  `NULL`, one row at a time; and a row already in the target currency still
  reads the rate relation, so the feed needs a self-rate for every code that
  can appear in the column.

- **`owner:` on an entity, a mart and a metric.** A free string saying who is
  responsible, carried to whichever metadata slot each target has: SQLMesh's
  `MODEL (owner …)`, dbt's `meta.owner` in `models/schema.yml`, and Cube's
  `meta.owner` on a cube or a measure. Not three slots per node — a metric has
  no SQLMesh model and Cube emits no entities, so each annotation reaches the
  objects that exist.

  **It is a declaration bloomery does not verify.** Nobody is paged, the string
  is not checked against a directory, and an owner who has left reads exactly
  like one who has not. No spelling rule either: every project spells this
  differently, and `o'brien@example.com` is emitted as a quoted SQL literal
  rather than refused.

  It does not inherit. A mart over an owned entity has no owner of its own, and
  a metric instantiating a catalog template does not take the template's —
  an owner nobody wrote should not look like one somebody did. A `<entity>__reject`
  model does carry its entity's, because that is the same entity's second
  artifact rather than a second node.

  One consequence worth knowing: `models/schema.yml` was emitted only for
  entities carrying quality rules, and now appears for any entity with an
  owner. Nothing else about it changed.

- **`classification:` on a field**, from a closed vocabulary: `public`,
  `internal`, `pii`, `secret`. Closed rather than a free tag because the value
  is routed rather than only recorded — a `pii` or `secret` column becomes a
  Cube member with `public: false`. Measured against Cube v1.7.18, that hides
  the member from Cube's own UIs and **does not** make it unqueryable: `/meta`
  still lists it, flagged, and a client naming it in a query still gets an
  answer. A visibility hint, not access control; if a role must not read a
  column, that is `grants:`. `internal` is deliberately left public — it says
  who should read a column, which is not something Cube can enforce either.

  It reaches dbt as `meta.classification` on the column entry, and Cube as
  above. It reaches SQLMesh **nowhere**: SQLMesh's model carries `description`,
  `tags` and `column_descriptions`, none of which is a key-value per column,
  and writing a routing value into a prose field would be worse than omitting
  it. A column no mart projects has no Cube surface at all, and its
  classification still reaches dbt.

  **It masks nothing.** No column is dropped, redacted or encrypted, and a
  column marked `public` that is not reads exactly like one that is. It is also
  never a place for a secret *value*: it names a column, it never carries one.

- **`grants:` on an entity or a mart**, and it is the one annotation here with a
  consequence: `grants: {select: [analyst]}` is *applied* — by SQLMesh at
  creation, by dbt on every run — so being wrong changes who can read data.
  An entity's `<entity>__reject` table is granted with it, because a reject row
  is that entity's data that failed a rule.

  **An empty list is not an absent block.** `{select: []}` says no role may
  select; no `grants:` at all says bloomery has no opinion and your warehouse's
  grants stand. What the empty list promises is bounded by the adapter, though:
  dbt reconciles on every run, SQLMesh applies at creation, and a warehouse may
  carry privileges across a replace regardless — so it is a statement about the
  framework-managed grant set, never about every privilege the object holds.

  **Cube refuses it.** Cube reads relations it does not own, so a grant there
  would be a restriction in a file that restricts nothing. Compiling a granted
  project for Cube fails rather than dropping the block.

- **`seeds:` is refused, permanently, and says so.** A seed is a table of data
  in your repository and bloomery reads no files while compiling, so the rows
  would have to live in a spec — which would make the spec a data file. The key
  now exists in order to be refused: writing it gets a message naming the
  reason, rather than "Extra inputs are not permitted", which reads like a key
  that might arrive in a later release.

- **A how-to for all three**, at
  [Say who owns a thing, what it holds, and who may read it](how-to/annotate-a-spec.md).

- **bloomery narrates what it is doing, and says what it noticed.** Two
  additions to the observational surface, both under the rule that compilation
  stays a pure function.

  A `bloomery` logger hierarchy — `bloomery.spec`, `.resolve`, `.guardrails`,
  `.emit`, `.runtime`, `.planner` — emits stage-level records. The library
  attaches a `NullHandler` and **nothing else**: no handler of its own, no
  format, and no level, which is what lets your `setLevel` work. `INFO` is one
  record per stage per compile, bounded and safe to leave on; `DEBUG` adds
  per-artifact and per-request detail. Artifacts are byte-identical whether
  anyone is listening or not, and that is a test rather than a promise. The
  logger *names* are the stable surface; message text is not.

  There is deliberately **no `WARNING`** level. Findings about your spec are
  values instead: `evaluate()` now returns `SpecEvidence.advisories`, a sorted,
  deduplicated tuple of `Advisory(code, message, source_path)` with `code` from
  the closed `AdvisoryCode` vocabulary. A finding that was only logged is one a
  caller who configured no handler never received.

  The first advisory is `inexact_division`: a catalog recipe whose `expr:`
  divides. The `divide` *transform* is marked so PostgreSQL and Trino keep it in
  exact decimal arithmetic, but a recipe's expression is parsed SQL carrying no
  marker — so the division happens in binary floating point on every engine, not
  only DuckDB. Legal, correct, and previously discoverable only by reading the
  dialect reference.

  An advisory is never a refusal that lost its nerve. The bar is that the spec
  is legal, the artifacts are correct, and there is still something you would
  want to know; anything where the numbers could be wrong stays a refusal.

- **`BloomeryDeprecationWarning`**, exported from `bloomery.errors`, so
  `filterwarnings` can target bloomery's deprecations without silencing your
  other dependencies. Emitted best-effort once per process per spelling.
  Nothing in this release is deprecated — this is the mechanism, in place
  before the first removal needs it.

- **A source declares when it is stale.** A mapping can carry a `freshness:`
  block beside the relation it reads:

  ```yaml
  freshness: {warn_after: 6h, error_after: 24h}
  ```

  which reaches dbt's `models/sources.yml` as `freshness:` and
  `loaded_at_field:`. bloomery emits the threshold and never measures it —
  `dbt source freshness` runs the query, as its own command in your schedule,
  and **`dbt build` does not**. SQLMesh and Cube get nothing and refuse
  nothing: neither models a source as an object, so there is no artifact being
  approximated.

  Durations are `quarantine.retention`'s grammar — `6h`, `24h`, `90d`, `2w` —
  so one spelling of a duration covers the spec surface. dbt has no week
  `period`, so `2w` is emitted as fourteen days. The `loaded_at_field` is
  `CAST(_ingested_at AS TIMESTAMP)` rather than the bare column: S-0033/D-21
  requires the column to *exist* and an audit asserts it casts, so a text
  landing column would otherwise make the check fail at run time on a project
  that compiled clean.

  Three refusals. `error_after` earlier than `warn_after`, at parse. A block on
  a mapping whose entity declares neither `quarantine:` nor `dedupe:` — only
  those make `_ingested_at` mandatory. And two mappings giving one bronze
  relation *different* thresholds, naming both, because `sources.yml` holds one
  entry per relation. Equal thresholds collapse, and a mapping that declares
  none is making no statement rather than disagreeing.

  A declared, changed or dropped threshold is an `ADDITIVE` change in `plan()`,
  at its own `freshness:<relation>` subject, carrying no backfill and no
  replay: it changes when a framework complains, never what a stored number
  means.

- **A renamed metric is one change, not a deletion and an addition.** Where a
  metric or step carries an [`id:`](https://morzecrew.github.io/bloomery/how-to/trace-lineage/)
  on both sides, `plan()` reports a single `RENAME` carrying the list of what
  cited the old name — the metrics whose definition reads it, the marts that
  carry it as a measure, and the exposures that declare it, on the new
  `Change.citations`. A rename is not a restatement: no backfill is scheduled
  and `restates_history` stays false, because every number the metric reported
  still means what it meant.

  The identity is not in the IR, deliberately — an `id:` is substituted into
  node ids and never lowered, so a project adopting none compiles byte for
  byte — so it travels beside the IRs. `node_labels(project, catalog)` is new
  and public, and `plan()` takes `old_labels=` / `new_labels=`, both defaulted:
  **pass nothing and the report is exactly what it was.** `bloomery plan old/
  new/` passes them for you.

  Metrics and steps only. A renamed canonical field still reads as a drop plus
  an add, because `plan()` diffs the IR and the IR keeps no canonical-field
  record.

### Changed

- **Every project's fingerprint moved twice.** `bloomery_ir_version` is **22** (was 20):
  21 added `ProjectIR.upstream`, 22 added `ExportsIR.name` and `UpstreamIR.name`, and
  `plan()` refuses to diff a tree across either. Recompile both sides before you diff.

- **A dbt project is named from its exports document.** `dbt_project.yml`'s `name:` (and
  its `models:` key) is the export `name` when one is declared, `bloomery` otherwise — a
  project that adds a `name:` renames its dbt project, and every `ref()` into it moves
  with it.

- **`begin_transaction` may be empty.** A port whose engine has no transaction spells it
  `""`, and the dbt replay envelope then opens and commits nothing, saying so in its
  header. Databricks is the first.

- **The python-model refusal on dbt no longer claims the three engines are absent.**
  Snowflake, BigQuery and Databricks ship now; what is absent is a Python-model wrapper,
  and the message says that.

- **`DialectPort` gained a required member, `utc_now()`.** A port registered
  through `register_dialect()` must now answer with the engine's current
  instant as a **zoneless UTC** timestamp — every engine's `CURRENT_TIMESTAMP`
  is zone-aware, and the value bloomery writes into bronze on replay has to be
  the one `timestamp` means here.

  **Migration, if you maintain a port:** subclass `SQLGlotDialect`, which
  supplies a default spelled `CAST(timezone('UTC', CURRENT_TIMESTAMP) AS
  TIMESTAMP)`, or implement the member. A port that does neither is refused at
  `register_dialect()` by name rather than failing later at compile. The three
  shipped ports are unaffected.

- **The generated blocking audits now count the *current* version of a
  historical entity.** Both of them count rows of the entity relation, and on
  `scd: type2` a row is a version — so a source row that changed twice failed
  the duplicate-identity audit and the conservation audit at once, on correct
  data. Reachable before this release wherever a type 2 entity declared
  `dedupe:`.

- **`classification:` is now checked against your `grants:`.** It was metadata
  and a Cube visibility hint; it is now the compiler's business what happens to
  a sensitive column downstream:

    - A `secret` column carried by a mart or a rollup is refused
      (`SecretPublished`), whatever is granted. A published relation is the one
      thing `secret` says the column is not part of.
    - A `pii`/`secret` column reaching a relation that **admits a role its
      source entity does not** is refused (`AudienceWidened`) — the customer
      table flattened into a wide mart, and the mart granted to everyone.
      Equal, narrower, and `{select: []}` all pass; disjoint sets do not,
      because it is a set difference rather than a superset test.
    - An **undeclared** audience on either side is an `undeclared_audience`
      advisory, not a refusal. An absent `grants:` block means bloomery has no
      opinion and your warehouse's grants stand, which is unknown rather than
      wider; refusing it would refuse every project managing gold grants
      elsewhere.

  S-0062 originally paired classification with `quarantine.redact`, and that
  pairing could not work: a mapped field's path cannot be redacted — bloomery
  refuses that already — so every legal spelling of a `pii` column was refused
  at once. Redaction governs what a *reject row* keeps; classification governs a
  column that is *published*, and the thing it composes with is grants.

- **A rollup declares its own `grants:`.** It does not inherit its parent mart's:
  a rollup is authored, and authored nodes do not inherit. Emitted to SQLMesh and
  dbt beside the mart's.


- **Authored text that is not one SQL expression is refused when the document
  loads.** A recipe's `expr:`, a metric template's, a metric's and a derived
  metric's are parsed by the loader now, so a typo is one batched
  `SpecParseError` at the authored address — `catalog:
  canonical_fields.unit_price.recipes[0].expr` — instead of a raw SQLGlot
  exception thrown out of `build_project_ir` three stages later, past the
  `except BloomeryError` a caller was told was enough.

  Two consequences worth stating. The refusal does not wait for the expression
  to be *reached*, so a recipe no mapping chooses, a template no metric
  instantiates and a metric whose canonical fields no mapping supplies are all
  parsed too — a project carrying an unparseable one of those compiled before
  and is refused now. And an unterminated string literal is refused with
  everything else: SQLGlot raises `TokenError` there rather than `ParseError`,
  which is how these expressions escaped the one door that was already
  guarded. The stability reference states this as the second of two ways a
  `spec_version: 1` document that loaded before can stop loading, with the test
  a third case would have to pass.

  Parsing is necessary and not sufficient, so a *second statement* is refused
  too. `a; b` parses, and every one of these expressions is spliced into a
  larger one rather than executed — the trailing statement lands inside the
  cast the column is wrapped in, `CAST(total / qty; DROP TABLE x AS
  DECIMAL(12, 4))`, which no parser will read back. A whole statement fails the
  same way — `SELECT 1` is valid SQL and splices to `CAST(SELECT 1 AS
  DECIMAL(12, 4))` — so an `expr:` is held to SQLGlot's expression grammar and
  a `SELECT`, `INSERT` or `DELETE` is refused by name. The quality guardrail
  already refused the multi-statement half for an entity's `expression` rule;
  it is now the rule at every door.

  A step registry's `sql_macro` body is guarded the same way, at the point it
  is read: a registry is assembled by the caller in Python rather than authored
  as a document, so the loader never sees it. It refuses as a `StepError`
  naming the `ref@version`, which is the class the neighbouring refusals about
  step bodies already use.

- `SpecEvidence` gains `advisories` as its **last** field. Every field has a
  default, so a positional construction keeps binding exactly what it bound
  before; appending is what makes that true, and a regression test pins it.

- `ProjectIR.bloomery_ir_version` is **16** (was 13), across three shape
  changes in this release: every `SourceIR` gained `freshness`, then
  `EntityIR`/`MartIR`/`MetricIR` gained `owner` and `ColumnIR` gained
  `classification`, then `RollupIR` gained `grants`.

  Each bump is deliberate and loud. The version is part of the canonical
  stream, so most projects' fingerprints move with it — but a *nested* field
  addition does not move a fingerprint on its own, because the encoder writes
  field names per instance and a project with no rollup encodes no `RollupIR`.
  Without the bump, two compilers of different shape would agree on both the
  version and the fingerprint, which is the one thing this field exists to
  prevent. `plan()` refuses to diff across versions; recompile both sides with
  one compiler.

- **`bloomery lineage` prints the name where a project adopted an `id:`.** The
  walk asked for as `metric.mtr_7f3a9c` now reads `metric.gross_revenue`; the
  id is what the graph calls the node and the name is what a person reads.
  `--format json` carries both — every field it carried before, under the key
  it had, plus a `labels` object mapping each adopted id to its readable
  spelling. A did-you-mean still answers in ids, because a suggestion exists to
  be retyped.

- **`bloomery timeline` — one node across a series of spec directories.** The walk that
  had only a Python entry point now has a command:

  ```bash
  bloomery timeline q1/ q2/ q3/ --node metric.gross_revenue
  ```

  The directories are positional and in the order given, exactly as `plan` takes
  two, and each version's label is the directory string as typed — nothing is
  sorted and no name is parsed, so name your directories such that a glob
  produces the order you want. `--format json` emits the value whole, facets
  included, which is the shape a UI reads.

  A node absent from *some* versions prints as `absent`; absent from **every**
  version is refused with exit `1`, because node ids differ between versions
  when a project adopts an `id:` and that means the spelling is wrong for this
  window. The refusal carries no did-you-mean: suggestions need one graph and a
  timeline has one per version, so `bloomery lineage <dir> --node ...` on a
  single directory is where one can be had.

  There is no manifest file and no `--steps`, for the same reason there is no
  `--as-of`: reading a list of versions, or a registry, is owning something the
  caller owns. A project wiring `steps:` is refused here exactly as `bloomery
  compile` refuses it. See
  [Trace a definition over time](https://morzecrew.github.io/bloomery/how-to/trace-a-definition-over-time/).

- **A timeline says what moved, and where.** A change between two versions now
  carries the facets that moved — `grain`, `filter`, `unit`, `inputs`, `body`,
  `additivity`, `quality`, `storage`, `runtime`, `metadata` — each naming the
  field and, where a value has a short spelling, both values. `facets()` is
  public and takes two definitions; `Facet` and `FacetDelta` are the vocabulary.

  **The answer covers the node's upstream closure, not the node.** A metric
  whose own record never moved still reports a different number when a field
  two hops beneath it is retyped, and that is now what comes back: each change
  names the node it is about. Asking about the node alone was the narrow answer
  `git log` already gives.

  **A rename is no longer a definition change.** Identity — `name`, `ref`,
  `id` — belongs to no facet, so a metric that was only renamed crosses its
  boundary with nothing reported. Renaming a metric that *another* metric reads
  still moves that metric's `inputs`: what it reads is spelled differently, and
  nothing guesses that two spellings are one thing.

  A field the facet table does not cover is refused rather than reported as
  unchanged, and a test enumerates every field of every record the walk can
  compare so that refusal is unreachable. See
  [Trace a definition over time](https://morzecrew.github.io/bloomery/how-to/trace-a-definition-over-time/).

- **`timeline()` — one node across a series of spec sets.** `lineage()` answers
  what a node depends on at one instant; nothing answered how it has changed.
  `timeline(history, node)` takes an ordered sequence of `SpecVersion` entries
  the caller assembled — from git revisions, from a table of versioned YAML,
  from directories — and reports which versions carried the node and which
  adjacent pairs its definition moved between.

  Identity is S-0067's `id:` where a project adopted one and the node name
  otherwise, decided **per pair** and recorded on the change: minting an id
  partway through a history leaves the boundary before it matched by name and
  every boundary after it matched by id. A rename with no id reads as a delete
  and an add, deliberately — matching two definitions by their shape is a guess,
  and a confidently wrong history is worse than an honest gap.

  bloomery never reads a label. Order is positional, nothing is sorted or
  validated, and a reversed history produces a reversed timeline with no
  refusal. The recommended label is `YYYY-MM-DDTHH:MM:SSZ` — UTC, no offset, no
  fractional part, because that form and only that form sorts lexicographically
  into chronological order — and it is a convention enforced nowhere.

  This phase reports *that* a definition moved. Naming the facet that moved is
  the next one. See
  [Trace a definition over time](https://morzecrew.github.io/bloomery/how-to/trace-a-definition-over-time/).

- **Composition is no longer a dependency basis.** `DependencyBasis` had five
  members and one of them, `transitive`, could never be produced: a derivation
  carries the steps it composed, each with its own basis, so nothing was left
  for a composed step to claim. It is gone, and the rule that names a
  composition is unchanged — R005 is reached from a derivation having more than
  one step rather than from any basis.

  Nothing an author writes changes, and nothing about what the compiler admits
  changes: transitive closure is still admitted and still proved. What changes
  is that a closed vocabulary stops naming a distinction the compiler does not
  draw.

- **A mart can require declared premises.** Every semantic fact carries a grade
  saying how bloomery obtained it — `LOCKED` if somebody wrote it down or it
  follows necessarily from something they did, `ASSUMED` if the compiler worked
  it out soundly on its own. A mart can now refuse to rest on the second kind:

  ```yaml
  marts:
    statutory_revenue:
      measures: [net_revenue]
      requires_evidence: locked    # declared premises only
  ```

  The default is `assumed`, and leaving the key out is byte-for-byte what you
  get today. There is no `open` — that is the absence of the annotation, not a
  third setting. A violation is refused at compile time (`InsufficientEvidence`)
  and names the consumer, the measure, the fact and how the compiler got it,
  because a refusal that only says "insufficient evidence" is one a team works
  around by deleting the requirement.

  This sits strictly above the proof floor: every fact a strict mart refuses had
  already closed its obligation, so the project was sound either way. The
  question is authorship, not correctness.

  An entity's key determining its own columns now grades `LOCKED` rather than
  `ASSUMED`. It is reached mechanically, which is what `derived` means to the
  soundness question — and it is entailed by a key the author declared, which is
  what the authorship question asks. Left as it was, a strict mart would have
  refused every project with no remedy available, since there is nothing an
  author can write instead of a declared key.

- **The gold layer is in the lineage graph.** A mart is a node — `mart.<name>`,
  a rollup under the same prefix — so `bloomery lineage --node
  metric.gross_revenue --direction downstream` now names `order_items`, the
  relation that will actually be rebuilt, and not only the metrics and
  dashboards above it. Upstream from a mart walks back through the metrics it
  carries into the source columns behind them.

  ```console
  $ bloomery lineage specs/ --node exposure.finance_extract --direction upstream
  exposure.finance_extract  (upstream)
    canonical.quantity                   --requires-->           metric.gross_revenue
    canonical.unit_price                 --requires-->           metric.gross_revenue
    mart.order_items                     --depends_on-->         exposure.finance_extract
    metric.gross_revenue                 --measure-->            mart.order_items
    order_item.quantity                  --canonical-->          canonical.quantity
    order_item.unit_price                --canonical-->          canonical.unit_price
    source.shopify__order_lines.$.qty    --direct-->             order_item.quantity
    source.shopify__order_lines.$.qty    --recipe:from_total-->  order_item.unit_price
    source.shopify__order_lines.$.total  --recipe:from_total-->  order_item.unit_price
  ```

  This is what an exposure's `marts:` entry always meant: a mart-only consumer
  used to come back from an upstream walk with nothing above it.

  A mart's **columns** are not edges — the entity columns it flattens come from
  a later compile stage, and waiting for that would cost the walk its ability to
  answer on a project that does not compile. So a change to a mart dimension no
  metric reads reaches the mart in fact and not in the graph; `plan()` still
  reports it. `mart` also joins the reserved entity names, alongside `canonical`,
  `exposure`, `metric`, `source` and `step`.

- **The lineage graph has a sink.** `bloomery lineage --node metric.<name>
  --direction downstream` used to stop at the metrics composed from the one you
  named, because everything that *consumes* a bloomery project lives outside it.

  An `exposures:` document declares those consumers — a dashboard, a notebook, a
  reverse-ETL sync — with a kind, an owner, and the metrics and marts it reads.
  Each becomes `exposure.<name>` in the graph, so downstream from a metric now
  reaches the dashboards that read it and upstream from a dashboard reaches the
  source columns behind it.

  ```yaml
  exposures_version: 1
  exposures:
    weekly_revenue_review:
      kind: dashboard
      owner: analytics@example.com
      depends_on:
        metrics: [gross_revenue, order_count]
        marts: [order_items]
  ```

  `Plan.affected_exposures` names the consumers a diff reaches, computed from the
  changed marts as well as the downstream metrics — that is the difference
  between "this is breaking" and "this is breaking, and here is who to tell".
  dbt gets `models/exposures.yml`; Cube and SQLMesh have no such concept and get
  nothing, with nothing refused. An exposure naming a metric or mart the project
  does not declare is refused (`DanglingExposure`): a dangling dependency
  matches no change, so the impact report would come back naming nobody.

- **Every request the planner answers carries its derivation.** `QueryPlan.semantic`
  is no longer optional: four request shapes used to come back with no plan at
  all — a metric computed from others, a semi-additive measure, a cumulative
  one, and two metrics restricted differently — plus a fifth, a `derived:` input
  read at an offset. They were answered *correctly*; nothing could say why.

  Five node kinds close that: `Compute` states arithmetic above an aggregate,
  `Reduce` collapses a semi-additive measure's own dimension, `Window` carries
  a cumulative frame and its `period_agg`, `Offset` states a declared shift, and
  `Filter` now names the measures it narrows. Four new proof rules authorize
  them (R014–R017).

  ```text
  Scan(sales @ sale)
    -> Filter(none)
      -> Aggregate(revenue : sale -> sale by sold_day)
        -> Offset(revenue_yoy.prior = revenue 1 year earlier over sold_day)
          -> Compute(revenue_yoy = current - prior where current = revenue, prior = revenue)
            -> Project(sold_day, revenue_yoy)
  ```

  `plan.semantic.render()` prints it; `.proofs` walks the rules; `.serialize()`
  gives canonical JSON. It is evidence about the answer, not the machinery that
  produced it — the SQL is still built alongside rather than lowered from the
  plan.

  With it, the planner claim the docs were holding back is published: *if
  bloomery returns a semantic query plan, every multiplicity-changing operation
  in it is justified by a documented inference rule, and a request whose
  derivation it cannot construct is refused.*

- **The correctness claim, stated precisely.** A new concepts page, *What bloomery
  proves*, and a paragraph in the README saying the same thing in one line:

  > bloomery does not prove truth. It proves preservation of declared semantics.

  The page draws the boundary the claim needs to be checkable — representation
  safety against query answerability, why unknown is not treated as safe, why a
  target running your SQL is not evidence of anything, and the six things
  bloomery explicitly cannot establish, starting with whether your declarations
  are true.

  It also writes down the test every correctness sentence in these docs now has
  to pass: what property is proven, from which declared facts, at compile or run
  time, and what stays outside.

- **A rollup becomes a Cube `pre_aggregations` block.** The rollups a marts
  document declares land on the cube of the mart they name, listing the measures
  each carries and the dimensions it keeps:

  ```yaml
  pre_aggregations:
    - name: order_items_monthly
      type: rollup
      measures: [CUBE.gross_revenue]
      dimensions: [CUBE.order_customer_id]
      time_dimension: CUBE.ordered_month
      granularity: month
  ```

  What is in the block is the safety bound. A query naming a measure the rollup
  could not prove re-aggregable, or a dimension it dropped, cannot match it, and
  Cube answers from the mart. A rollup adds no cube and no view — it is a key
  inside its parent's document — so nothing gains a second surface serving the
  same measures.

  `time_dimension` appears when the rollup keeps exactly one role-playing date
  bucket, which is the only kind of kept column carrying the `granularity` Cube
  requires beside it. No `refresh_key` is emitted; Cube's default applies.

  Note that Cube builds its own copy of the aggregate, from the parent cube's
  table — it does not read the gold rollup model the SQLMesh and dbt targets
  build. Emitting both targets materializes the same aggregate twice.

- **A mart can be rolled up, and an unprovable rollup is refused.** The marts
  document takes a `rollups:` key beside `marts:`: a rollup names the mart it
  derives from with `of:`, the columns it groups by with `keep:`, and the
  measures it carries. What it *drops* is derived — every other column of the
  parent — because listing both is two statements of one fact that will
  disagree.

  It compiles to an ordinary derived gold model on SQLMesh and dbt:
  `SELECT keep…, agg(expr) … FROM <parent> GROUP BY keep…`. What makes it a
  rollup is not the SQL, which is unremarkable, but the obligation discharged
  before it is written — R013, for every measure it carries. A rollup carrying
  a `distinct_count`, a `semi_additive`, a `non_additive` or a `snapshot`
  measure is refused with `UnprovableRollup`, as is one carrying a measure the
  parent does not store, one whose `filter:` or `cumulative:` the aggregate
  would silently drop, and one that keeps every column of its parent and so
  drops nothing.

  **A rollup is never chosen for you.** It is not a measure owner and not a
  covering mart, so no request is answered from it and no query is quietly
  redirected to monthly totals. Choosing to read a rollup instead of the detail
  is a planner capability that does not exist yet. This holds by construction
  rather than by a filter: a rollup lands on `ProjectIR.rollups`, and the
  measure-ownership rule and the planner's covering-mart search both read
  `ProjectIR.marts`.

  Cube `pre_aggregations` — the emitted form of this on that target — is not in
  this release.

- **R013 — a rollup mart's obligation, and the grain half it does not
  re-derive.** `prove_mart_rollup` takes a mart and the dimensions a rollup of
  it would keep, and answers per measure with a proof or a refusal.

  The grain question is cited rather than asked again. A `GrainRef` holds entity
  *key* columns, while a rollup groups by a mart's columns — `customer_segment`
  is not a key and `ordered_month` is not an entity column at all — so R006
  cannot state the target. It does not need to: a mart carries measures only at
  its own grain, so grouping its rows on a subset of its columns partitions a
  relation the mart has already proved. R013 premises on R008 and asks the one
  question left, which is what may be done with the values on arrival.

  Admitted: `additive`, and `ratio` where the mart carries both operands and
  each is itself additive. `semi_additive`, `non_additive`, `distinct_count`
  and `snapshot` are refused, each under its own reason and its own repair,
  because each names a different thing to change. So are the questions that
  have no subject: a measure the mart does not carry, and one declaring neither
  `agg:` nor `expr:`, which is `additive` said about nothing. And so is a rollup
  that keeps every column of its parent — the proof would be true, since
  re-aggregating over nothing is sound, and it would authorize a second copy of
  the mart, which is the opposite of the reason a rollup exists.

  Nothing consults it yet — no spec key declares a rollup and no target emits
  one. That is deliberate: a rollup looks like an emitter feature, the safety
  obligation is invisible from the emitter, and it is the half where being
  wrong answers quickly and plausibly.

- **A node can keep its identity across a rename.** Every spec kind that mints
  a lineage node — a metric, a catalog canonical field, a wired step — takes an
  optional `id:`. Where one is present the node id is built from it instead of
  the name, so `metric.mtr_7f3a9c` stays put while the metric is renamed and
  `lineage` traverses across the rename in both directions.

  The value is opaque: compared for equality, never parsed, never resolved to a
  path or an ordering. References keep naming nodes by name — `requires`,
  `requires_metrics`, a step input — and resolve through the same map the graph
  is built from, so adopting an id on one metric does not strand the edges that
  point at it from elsewhere.

  **Two nodes of one kind may not mint the same id**, and that is refused when
  the document is parsed: a copied `id:`, and an `id:` equal to another node's
  *name* where only one of the two adopted one. The second is the one a partial
  rollout writes by accident. Refused at parse rather than by a guardrail
  because `resolve()` returns the graph before the guardrail stage runs, and a
  duplicate caught there would already have collapsed two nodes into one in a
  graph the caller is holding.

  **A project with no `id:` anywhere is byte-identical.** The field never
  reaches the IR — it lives on the spec models and is consumed where the graph
  is built — so no fingerprint moves and no artifact changes.

- **`bloomery explain` shows where each semantic fact came from.** Every fact
  a plan rests on now prints with an evidence grade: `LOCKED` where a person
  declared it in a spec, `ASSUMED` where the compiler obtained it mechanically
  — a default, an inference from a type, a propagation through a proof rule.
  `ASSUMED` is not a criticism; such a fact is sound under the closed-world
  floor, and the grade records where it came from rather than whether it is
  right.

  `EvidenceGrade` is a projection of `Provenance`, five members onto three, and
  the mapping is total and tested: a provenance added without a grade raises at
  the first fact that carries it. It is **derived and never written** — there
  is no field, no argument and no spec key, because a grade an author could
  assert would be an unchecked claim about a claim.

  Nothing is required and nothing is refused. The grades exist so a project can
  see how much of its semantics is declared and how much is defaulted, which is
  the number a consumer would need before it could ask for more.

- **`bloomery check` — a semantic gate for CI.** Load, resolve, type-check,
  prove the static invariants, report; no target emission, no warehouse, no
  credentials and no network, because compilation was already pure and this
  exposes it rather than establishing it. It prints one line per semantic
  surface it checked — entities, relationships, measures, marts, conversions,
  temporal joins — and the refusals, and exits `1` on a refusal like every
  other command.

  It is a separate command from `resolve` rather than an exit contract grown
  onto it, and the two cannot disagree about that exit code: both read one
  `SpecEvidence`. What differs is the question. `resolve` is an author's
  worklist — which metrics are computable, what is missing for the rest;
  `check` is a gate's summary of whether what the project declares holds.

  Each verb names the process a count came from rather than a verdict: marts
  are `checked`, never *safe*, because a guardrail refusal is reported over the
  draft it was handed. The bloomery-owned quality mart is not counted — it
  attaches after the guardrails, so nothing checked it and nobody wrote it.

  **No total and no percentage**, which would imply a coverage nobody proved,
  and where analysis stopped before an IR existed the counts are reported
  *unavailable* rather than zero — a zero reads as a surface checked and found
  empty. `SpecEvidence` gains `checked`, a `CheckedSurfaces` or `None`, so a
  Python caller reads the same numbers.

  An unreachable metric and an open decision are reported and do not fail the
  gate: they say the mappings are incomplete, not that what is written is
  wrong.

- `bloomery.transforms` exports `CONVERT_TRANSFORM`, the `convert` chain
  step's authored name, beside `CONVERT_MARKER`, which is the SQL token it
  lowers to. Two places name it now — the registration and the surface count —
  and a count spelling it differently would report every project as converting
  nothing.

- **A rollup now has to answer two questions, and they are asked separately.**
  `can_roll_up` says whether values may travel from one grain to another; it
  has never said anything about what may be done with them on arrival, and
  nothing in the semantic package read a measure's additivity at all. Two
  rules close that:

  - **R011** — an additive measure may be summed across a rollup its grain
    proof permits. The grain proof is carried as a premise rather than
    restated, so one tree holds both facts a reader needs.
  - **R012** — a ratio is recomputed from operands that each roll up, never
    summed. Its premises are R011 answers, one per operand, because a ratio is
    sound at the target grain exactly when its inputs are.

  They compose rather than nest, and the order is what makes a refusal useful:
  a measure whose grain proof fails gets the grain refusal, so an author is
  sent to the relationships; a measure whose grain proof passes and whose
  additivity is wrong gets a refusal naming the metric. A single rule
  answering both could not tell those apart. Both are expressed *beside* the
  additivity guardrail rather than replacing it (S-0005/D-3).

- **Four semantic corpus cases**, completing the set S-0056/initial-case-set named:
  `008-ratio-rollup` (averaging per-order quotients weights the orders instead
  of the items), `009-null-denominator` (a zero-denominator row contributes to
  the numerator and moves cost onto units that did not incur it),
  `010-many-to-many-bridge` (every edge is `many_to_one` and the fan-out is a
  property of the path), and `011-timezone-boundary` (a zoneless local
  timestamp read as UTC puts an order in the wrong month).

  Two of them are the corpus's first **`unguarded`** cases — the word S-0056
  minted for a case whose guard does not exist yet, unused until now. Both
  compile, plan, and return the wrong number, and say so rather than being
  written as fictions or left out.

- **A request whose measures live on different grains is answered, where the
  join can be proven safe.** It used to refuse: summing across grains
  double-counts, and no single mart holds both measures at their own grain.
  There is a correct answer that no single scan can give — aggregate each
  measure on the mart that owns it, then join the results — and the planner now
  builds it.

  Each branch is planned exactly as the single-mart request it is, and bloomery
  composes the join itself: the branches become CTEs, their keys are `UNION`ed
  into the domain of groups the answer has, and each branch is left-joined back
  onto that domain on `IS NOT DISTINCT FROM`. So a group present in one branch
  only survives, and a NULL group meets the other branch's NULL group instead
  of splitting in two. It is a full outer join written the long way — the same
  shape the reconcile emitter already uses, and for the same reason:
  PostgreSQL will not plan a `FULL JOIN` on a null-safe condition. No join
  happens before an aggregate, so nothing can fan out; joining raw rows at
  query time stays refused.

  One condition is checked before anything is planned, and a request failing it
  keeps the refusal it had: every requested dimension is present on **every**
  branch and is the *same* dimension on each — same source entity, same source
  column. A name both marts carry and mean different things by (`order_id` on a
  mart based at `order` and on one based at `order_item`, where it is the
  foreign key) is refused, and the message names both origins.

  **Filters and the row policy** are held to that same rule and to nothing
  else. Each is placed on every branch, resolved to that branch's own spelling
  of the dimension — `region` on the mart based at `order`, `order_region` on
  the one that flattened its way there — and never duplicated onto a column
  that merely shares a name. A restriction one branch cannot evaluate refuses
  the whole request: applied to some branches and not others it does not
  narrow the answer, it puts a restricted number beside an unrestricted one at
  the same key and reports nothing. The refusal names each mart and what it
  carries, because the fix is a mart change.

  **`order_by` and `limit`** apply to the joined result. Both would be wrong
  inside a branch — an order is undone by the join and a limit answers from a
  prefix of one branch — so they are rendered on the composed statement, with
  `S-0028`'s clamp unchanged. The ordering states `NULLS LAST` in both
  directions rather than leaving it to the engine: the join mints a NULL group
  on purpose, and where a NULL sorts is a per-engine *setting*.

  **A metric whose components live on different marts is computed above the
  join.** A ratio becomes `SUM(num) / NULLIF(SUM(den), 0)` and a `derived:`
  metric its own expression, each operand aggregated by the mart that owns it
  and combined once over the joined result — which is not the number a
  row-level expression aggregated afterwards gives. The branches are asked for
  the components; the requested name exists only in the composed projection.
  Two shapes stay refused: a component that itself needs two marts, and a
  derived input read at a time offset, which names a grain no branch produced.

  `QueryPlan.marts` names every mart a plan read — `mart` keeps its meaning as
  the first of them — and the explanation prints one `branch:` line per mart.
  The semantic plan gains a `JoinAggregates` node carrying **R010**: each
  branch holds one row per key because of the aggregate beneath it,
  structurally, never because the data happened to look that way. Where a
  metric is computed above the join the semantic plan is withheld rather than
  stated: the node vocabulary is a scan, a filter, an aggregate, a projection
  and a join, and naming the metric in the projection would claim the join
  produced a column it does not produce.

- **A distinct count has a word of its own: `additivity: distinct_count`.** A
  `count_distinct` measure could not be declared at all. `additive` was
  refused — summing per-group distinct counts double-counts an identity present
  in several groups — and the refusal's own advice, `non_additive` with a
  `derived:` block, named a decomposition a plain distinct count does not have.

  `distinct_count` declares what the measure is: `count_distinct` over the
  column that identifies what is counted, computed from rows at whatever grain
  a request asks and never rolled up from a coarser result. MetricFlow and
  Cube emit it as the measure they already knew how to; the planner states it
  in the single-mart semantic plan and keeps it out of the aggregate-then-join
  path, where a branch is a rollup and two branches' distinct counts would be
  summed without the disjointness proof nothing supplies. The explanation
  reads `distinct count — …` rather than `additive`. Either half without the
  other is refused: `distinct_count` over any other aggregation, and
  `count_distinct` under `additive`, whose remedy now names the word.

  `snapshot` stays in the resolved vocabulary and out of the authored one. Its
  declaration already exists — `semi_additive: {over: <axis>, rule: last|first}`
  names the axis and the time selection a snapshot needs before any cross-time
  aggregation — and a second word for the same fact is the two-spellings
  problem `ratio` just left behind.

  **Migrating.** This change refuses nothing that compiled without it. A distinct
  count kept out of a project because no word accepted it can now be declared. Corpus
  case 007 pins both outcomes: the `additive` claim refused, the
  `distinct_count` declaration planned to the correct number.

- **`additivity: additive` is checked rather than trusted.** The additivity
  guard read only metrics declared `non_additive` or `semi_additive`, so the
  one declaration nothing verified was the one most projects write. Two false
  shapes are now refused as `FalseAdditivityClaim`:

  - an `avg` or `median` declared additive — rolling one up re-aggregates an
    aggregate, weighting each group equally instead of each row, so the answer
    is wrong wherever groups differ in size. A `count_distinct` fails for a
    different reason: summing per-group distinct counts double-counts any
    entity present in more than one group;
  - a measure whose entity key carries a date or timestamp **and whose mart
    offers that column as a dimension** — `one row per account per day` means
    each row is a point-in-time snapshot, and a mart flattening `as_of_day` is
    what makes summing across the period possible in the first place.

  The mart half of the second rule is not a technicality. A key alone cannot
  tell a snapshot from a redundant composite: an entity keyed
  `(payment_id, paid_at)` is one row per payment, and telling that author to
  declare `semi_additive` over `paid_at` would assert a rollup axis that does
  not exist. Where no mart exposes the column, there is nothing to sum across
  and nothing to refuse.

  Both compiled clean before, and both answer with a plausible wrong number,
  which is the failure class this compiler exists to refuse.

  **The accepted aggregations are an allowlist**, not a list of bad ones:
  `sum`, `min`, `max` and `count` roll up soundly, and an `additive` claim over
  anything else is refused — including a spelling bloomery does not recognise,
  since `agg:` is a free string that nothing validates. Each refusal names the
  repair for its own aggregation; an unrecognised one says plainly that the
  claim could not be checked rather than that it is false.

  **Only `sum` triggers the snapshot rule.** A `min`, `max` or `count` over a
  snapshot asks an honest question — the lowest balance in the period, the
  number of account-days — that repeated state does not corrupt.

  **Migrating.** Neither refusal is silent and both name the fix. An average
  becomes `additivity: non_additive` with `ratio: {numerator, denominator}`
  over the two additive quantities it divides — the quotient is then computed
  at query time, from sums, which is the only way it rolls up correctly. A
  snapshot becomes `additivity: semi_additive` with
  `semi_additive: {over: <the date in the key>, rule: last}`; the message names
  both the axis to declare and the ones the measure stays additive across.

  A temporal column *outside* the key is untouched: an `order` keyed on
  `order_id` with an `ordered_at` timestamp is an event, not a snapshot, and
  summing its amounts was never in question. So is a mart that flattens some
  other date, or that carries a different measure.

  `Additivity` also gains `ratio`, `distinct_count` and `snapshot` as members.
  The authored `additivity:` keyword still accepts its three words — the new
  members are the resolved vocabulary, not new syntax, and nothing mints them
  yet.

- **dbt is a complete quality target.** `quarantine:` and `reconcile:` on an
  entity, and the quality mart that counts over both, compiled for SQLMesh and
  raised `UnsupportedByTarget` for dbt. All three now emit: a
  `models/silver/<entity>__reject.sql` incremental model, a
  `macros/replay_<entity>.sql` run-operation, a
  `models/silver/<check>__reconcile.sql` comparison with its singular test, and
  `models/gold/mart_data_quality.sql`.

  The three refusals were one claim — a target-coverage sentence written when
  this emitter produced no audits at all — and it outlived the emitter it
  described by two releases. A `flag` rule on a Tier 2 step output was the last
  thing to hit it: the rule has nothing to do with steps, it just puts a quality
  mart in the project.

  **Replay is `dbt run-operation replay_<entity>`.** Rebuild the reject table
  first: replay re-runs the current mapping against the rows the table holds, so
  one built before your correction landed still says the row fails. The macro
  form is forced rather than chosen — the statements name relations through
  `{{ ref(...) }}`, which resolves inside dbt's Jinja and nowhere else, so a
  loose `.sql` file would be runnable by neither dbt nor a SQL client. The three
  statements run in one explicit transaction. bloomery still executes nothing.

  **Two operational facts.** A re-delivery keeps `first_seen` and advances
  `last_seen`, which is what the retention window measures from. And
  `dbt build --full-refresh` **loses resolved reject rows** — the rebuild sees
  only what is currently quarantined. That is accepted rather than prevented:
  the history derives from bronze the refresh is rebuilding anyway, and a model
  that refused to full-refresh would be one you could not recover.

  `run_id` is filled on dbt, from `invocation_id`, and stays declared-but-NULL
  on the pinned SQLMesh, which exposes no run-identifier macro.

  Still refused, and unrelated to each other: Tier 3 `python_model` steps, and
  `on_fail: quarantine` on a *step output* — the latter on **every** target,
  since a step output has no ingestion-metadata key for a reject table and a
  `steps:` wiring has no `quarantine:` block. It shares a word with the
  entity-level policy and nothing else.


- **A merged entity can be cleaned.** `quality:` rules, `dedupe:` and
  `quarantine:` — with its reject table and replay — now work on an entity built
  from more than one mapping. Union merge shipped without them, which covered
  only pre-cleaned sources; dirty bronze landing as text and being cleaned on the
  way to silver is the shape the project's own lakehouse example is built to
  demonstrate, and the two did not compose.

  The rules are **one set, evaluated once over the merged relation, whose inputs
  are per source**. A coercion rule compares the produced column against the raw
  paths *that branch* reads; an `in_enum` rule admits what *that branch's*
  `enum_map` chain maps. Each branch computes its verdict below the union and the
  rule reads the result, so one rule judges rows from sources sharing no column
  name. Carrying one mapping's paths into a rule the union evaluates — the
  shipped shape's reason for refusing this outright — would have read a JSONPath
  off a relation that need not have it.

  Every mapping must declare the **same** rules for a column they both produce;
  two that disagree are refused with both documents named, because a rule set
  taken from one would silently drop what the others wrote. A column only one
  mapping produces is not refused: its rules join the entity's set, and on a
  branch that maps nothing the coercion marker reads "no sources, no evidence"
  rather than reporting every one of that source's rows as a failed cast.

  `dedupe:` sorts by `_source` immediately ahead of `_source_row_id`, which is
  unique only within one source relation — without it two rows from different
  sources on one key compare equal and the survivor is undefined. The reject
  table stays **one per entity**, and each row records which mapping produced it,
  so replay re-runs that row's own mapping instead of applying one of them to
  all. The collision audit moves off the model onto the union stage: with dedupe
  in between, a key held by two sources is collapsed before the model exists, and
  an audit reading the model would pass on exactly the data it exists to refuse.

  `_source` is now a column of the merged silver relation on every path to it.
  It reached the relation before only because a merged entity carried no rules
  and the model was `SELECT *` over the union.

- **Metrics over time: period-over-period, cumulative windows and metric filters.**
  "Revenue vs. the same month last year" is expressible. A metric may now be
  `derived:` — an expression over other metrics, each read through an alias and
  optionally at an `offset:` of a fixed `window:` ("1 year") or the start of a
  containing period (`to_grain: month`). The alias is the mapping key rather than a
  field, because the interesting case names one metric twice.

  `cumulative:` lowers at last, in both its forms: a trailing `window:` and a
  `grain_to_date:` accumulation. It sits beside `agg:`/`expr:` rather than replacing
  them — the additivity describes the measure, the window describes how the measure
  accumulates.

  A metric may carry a `filter:` — typed clauses, never a SQL string — so
  `paid_revenue` is a metric rather than a convention every caller has to remember.
  Values are checked against the flattened column's declared type at compile time and
  are never cast; the restriction is reported in the plan's explanation, so a filtered
  number is never presented as its unfiltered sibling. The dimension must be a bare
  `^[a-z][a-z0-9_]*$` identifier — the one place a member name reaches a template that
  does not quote it, where every other field name reaches SQL through SQLGlot.

  Two boundaries stated up front. A cumulative metric asked for at a grain coarser
  than it accumulates to collapses each period to one value, and `period_agg:`
  says how — **`last` by default**, so a month-to-date metric asked for by month
  reports the accumulation at the month's end. That is this project's one
  deliberate divergence from MetricFlow, whose default is `first`: on a month
  totalling 257 it reported 100, the running total on the first day. Write
  `period_agg: first` or `average` to ask for something else. And
  `cumulative:` on a `semi_additive` metric is refused: the
  `over:` dimension is a date role and a window accumulates along that same axis,
  so the two lower into a number with no reading.

  A derived metric's inputs are its dependency edges: they need not be repeated in
  `requires_metrics:`, and reachability, cycle detection and the planner's coverage
  precheck all follow them. **Cube refuses derived and cumulative metrics** with
  `UnsupportedByTarget` naming the construct — it compares periods at query time
  rather than as a stored measure definition, and has no `grain_to_date` equivalent —
  and emits metric filters as measure filters. The MetricFlow manifest carries all
  four. S-0050.

- **Currency conversion.** `convert` now lowers, against a dated rate relation the
  catalog declares as `fx_rates:` — the relation plus its from/to/rate/valid_from/
  valid_to columns. The transform reads
  `{convert: [<from>, <to>, <date field>]}` and emits an as-of lookup of the rate
  that was current on the anchor's date, so a EUR amount becomes the USD it was
  worth *then*. A multi-currency business can express a converted metric: write the
  conversion into a field the catalog declares in the target currency, and adding it
  to a native amount in that currency is ordinary same-currency arithmetic.

  A date that no rate interval covers converts to `NULL` rather than to a neighbouring
  rate, and both interval ends are required — one end is not an interval, and a
  lookup with only a lower bound matches every rate at or before the anchor. Without
  `fx_rates:` in the catalog `convert` is still refused at emit, now with a message
  naming the declaration that would lift it. S-0040/phase-1-historicalfanout (§5.4.)

- **Historical dimensions can be used in marts.** A `flatten:` step onto an
  `scd: type2` entity now takes an `as_of:` anchor — a date or timestamp column of
  the mart's base — and emits a validity predicate, so each fact carries the
  dimension version that was current when the fact happened. Point-in-time
  attribution ("revenue by the segment as it was then") is expressible; without an
  anchor the flatten is still refused, and a `base:` on a historical entity still is
  too. S-0040/phase-1-historicalfanout (§5.3.)

- The CLI's exit-code contract gained `3`: an exception no handler claims prints
  its traceback under an "internal error, please report" line instead of escaping
  raw, and a broken pipe (`bloomery schema | head`) now exits `0` quietly.

- The YAML spec loader refuses adversarial shape with the limit named: documents
  over 5,000,000 characters, nesting past 120 levels, aliases expanding a document
  past 10× its written nodes (floor: 10,000, so small documents get slack), and an
  alias inside its own anchor (a recursive value) are `SpecParseError`, never a
  `RecursionError` or memory exhaustion. Ordinary anchors and aliases are unaffected.

- **`direct:` now works on a merged entity.** It was refused outright: `direct:` is
  declared per mapping, so an entity built from several could carry a path on one source
  and none on another, leaving the `<field>__direct` shadow NULL for the other's rows —
  indistinguishable from a genuinely NULL direct value, with the reconciliation audit
  either reporting a disagreement that is not there or quietly no longer checking.

  What actually blocked it was arity, not NULLs: one shadow projection stood for every
  source, so each branch would have carried the other's extraction — a `$.price` read off
  a relation that has no `$.price`. The shadow now fans out per source like every other
  lowering, and each branch reconciles against the path *its own* mapping named. The
  entity still gets one shadow column and one reconciliation audit.

  What is refused is narrower and is disagreement about whether the conflict exists:
  among the mappings that produce a column, all record a `direct:` path or none does,
  with both documents named. A column only one mapping produces is unaffected.

- **The SQLMesh target emits `config.yaml`.** Its output was not a project:
  `sqlmesh` answered "SQLMesh project config could not be found" and read none of
  the models, while the dbt target had emitted `dbt_project.yml` all along. The
  file carries the dialect you compiled for and a `model_defaults.start` derived
  from the catalog's `date_dimension.start_year`.

  The start is the substance. Without one SQLMesh backfills every
  `INCREMENTAL_BY_TIME_RANGE` model over a **single day** and reports success, so
  a config carrying only the dialect would have handed you a project that plans
  green with one partition of history.

  No `gateways:` block, for the reason no `profiles.yml` is emitted for dbt: a
  connection carries hosts and credentials and the compiler reads no environment.
  Supply one through `SQLMESH__GATEWAYS__…` rather than by editing the emitted
  file — SQLMesh keeps the connection beside the project settings, so the next
  compile overwrites it. A project that backfills by time and declares no catalog
  date dimension gets no `config.yaml` at all, because there is no honest start to
  put in it — where "backfills by time" means the kind a model is *emitted* with, so
  an entity declaring `scd: type2` does not withhold the file: it is snapshotted, not
  time-ranged, and reads no start.

- **MetricFlow is a compile target.** `--target metricflow` (or
  `Target.METRICFLOW`) writes one `semantic_manifest.json` — the same manifest
  `emit_manifest` has always returned and the planner has always hydrated, which
  until now no CLI invocation could put on disk. A project with no marts emits no
  artifact, the rule the Cube target already applies: MetricFlow has no silver
  surface, and an empty manifest is a file claiming a semantic layer that is not
  there.

- **`on_fail: flag` on a Tier 2 step output.** A `sql_model` output carrying a
  `flag` rule now emits `_quality_flags` and `_quality_ok` on its relation, built
  by the same lowering every silver entity goes through. S-0034 made quality
  rules on step outputs the reason data quality and the step registry ship as a
  pair, and one of three dispositions had landed.

  The refusal it replaces was true about Tier 3 and wrong about Tier 2: `flag`
  needs a `SELECT` to project into, a `python_model` writes its rows in Python and
  has none, and a `sql_model` *is* one. An output with no `flag` rule is
  unchanged — the two columns follow the rule, not the tier.

  `on_fail: quarantine` stays refused on both tiers, now permanently and with the
  reason: routing a row means writing `<output>__reject`, which is keyed on the
  ingestion metadata a step wrote none of, and `quarantine.retention` is required
  wherever the disposition appears with no `quarantine:` block in a `steps:`
  wiring to declare it. Route in a downstream mapped entity instead.

- **A conversion out of an undeclared currency is refused.** *This is a breaking
  change; the fix is one line per converting field.* `convert`'s first argument
  says what the column holds before the conversion, and nothing checked it — so
  `{convert: [JPY, USD, paid_at]}` written over euros read the yen rate, applied
  it to euros, and compiled clean. Every cast succeeds and the rate relation has
  the row asked for; the answer is wrong by whatever the two rates differ by.

  The input now needs a fact to be checked against, declared on the mapping's
  field:

  ```yaml
  amount_usd:
    currency_in: EUR                     # new; required where the chain converts
    from: "$.amount"
    transform: [{to_decimal: [12, 4]}, {convert: [EUR, USD, paid_at]}]
  ```

  It goes on the mapping rather than the canonical field because a canonical
  field is shared across mappings, and one fed by a euro feed and a dollar feed
  would need two answers for one declaration. A key field takes it too, on the
  same terms.

  **A chain declares once**, which is the other half of the change: each step's
  input is the previous step's output, so converting through a bridge currency
  where no direct rate exists needs one declaration and is now *accepted* —
  `EUR → CHF → USD` was refused before this, on the intermediate step, with a
  message written for a single conversion. The column's currency is what the
  last conversion produces.

  Refusals name what was being held where the chain broke, and cite `R009`.
  Per-row denomination — `currency_in: {column: currency_code}` — parsed and
  was refused as *unbuilt* rather than invalid; it is lowered by the entry at
  the top of this section, so nothing in this release refuses it.


- **A ratio metric declares `additivity: ratio`, and `non_additive` with a
  `ratio:` block is now refused.** *This is a breaking change; the fix is one
  word per metric.* A ratio is stored as its operands and never as the
  materialized quotient — `SUM(num)/SUM(den)` and `AVG(ratio)` differ, and the
  second is what a numeric-looking column invites — and until now the only way
  to say so was to declare the metric `non_additive` and put a `ratio:` block
  beside it. That spelling made the additivity a field the compiler read for
  one thing and the author wrote for another.

  ```yaml
  average_order_value:
    requires_metrics: [revenue, order_count]
    additivity: ratio                      # was: non_additive
    ratio: {numerator: revenue, denominator: order_count}
  ```

  A `ratio:` block under any other word, and `additivity: ratio` with no
  `ratio:` block, are both refused as `InvalidMetricShape` naming the fix.
  Nothing else moves: the metric is still recomputed at query time, still
  never a stored measure, still lowered to MetricFlow's `RATIO` metric and to
  Cube's `{num} / NULLIF({den}, 0)`. **Artifacts change in two places** — Cube
  writes `meta.additivity: ratio` on the calculated measure, and the metrics
  and catalog JSON schemas publish the new word — so every fingerprint
  downstream of a project with a ratio moves with them.

  A generated metric moved too: `quality_quarantine_rate`, the rate the data
  quality mart carries, is now a `ratio`.


- **`DialectPort` requires `begin_transaction`**, and `register_dialect` now
  refuses a port missing any protocol member instead of letting it fail with an
  `AttributeError` mid-emission. A `Protocol` is structural, so an extension
  port can satisfy a type checker and omit a member; the registry is global, so
  such a port is a latent failure for whichever code path reaches it next. Every
  shipped port subclasses `SQLGlotDialect` and is unaffected: it supplies the
  `BEGIN` default, which the Trino port overrides to `START TRANSACTION` —
  Trino rejects `BEGIN` outright, which is why the member exists.


- **`canonical`, `metric`, `source` and `step` are reserved entity names.** Those
  four are the lineage node-id prefixes, and an entity field is `<entity>.<field>`
  with no prefix — so an entity named `metric` with a field `revenue` produced the
  same id as a metric named `revenue`, in `lineage`, in `explain`, and in anything
  keying on `Node.name`. The ids are published, so the collision is refused rather
  than the ids re-spelled.

  Breaking for a project using one of the four: rename the entity. The refusal is
  unconditional rather than fired only on a real collision — a spec whose validity
  depends on a metric someone adds later, in another file, teaches an author about
  the reservation at the worst possible moment. A step output is bound by it too:
  it is named after the last segment of the relation its wiring binds.

- `convert` takes **three** arguments where it took one: `{convert: [EUR, USD,
  paid_at]}` instead of `{convert: USD}`. A rate is a dated fact, so the old
  signature named no rate that exists — it was incomplete rather than merely
  unimplemented, which is why it was refused at emit rather than finished later. No
  spec that compiled before is affected: every spec carrying the old spelling was
  already refused.

- `CurrencyMismatch` names the fix that is available rather than one fixed sentence:
  converting, where the catalog declares rates; declaring rates or deriving upstream,
  where it does not. The rule itself is unchanged and still has no escape token.

- `ProjectIR.bloomery_ir_version` is **11** (was 6), across five shape changes in this
  release: `MartJoinIR` gained `as_of` (7), `ProjectIR` gained `fx_rates` (8),
  `MetricIR` gained `cumulative`/`derived`/`filter` (9), `CumulativeIR` gained
  `period_agg` (10), and `SourceColumnIR` gained the branch facts a merged entity's
  rules read — `sources`, `enum_values`, `enum_spellings` (11).
  `plan()` refuses to diff across versions; recompile both sides with one compiler.
  Every project's fingerprint moves, because the version is itself part of the
  canonical stream — `as_of` on its own would have moved only the fingerprints of
  projects that have mart joins, which is why the version had to move for the rest.

- Emitted artifacts name an `scd: type2` entity's validity interval `valid_from` /
  `valid_to` on **both** targets: the SQLMesh kind clause states them explicitly
  (they were already its defaults) and dbt snapshots rename theirs from
  `dbt_valid_from` / `dbt_valid_to`. Bloomery owning the two names is what lets one
  as-of predicate serve both targets. **Migration:** a dbt project with existing
  snapshot tables must rename their `dbt_valid_from` / `dbt_valid_to` columns to
  `valid_from` / `valid_to`; dbt locates a version's interval by the configured
  names, so a table still carrying the old ones no longer matches the config that
  reads it. Rename before the next `dbt snapshot` run, on a backup.

- A `type2` entity may no longer declare a field named `valid_from` or `valid_to`
  (`ResolutionError`); the snapshot writes those, so the relation would hold two
  columns of one name. On a `type1` entity both stay legal.

### Removed

- **`quarantine:` on an `scd: type2` entity.** The pair compiled and produced a
  replay merge that could not work: replay admits a row by the entity's own
  columns, and a type 2 relation carries the validity interval its framework
  maintains as well — plus dbt's `dbt_scd_id`. The merge named none of them, so
  it inserted a version with `valid_from`, `valid_to` and `dbt_scd_id` all NULL
  and **reported success**. The row is present, queryable, and skipped by every
  as-of join, which is what a type 2 relation is for. Measured on both targets.

  **What to write instead**, depending on which half you need. If the history
  matters more than the recovery, declare the entity `scd: type1` and keep
  `quarantine:` — you lose versioning and keep the reject table and replay. If
  the recovery matters more, keep `scd: type2` and reduce the entity's rules to
  `flag` dispositions: no row is diverted, `_quality_flags` still records every
  failure, and the quality mart still counts them. A rule that must divert *and*
  a relation that must keep history is the combination with no correct lowering
  today.

  This is a removal of something that never worked rather than of a capability.
  No fixture combined the two, which is why replay and native SCD2 had never
  been observed failing to compose. Bringing it back is S-0003.

- `UnsupportedCumulative`. The class named reserved surface no stage lowered, and
  the surface is no longer reserved. A metric that cannot mean what it says is now
  `InvalidMetricShape`; a filter that cannot be lowered is `MetricFilterInvalid`.

- The unenforced target-capability surface: `Feature`, `TargetCapabilities`,
  each emitter's `capabilities()`, and `METRICFLOW_PLANNER_CAPABILITIES`.
  Nothing consulted them, and the tables claimed features no emitter emits.
  What a target cannot express is still refused with `UnsupportedByTarget`.

### Fixed

- **The conservation audit on an `scd: type2` entity failed correct data.** A source row
  admitted on an earlier run and quarantined on this one was counted as surviving and as
  diverted at once, so the blocking `<entity>_conservation` audit failed the build before
  any replay ran. On a retaining relation the audit checks each row now — every surviving
  bronze row is the current version of its identity, or it is diverted — and type 1 keeps
  the counting form.

- **A nested bronze path was read as a key spelled like one on four ports.**
  `$.properties.gift_note` rendered `raw:'$.properties':gift_note` on Databricks and
  `JSON_EXTRACT_PATH_TEXT(raw, '$.properties')` on PostgreSQL, Redshift and Snowflake — a
  lookup of a key literally spelled `$.properties` — so a nested path read NULL and replay
  read nothing back on those engines. DuckDB, Trino and BigQuery take JSONPath strings and
  were right. Each port renders its own accessor now.

- **A vector column on `bigquery` escaped as a `KeyError`.** The port's type lookup never
  reached the vector refusal; it is refused by name, as on every other port.

- **Replay stamps on `databricks` were session-zoned.** `resolved_at` and
  `last_evaluated_at` rendered `CURRENT_TIMESTAMP()`, an instant read through the session
  zone into a `TIMESTAMP_NTZ` column; they are UTC now, as on the other cloud ports.

- **Redshift's calendar adds an integer to the date** rather than calling `DATEADD`, a
  spelling PostgreSQL reads too, so the surrogate lane runs the spine it used to fail on.

- **A currency chain that bridges through a second currency emitted a call no
  engine defines.** `[{convert: [EUR, CHF, …]}, {convert: [CHF, USD, …]}]`
  resolved correctly and then wrote a literal `CONVERT_CURRENCY(...)` into the
  model: the rewrite ran outermost-first and the inner marker was carried into
  a copy the walk had already passed. Models compiled clean and failed on
  their first run. The rewrite now runs innermost-first.

- **A missing exchange rate was reported as a failed cast.** `convert` turns an
  unmatched amount into `NULL` deliberately, but did not declare it, so the
  implicit `coercible` rule read the vanished value as a coercion failure and
  quarantined the row with the wrong reason. Reachable before only where a
  project both converted and declared quality rules; unavoidable per row.
  Rejecting on a missing rate is still available, and now says so:
  `quality: [{rule: not_null, on_fail: quarantine}]`.

- **A catalog year below 1000 is written as four digits.** `start_year` accepts
  anything from 1, and the date spine interpolated it unpadded:
  `GENERATE_SERIES(CAST('1-01-01' AS DATE), …)`, which means whatever the engine's
  date style guesses. The same value now reaches the SQLMesh `config.yaml`, where
  `'1-01-01'` is not rejected but *reinterpreted* as `2001-01-01` — two millennia
  of backfill lost to a file the compiler wrote. Both sites pad.

- **A timestamp carrying a UTC offset is no longer silently truncated.**
  `{parse_ts: ISO8601}` over `2026-01-06T12:00:00+01:00` produced `12:00` on
  DuckDB, PostgreSQL and Trino alike — the offset discarded, the instant an hour
  wrong, and no error, no NULL and no audit anywhere in the pipeline to say so.
  `parse_ts` reads a *local wall clock* and `to_utc` is the only door into UTC, so
  such text states something the declaration already claimed to know; it now
  produces NULL, identically on every engine.

  NULL is what the rest of the system can already see: the implicit `coercible`
  rule flags it, `on_fail: quarantine` diverts the row, and the ingestion-metadata
  audit stops the run for `_ingested_at`. A `Z` suffix is deliberately kept — it
  names the zone the `timestamp` type is already in, so dropping it loses nothing.

  **This moves data on upgrade.** A source whose timestamps carry offsets stored
  plausible wrong values before and stores NULLs now. Add a `coercible` rule on
  the affected columns before promoting the upgrade, and normalise the offsets
  upstream — bloomery does not convert them, because reading the offset would make
  one declaration mean a local clock on one row and an instant on the next.

- **`{parse_ts: ISO8601}` no longer stops the run on a lowercase `t` on DuckDB.**
  ISO 8601 permits `2026-01-06t12:00:00`, PostgreSQL and Trino both read it, and DuckDB's
  cast raises *invalid timestamp field format* — so a bare entity aborted and a
  quality-carrying one quarantined the row, on text the other two ports read fine. The
  DuckDB port normalizes both separators before the cast now, through the same function
  the Trino port already used for its own version of this.

- **A `direct:` path on an entity in the quality system no longer aborts the run.** Every
  cast on such an entity is NULL-on-failure so the implicit `coercible` rule can see the
  failure — every cast except the `<field>__direct` shadow, which is built after the
  builder has run and did not inherit the shape. A direct value that would not cast raised
  an engine conversion error from the middle of the model SELECT, naming neither the
  column nor the reconciliation check. It lands as NULL now and the reconciliation audit
  reports the row as a disagreement, which is what it is.

- A metric declaring `cumulative:` no longer compiles as a plain simple metric —
  per-period aggregation where a running total was declared, which is what 0.2.0
  did, silently. It is lowered now (see Added). It was briefly refused outright
  earlier in this same unreleased window, which no release ever carried; what
  survives that refusal is narrower and named per case (`InvalidMetricShape`).

- A `coalesce`/`nullif` literal that cannot survive the cast into its column's
  decimal type — too wide for the declared `(p, s)`, or not a number — is now
  refused at typecheck. It compiled and then failed on the engine with a
  conversion error at run time.

- The SQLMesh target now refuses `incremental_by_partition` when the first
  `partition_by` column is not a date or timestamp, instead of emitting an
  `INCREMENTAL_BY_TIME_RANGE` model whose time column is not time.

- Compiling for a registered extension dialect now checks `pattern` quality
  rules against that dialect (a regex surface, literal transport) and refuses
  what it cannot carry. Extension dialects previously had patterns rendered
  with no check at all; the shipped three dialects are unaffected.

## [0.2.0] - 2026-08-31

**Known limitations, stated up front.** Keep a Changelog names six section types and none
of them is "things this release still refuses", so these are here rather than under a
heading of their own — a release note that omitted them would describe a version nobody
has.

- A merged entity may not carry `quality:` rules, `dedupe:` or `quarantine:`, may not
  declare `scd: type2`, and may not record a `direct:` path. Each is refused at compile
  time with a message naming the reason. `assert:`, `references:` and `coverage:` are
  unaffected.
- **`divide` is inexact on DuckDB.** That engine has no exact decimal division — `/` is
  float division and `//` is integer division — so the division happens in binary floating
  point and the result is narrowed back to the declared decimal. PostgreSQL and Trino
  divide exactly. Prefer `{multiply: "0.01"}` to `{divide: 100}` on DuckDB, as the shipped
  examples do.

### Added

- **The unresolved-work report** — `SpecEvidence.unresolved` states every decision a spec
  leaves open: the unavailable canonical field, **which of two edits would close it**, the
  recipes the catalog declares for it, and the metrics waiting on it. Until now a metric
  blocked because nothing carries `canonical: cogs` and one blocked because a field
  carries it and no mapping produces it came back identically, and they need edits to two
  different documents. `Gap.UNLINKED` is an entity-model edit; `Gap.UNMAPPED` is a mapping
  field, and it is where a recipe id is recorded.

  `options` is what the catalog declares, in catalog order — never ranked, never scored,
  and never chosen, including where there is exactly one. Catalog order is authored
  information (recipes are ordered by reliability), so it is the one collection on this
  surface that is not sorted. An entry appears only where it names **one** edit: a
  canonical field belonging to an entity that several mappings build is left out, because
  such an entity's columns are per mapping; the metric blocked on it is still reported
  unreachable.

  `SpecEvidence.provenance` returns alongside it — direct, recipe (with the id), or native,
  per mapped field. It was computed on every `resolve()` and discarded, and it is what a
  loop reads to know what it has already decided. `bloomery resolve` prints the open
  decisions with the ids the catalog offers; `--format json` carries each recipe's alias
  slots too. Three names bind under SemVer: `OpenDecision`, `Gap`, `RecipeOption`. See
  [Close an open decision](https://morzecrew.github.io/bloomery/how-to/close-an-open-decision/).

- **`bloomery lineage`** — the lineage walk on the command line, as a deterministic edge
  list. `bloomery lineage <dir> --node metric.gross_revenue` prints the chain back to the
  source columns with the label on each edge saying how; `--direction downstream` gives
  the blast radius of a column change, and `--format json` emits the same value the Python
  call returns. A mistyped id is refused with the spelling it thinks you meant rather than
  a bare "not found", and where nothing is close it names the id kinds instead. See
  [Trace where a metric comes from](https://morzecrew.github.io/bloomery/how-to/trace-lineage/).

- **`Direction.BOTH`** — deferred from the first release because its return shape was open.
  It merges the two walks: `nodes` and `edges` are the union of what each reached, **not**
  the subgraph induced on that union. Where an ancestor of the root also feeds a descendant
  of it directly, that bypass edge is real lineage but is not the root's, and inducing
  would carry it. For a single direction the two rules coincide, so nothing about
  `UPSTREAM` or `DOWNSTREAM` changed.

- **Lineage** — `lineage(graph, root, direction)` walks the dependency graph
  `resolve()` has always built and returns the **reachable sub-DAG**: the nodes and the
  labelled edges that say where a metric comes from, or what a source column change would
  reach. `Resolution` now carries that `graph`, which it previously computed and threw
  away, keeping only its topological order — every node in dependency order with no edges,
  which could not answer the question the structure exists for.

  Five names bind under SemVer: `Graph`, `Edge`, `Lineage`, `Direction`, and `lineage`.
  `Resolution.graph` has **no default**, so any code constructing a `Resolution` by hand
  must pass it — a `Resolution` whose graph disagrees with the one its reachability came
  from is not a state worth being able to represent.

  Sub-DAG rather than paths, deliberately: a DAG's path count is exponential in its width,
  so paths make the output size unpredictable from an input the caller holds. A caller
  wanting paths enumerates them from the sub-DAG under its own budget. `max_depth` bounds
  the walk and `truncated` says when it did — a root with no lineage returns one node and
  `truncated=False`, because bounding to nothing and finding nothing are different facts.

- **The dbt target emits singular tests** — `tests/<check>.sql`, a file whose query
  returns the rows that fail. Five constructs that raised `UnsupportedByTarget` now
  compile there, and they were one missing artifact rather than five limitations: a
  **merged entity** (lifting the SQLMesh-only restriction on the union merge), a mart
  **`assert:`** clause, a **`coverage:`** check, a step output's **audits**, and the
  **ingestion-metadata** audit an entity with `dedupe:` carries. Each names its model
  through `ref()`, so dbt orders the test after what it judges, and `on_fail` maps to
  dbt's `severity` — `fail` → `error`, `flag` → `warn`. No package and no `dbt deps`:
  a singular test is a file of SQL.

  **Read the operator contract before you run it.** On dbt a check is a separate node,
  so it runs under `dbt build` and **not** under `dbt run` — a project built with
  `dbt run` materializes its models with every bloomery check unevaluated. And
  `--warn-error` promotes a flagging check into a build failure. Both sentences are on
  the [dbt page](https://morzecrew.github.io/bloomery/how-to/emit-dbt/) **and in the
  emitted `dbt_project.yml`**, because the person who runs a generated project need not
  be the person who compiled it. A reader who has one sentence and not the other has the
  wrong model of the target. This is the one place
  bloomery's three-value disposition model does not survive intact to a target.

  Still refused there, each for a reason of its own: `quarantine:` and `reconcile:` need
  *models* rather than tests, and Tier 3 Python steps need an adapter bloomery does not
  ship a dialect for. dbt does not reach parity with SQLMesh, and this did not change
  that — what it closed was a gap in bloomery's emitter, not one in dbt.

- **Union merge** — several mappings may target one entity, and it is emitted as a
  `UNION ALL` of one projection per source in lexicographic order of source relation. No
  new syntax: two mappings name the same `target:`. Covers one shared key space with
  disjoint key sets — two shops on one platform, a region-sharded table, a post-migration
  merge. See [Merge sources into one entity](https://morzecrew.github.io/bloomery/how-to/merge-sources/).
- A `_source` provenance column on merged entities, carrying the relation each row came
  from, and a generated **blocking** `<entity>_source_collision` audit that stops the run
  when one key appears in more than one source. Disjointness is the one condition of a
  merge that compilation cannot establish.

- `bloomery.transforms.neutral_type(logical) -> exp.DataType` — the dialect-neutral
  SQLGlot type for a logical type, which `bloomery.ir.generic_type` now delegates to. A
  transform builder needs it and sits below `ir`, so the mapping has one home instead of
  two that can disagree.
- `TransformSpec.types` — a transform declaring it is passed `input_type=`, the logical
  type entering its step. The `Builder` signature is unchanged, so existing registered
  extension builders keep working.

### Changed

- **A mapping document has a name, and field provenance uses it.** `Mapping.document` is
  the name the document was loaded under — already the key that orders `Project.mappings`
  and already the prefix on that document's refusals, and until now discarded. It is set
  by the loader and is not part of the mapping vocabulary: a document declaring
  `document:` is refused rather than overwritten, and the schema `bloomery schema` exports
  is unchanged, because its audience is a spec author and this field is not theirs to
  write.

  `FieldProvenance` gains `mapping` and now carries **one entry per
  `(entity, field, mapping)`**. Where several mappings build one entity (a merged entity)
  and implement one field differently, each says so in its own entry; previously the
  collection keyed on the field alone and reported the last mapping in document order, so
  the others were not representable and the entry looked identical to a single-mapping
  one. Across the fixture corpus this recovers 4 facts that could not be stated. An entity
  built by one mapping reports the same fields it always did, each now naming that
  document. `FieldProvenance.mapping` binds under SemVer on the top-level surface;
  `Mapping.document` binds on `bloomery.spec`, where `Mapping` is exported.

  **`SpecEvidence.unresolved` is unchanged.** It still omits an open decision whose entity
  is built by more than one mapping. The identity it was waiting on now exists; what
  remains is what a worklist entry means when any one of N documents could close the gap,
  which is a decision about that report's promise rather than about names. See
  [Close an open decision](https://morzecrew.github.io/bloomery/how-to/close-an-open-decision/).


- **MetricFlow moves to 0.212**, and the emitted MetricFlow manifest changes with it:
  `minor_version` reads `"212"` where it read `"211"`. That field is part of every emitted
  manifest, so the artifact bytes move for every project even where nothing else did —
  and the hydration cache key carries the MetricFlow version (S-0031/D-2), so the first
  planning call after upgrading is a miss by construction rather than a stale hit. No
  emitted SQL and no output-column order changed. The dependency stays pinned to one
  minor (`==0.212.*`): 0.212 renamed the output-column-order parameter with no overlap,
  so a range spanning 0.211 and 0.212 would admit a version the planner cannot call.
- **`_source` is a reserved member name**, unconditionally — a field, dimension or role
  may not be called `_source` even in a project that merges nothing, because a name that
  is legal until a second mapping arrives is a trap laid for the change that adds one.
  **This can stop a `spec_version: 1` document loading**: an entity model that already
  declares a field, dimension or role called `_source` is now refused, and the fix is to
  rename it — the error names the column bloomery generates under that name. `spec_version`
  stays at 1, which is the one exception the
  [stability reference](https://morzecrew.github.io/bloomery/reference/stability/) allows
  and bounds: a reserved name can refuse a document but never reinterpret one. This is the
  first reserved name added since a release, and the exception was written down with it.
- **Two artifacts at one path are refused on dbt, as they already were on SQLMesh.**
  An audit's name comes from author-chosen parts — a mart `a` asserting `b_c` and a mart
  `a_b` asserting `c` both lower to `a_b_c` — and neither declaration is wrong on its
  own, only the pair. SQLMesh has refused this since S-0034; the dbt emitter could not,
  because until now it wrote no audit artifacts to collide. **A project in that shape
  stops compiling for dbt** and the error names the path, which is the point: it
  previously emitted both files and left whichever was written last, so a declared
  quality gate silently did not exist. Rename one of the two.
- The dbt `reconcile:` refusal no longer claims dbt has no non-blocking test — a
  singular test carrying `severity='warn'` is exactly one. The refusal stands on the
  half of its argument that survives: bloomery writes no comparison model for dbt, and
  the audit has nothing to read without one. The message says so.
- `emit/steps.py`'s shared audit producers return a body rather than a finished SQLMesh
  artifact, and each target supplies its own envelope. Internal, but it is what made one
  audit body reachable from two targets instead of one.
- `EntityIR.source` is now `EntityIR.sources`, a tuple. `bloomery_ir_version` moves 5 → 6,
  so every fingerprint changes and `plan()` refuses to diff a v5 IR against a v6 one.
  Emitted SQL for single-source entities is unchanged; only the fingerprint header moves.

- **Two names leave the public surface, one of them a `Protocol`.**
  `bloomery.dialects.registered_dialects()` enumerated the process-global dialect registry.
  Nothing inside bloomery ever called it — a compile that read the registry would not be a
  pure function of its specs (S-0033/D-56) — and D56's escape hatch does not need it: a
  caller that registered a port already holds it, so
  `unsupported_dialects(pattern, dialects=(*shipped, MyDialect()))` says the same thing
  more precisely than merging a registry it does not control.
  `bloomery.runtime.ManifestHydrator` was a `Protocol` with one implementation, used only
  to annotate `MetricFlowPlanner`'s first parameter; that parameter now names
  `LruManifestHydrator` directly. The caching seam callers actually use is the
  `fetch_l2` hook, which is unchanged.

- **`bloomery.ir.generic_type` is gone** — it was `return neutral_type(t)` and nothing
  else. Import `bloomery.transforms.neutral_type`, which is where the map has always
  lived and what a builder declaring `types` already called. One definition had two
  spellings; now it has one.

- **`bloomery.cli.serialize` is a `json.JSONEncoder`.** `as_json_value` and
  `artifacts_as_json` are replaced by `SpecEncoder`, which the CLI dumps through.
  `--format json` output is byte-identical — lists, tuples, dicts and every `StrEnum`
  now recurse through the encoder that was going to run anyway, rather than through a
  parallel walker maintained to agree with it.

- **The purity gate is ruff configuration, not a program.** `tools/check_purity.py`
  walked every module's AST to refuse `os`, `pathlib`, a clock or a random source under
  `src/bloomery/`. Ruff's `TID251` does all of it from the `banned-api` table in
  `pyproject.toml` — including the one trick the script existed for, resolving a dotted
  name through the import that bound it, so `from datetime import datetime as dt`
  followed by `dt.now()` is caught by the entry naming `datetime.datetime.now`. Purity
  now rides `ruff check "src"`, which was always going to run. The filesystem carve-out
  for `cli/io.py` is a line-scoped `# noqa: TID251` rather than a file-scoped allowlist
  entry, which is strictly narrower: a clock call in that same file is still refused.

- **The coverage gate is three `coverage report` calls.** The per-package floor table
  (fifteen rows, thirteen of them 98 or 99) and the tool that read it are replaced by the
  global floor — raised from 80 to **98**, which is what the tree has measured for a long
  time — plus one scoped report each for the two packages that are not at it:
  `guardrails/` at 100 (S-0026/D-9) and `steps/` at 92.

- **`bandit` and `radon` are no longer dev dependencies.** Ruff's `S` rules are
  flake8-bandit, and they find the one thing bandit found here; the thirteen
  `# nosec B701` markers on `jinja2.Template` calls were suppressing nothing (B701 only
  inspects `Environment`), so they are gone and the prose above each template still says
  why autoescaping is wrong for SQL. `radon` was a dependency and a config block that no
  gate had ever read.

- **The M4.5 MetricFlow spike is retired, write-up included.** `spikes/metricflow/*.py`
  was exploratory code no gate ran and nothing imported. Its write-up outlived it by one
  release and is gone too: every finding it recorded is now asserted by something that
  runs — the row-policy audit in `tests/support/planning.py`, the semi-additive cases in
  `tests/execution/test_planner_numbers.py`, the hydration budgets in
  `tests/bench/test_hydration.py`, the import-order gotcha as a comment in
  `bloomery.emit.metricflow`, and the pin itself in `tests/unit/test_metricflow_canary.py`.
  Its dependency tables measured 0.211 and this release ships 0.212. `git log
  --diff-filter=D -- spikes/` finds the commit and `git show` prints it back — the same
  doctrine that retires a landed RFC.

### Fixed

**These change the values your models produce.** Every item in the first group below
altered emitted SQL on at least one engine; rebuild the affected models from bronze rather than incrementally, or
one column carries two meanings with no boundary marked. Nothing announces the need —
these are port-level fixes, so the IR and `project_fingerprint` are byte-identical across
the upgrade and a `plan` reports nothing.

- **`timestamp` is zoneless UTC on every port.** `to_utc` produced a zone-*aware* value, so
  a mart's date role bucketed by the reader's session zone on DuckDB and PostgreSQL, and by
  the mapping's own zone on Trino — two rows at one instant, mapped from two shops in two
  cities, landed in different days. See
  [Dialects](https://morzecrew.github.io/bloomery/reference/dialects/) for how to find and
  restate the affected models.
- **`parse_ts` with an explicit format** stored a different instant depending on who ran
  it, on PostgreSQL: `to_timestamp(text, text)` returns `timestamptz`, attaching the
  session zone to the clock it had just parsed.
- **`regex_extract` ignored its capture group** on DuckDB and Trino, returning the whole
  match for any group index. The canonical-text round trip re-bound the argument and both
  generators then dropped it silently.
- **`divide` emitted a binary float** on PostgreSQL and Trino. It is now exact decimal
  division on both. DuckDB has no exact decimal division and is covered under Limitations.
- **Decimal arithmetic emitted a wider type than it declared** — `multiply`, `round`,
  `abs` and `coalesce` widened past the tracked `(p, s)`, differently on each engine, which
  also made the 38-digit precision cap unenforceable.
- **Transforms that did not run at all on PostgreSQL** now do: `regex_extract`,
  `strip_suffix`, `to_int` over a `bool` field and `to_bool` over an `int` field, each of
  which compiled clean and failed on the first run.
- **`coalesce` and `nullif` did not plan on Trino** over any non-`string` field: Trino does
  not coerce a literal to the column's type the way DuckDB and PostgreSQL do.
- **`json_path` on PostgreSQL** returned `json` where `variant` is `JSONB` for a nested
  path, and did not run at all for a single-key path over a `string` field.

**This one changes no emitted SQL** — it is the planner's cache, not a port.

- **`LruManifestHydrator` is safe to share across threads again.** While this release's
  rewrite of its LRU was in review, the IR reached the rebuild path through an instance
  attribute rather than an argument. Two threads calling `get()` with different specs
  could interleave between that write and its read, and the manifest built from one
  thread's IR was then cached under the other thread's key — where, since nothing evicts
  a poisoned entry, every later hit returned it. The cache is now keyed on the
  `(HydrationKey, ProjectIR)` pair, so a hydration is a function of its arguments and
  holds no state between calls. Shipped versions are unaffected: this never reached a
  release.

- **A node-id collision is no longer reported as a cycle.** Entity-field ids carry no
  kind prefix (`<entity>.<field>`), so they can collide with any other kind's: an entity
  named `metric` with a field `revenue` produces the id `metric.revenue`, and so does a
  metric named `revenue`. `build_graph` already kept both nodes and sorted them by
  `(name, kind)`, but `toposort` keyed them by name alone and collapsed the two into one.
  `len(order)` then disagreed with `len(graph.nodes)` on an acyclic graph, so the cycle
  path ran — where nothing was actually blocked, and `min()` over an empty set raised a
  bare `ValueError` out of a package whose contract is named refusals. `toposort` now
  keys by the same `(name, kind)` pair the graph sorts by, and `CircularDerivation` still
  renders names alone. `bloomery lineage` refuses such an id as ambiguous, naming the
  kinds it collided, rather than silently walking whichever node it found first.

  The same comparison lied a second way, for callers who assemble a `Graph` themselves:
  `Graph.nodes` is a plain tuple, so a node listed twice was indistinguishable from a node
  the walk never reached, and raised the identical `ValueError`. `toposort` now compares
  against the number of distinct nodes, so a repeat collapses to the one node it names.

  No project without a collision is affected: the graph, the topological order, every
  cycle message and the fingerprint are byte-identical.

- **A mapped field that binds no source path exists in the graph.** Both alias-bound
  field shapes can bind zero `from:` paths — a `sql_macro` computing from its
  `parameters` alone, which is what an omitted `from` means, and a recipe with an empty
  `requires` and an `expr`, which compiles to a constant column. The dependency graph
  took its entity-field nodes from its edges alone, so such a field had no node at all:
  it was absent from `Resolution.topo_order`, `bloomery lineage --node <entity>.<field>`
  refused it as a name the project has no node for and suggested a sibling field instead,
  and `SpecEvidence.provenance` did not report it — for a field the entity model declares
  and the emitter writes a column for. Mapped fields are now nodes whether or not
  an edge reaches them. No project in which every mapped field binds at least one path is
  affected, which is every project that does not use those two shapes: the graph, the
  topological order and the fingerprint are byte-identical.

- **An empty L2 payload is a cache miss, not a manifest.**
  `LruManifestHydrator`'s documented contract has always been that it rebuilds from the
  IR "when absent or empty", but the check read `data is None`. An injected `fetch_l2`
  answering `b""` — a cache key created and not yet filled, which is the shape an L2
  produces under a crash — therefore reached `parse_raw` and raised a pydantic
  `ValidationError` out of what the caller had every reason to treat as a cache lookup.
  Callers with no `fetch_l2`, which is the default, were never affected.

## [0.1.0] - 2026-08-15

First release. Everything bloomery does is new here, so this section is one `Added` —
`Changed`, `Deprecated`, `Removed`, `Fixed` and `Security` describe movement away from a
version somebody could have installed, and there is not one yet. They begin at 0.2.0.

From this tag the [stability promises](https://morzecrew.github.io/bloomery/reference/stability/)
bind: SemVer over the Python API, per-kind versioning over spec YAML, and emitted
artifacts explicitly **not** stable across bloomery versions.

### Added

**The compiler**

- `compile_project(project, *, target, dialect, naming=None, catalog=None, steps=EMPTY_REGISTRY)`
  — declarative specs to target artifacts as one pure function. No filesystem, no
  network, no clock, no randomness: the same specs produce byte-identical artifacts
  across machines, processes and `PYTHONHASHSEED` values.
- **Six spec document kinds**, each strict YAML that self-identifies by its version key:
  Catalog (`catalog_version`), EntityModel (`spec_version`), Mapping (`mapping_version`),
  MetricSet (`metrics_version`), MartSet (`marts_version`) and StepSet (`steps_version`).
  Unknown keys, duplicate YAML keys and grammar violations are refused, batched per
  document with a source path each. A version bloomery does not implement is refused
  rather than read as one it does.
- Deterministic intermediate representation with a `blm1:` content fingerprint
  (`build_project_ir`, `project_fingerprint`), stamped into every artifact header.
  `bloomery_ir_version` is **5**; it covers each node's field names and count, so an IR
  shape change moves every fingerprint by construction.
- A closed whitelist of 24 typed mapping transforms with a compile-time typecheck of
  every chain, decimal precision and scale tracked through arithmetic, and
  `register_transform` for vetted extensions.
- Resolution (`resolve`): cross-spec reference validation, recorded-recipe validation,
  cycle detection, and metric reachability naming the specific missing leaf.
  `UnreachableMetric.via` names the chain when a metric is blocked *through* another one.

**Guardrails**

- Fail-closed unit, tax-basis, currency, grain and additivity checks; mart fan-out and
  grain protection; `assert:` clauses lowered to target-native audits. Every violation is
  a typed error with a source path, and stages batch so a spec is fixed in one round trip.
- Two constructs that used to compile clean and could not be right are refused:
  `HistoricalFanout` for a mart flattening an `scd: type2` dimension with no validity
  predicate (each base row multiplied by that key's version count, with every declared
  cardinality still honest), and `UnsupportedByTarget` for the `convert` transform, which
  lowered to a `CONVERT_CURRENCY` call no engine defines. `convert` stays registered and
  typechecked; currency conversion needs a dated rate relation bloomery does not model.

**Data quality**

- Cleansing as spec surface: a closed rule catalogue (`coercible`, `not_null`, `range`,
  `length`, `pattern`, `in_enum`, `in_set`, `unique`, `normalize`, `charset`), entity row
  rules (`expression`, `referential`), `dedupe:`, `quarantine:`, document-level
  `reconcile:`, and cross-entity `coverage:` checks. Every rule carries an explicit
  `on_fail` — `flag`, `quarantine`, `fail` or `repair` — and rules evaluate under a
  strict three-valued discipline, so a NULL-involved comparison never fires.
- `pattern` speaks a portable regex allowlist, refused at parse with the construct named;
  `range` bounds are exact (int, decimal, or a string carrying an exact decimal or ISO
  date/timestamp); `charset` declares admissible characters as `U+` codepoints.
- One replayable `<entity>__reject` table per entity with a `reject_id` recomputable from
  the row, a replay artifact that re-runs the current mapping under the pipeline's own
  dedupe order, `retention:` and `redact:`. bloomery emits the artifact and never runs it.
- `gold.mart_data_quality` — an ordinary mart with one row per rule evaluation plus an
  accounting row per entity, so quarantine rate is a plain `MetricRequest`. Five reserved
  metrics come with it.
- Every silver model projects `_quality_flags` and `_quality_ok`; a mart over a
  rule-carrying base flattens them into a `has_quality_flags` dimension.

**Steps: referenced implementations**

- A project may wire platform-owned steps through a `steps_version: 1` document —
  `use: ref@version`, input/output bindings, parameters within the manifest's declared
  bounds, `expression` quality rules on outputs, and `canonical:` links so metrics and
  `reconcile` can read a step output. Manifests reach the compiler as a frozen
  `StepRegistry` passed to `compile_project(..., steps=…)`: bloomery reads no step files
  and has no dynamic loading path, so a spec can never name code to load.
- Three tiers emit — `sql_macro` splices into the consuming SELECT, `sql_model` emits an
  ordinary model, and `python_model` emits one generated wrapper per declared output,
  each carrying a non-optional `assert_step_contract` call. Step outputs are entities:
  a mart may reference one exactly as it would any silver entity, and `plan()` diffs them.
- `bloomery.steps.assert_step_contract` — the run-time contract, and the only bloomery
  name intended for import outside compilation. It imports nothing but `bloomery.errors`.

**The gold layer and the emitters**

- Wide marts: relationship flattening with mandatory prefixes, role-playing date
  dimensions (`ordered_month`, `shipped_month`, …), a generated `dim_date` owned by the
  catalog, and aggregate `assert:` clauses lowering to target-native audits.
- Emit targets for **SQLMesh** (models, audits, native SCD2, reject/replay, quality
  audits), **dbt** (models through `ref()`/`source()`, sources, snapshots, schema tests,
  a self-contained expression-test macro) and **Cube** (cubes and views with additivity
  metadata, ratios as calculated measures), rendering over **DuckDB**, **Trino** and
  **PostgreSQL**. `register_emitter` adds extension targets. Where a target cannot express
  a declaration it raises `UnsupportedByTarget` rather than dropping it silently.

**Request-time planning**

- `MetricFlowPlanner`: a structured `MetricRequest` becomes SQL over a wide mart plus
  typed columns, warnings, a deterministic explanation and a fingerprint — refusing
  unknown members, cross-grain requests and ambiguous dimensions instead of guessing.
  MetricFlow is embedded and render-only, never connected to a database. Bind result rows
  by `ColumnDescriptor.sql_alias`; display `name`.
- Filters are typed CNF clauses (`Predicate` / `AnyOf` — implicit AND, one level of OR),
  with `RowPolicy` for row-level scoping and `parse_filter_json` / `parse_sort_json` /
  `parse_page_json` as the Mongo-flavoured JSON front door. Unsupported constructs raise
  `UnsupportedFilter` with a stable reason code from the closed, drift-guarded set
  exported as `bloomery.planner.KNOWN_UNSUPPORTED`.
- `LruManifestHydrator` / `HydrationKey`: in-process manifest hydration keyed by spec
  fingerprint and library versions, with an optional caller-owned byte store.

**Assessing and evolving a spec**

- `evaluate(project) -> SpecEvidence` — everything knowable about a spec without touching
  data, as one value: reachable metrics, unreachable ones with the missing leaf, batched
  refusals with source paths, mart shapes, entities, fingerprint. **Refusals are the
  return value**, and analysis that completed before the refusal comes back with them.
  `InvariantViolated` and every programming error still propagate.
- `plan()` — every change between two compiled versions classified as additive, widening,
  rename, restating or breaking, with backfill scope, replay scope for the reject tables a
  change invalidates, downstream metric impact and an enforced expand/contract workflow.
- Structured fix suggestions on five refusals: `UnknownMember.did_you_mean`,
  `UnreachableAtGrain.covering_marts`, `GrainViolation.offending_measures`,
  `UnknownStep.available_versions`, `UnsupportedFilter.nearest_supported`. Always present
  — `()` or `None` when there is nothing to suggest, never absent and never fabricated.

**Surfaces**

- A total error hierarchy rooted at `BloomeryError`: every failure is typed, carries a
  source path into the offending spec node, and is documented in the errors reference.
- **A command line** — `bloomery compile|plan|resolve|explain|schema|fingerprint`, plus
  `bloomery --version`. Each command is a thin argument shell over one public function;
  `--format json` emits the same values the Python API returns. A refusal exits `1` and a
  usage error `2`, so a pipeline can tell "your spec is wrong" from "your command is
  wrong". Nothing is executed: `bloomery run` does not exist.
- **JSON Schema per spec kind** — `spec_json_schema(kind)`, `all_spec_schemas()`, and
  `bloomery schema --out DIR`. Generated from the Pydantic models so they cannot drift
  from the parser, with every closed set enumerated. Also published at
  `https://morzecrew.github.io/bloomery/schemas/v1/<kind>.json`.
- `bloomery.__all__` is **closed over its own signatures**: every type named in a public
  signature is importable from the root, enforced by a test that walks the whole surface.
  `bloomery.__version__` reports the installed release.
- Documentation: get-started, concepts, how-to guides for every target and the planner,
  full spec/transform/error/API/stability references, and a runnable `examples/quickstart/`.

[Unreleased]: https://github.com/morzecrew/bloomery/compare/v0.14.0...HEAD
[0.14.0]: https://github.com/morzecrew/bloomery/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/morzecrew/bloomery/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/morzecrew/bloomery/compare/v0.11.2...v0.12.0
[0.11.2]: https://github.com/morzecrew/bloomery/compare/v0.11.1...v0.11.2
[0.11.1]: https://github.com/morzecrew/bloomery/compare/v0.11.0...v0.11.1
[0.11.0]: https://github.com/morzecrew/bloomery/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/morzecrew/bloomery/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/morzecrew/bloomery/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/morzecrew/bloomery/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/morzecrew/bloomery/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/morzecrew/bloomery/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/morzecrew/bloomery/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/morzecrew/bloomery/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/morzecrew/bloomery/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/morzecrew/bloomery/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/morzecrew/bloomery/releases/tag/v0.1.0
