"""Shared spec-layer plumbing (S-0019/module-layout–S-0019/source-paths, S-0019/yaml-parsing).

Hosts the strict :class:`SpecModel` base, the source-path conversion from
Pydantic ``loc`` tuples to dotted/bracketed authored-document addresses, the
shared grammars (type strings, partition specs, JSONPath-lite, SQL expressions)
and shared sub-models (:class:`RatioSpec`, :class:`SemiAdditivePolicy`), and the strict
YAML loader that rejects duplicate keys (S-0019/D-5).

Only :mod:`bloomery.errors` may be imported from here — the spec layer knows
nothing internal but errors (import-linter contract).
"""

from __future__ import annotations

from collections.abc import Hashable
from collections.abc import Mapping as AbcMapping
from decimal import Decimal
from typing import Annotated, Any, Literal, cast

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints
from pydantic import ValidationError as PydanticValidationError
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from bloomery.errors import BloomeryError, SpecParseError

# ----------------------- #

__all__ = [
    "JSONPATH_PATTERN",
    "MAX_SQL_DEPTH",
    "DepthCappedSql",
    "PARTITION_SPEC_PATTERN",
    "RESERVED_MEMBER_NAMES",
    "RESERVED_MEMBER_REASONS",
    "TYPE_STRING_PATTERN",
    "AdditivityName",
    "BetterName",
    "Annotation",
    "CardinalityName",
    "ClassificationName",
    "CurrencyCode",
    "DimensionName",
    "Grants",
    "JsonPath",
    "Label",
    "MaterializationName",
    "MemberName",
    "IDENTIFIER_PATTERN",
    "RELATION_NAME_PATTERN",
    "RelationName",
    "ParameterValue",
    "PartitionSpecString",
    "RatioSpec",
    "SQLGLOT_PARSE_FAILURES",
    "SQLGLOT_REJECTIONS",
    "SeedsRefusal",
    "SemiAdditivePolicy",
    "SpecModel",
    "SqlText",
    "StepUse",
    "Synonyms",
    "TypeString",
    "USE_PATTERN",
    "UTC_ZONES",
    "ZONE_NAME_PATTERN",
    "ZoneName",
    "flatten_collected",
    "load_yaml_mapping",
    "reads_back",
    "source_path_from_loc",
    "sql_depth",
    "validate_document",
]

# ....................... #
# Grammars (S-0019/spec-model-surface) — shape-only; semantics live downstream.

#: The closed logical-type grammar (S-0021/logical-types-bloomery-typing-types-py). The spec layer validates the
#: grammar only; ``bloomery.typing.parse_type`` consumes the same pattern.
TYPE_STRING_PATTERN = (
    r"^(?:string|int|bool|date|timestamp|variant|decimal\((\d{1,3}), ?(\d{1,3})\)"
    r"|vector\((float32|float16), ?(\d{1,5})\))$"
)

#: Iceberg-style partition entries: a bare column or ``fn(column)`` with
#: ``fn ∈ {days, months, years, hours}`` (S-0019/spec-model-surface).
PARTITION_SPEC_PATTERN = (
    r"^(?:(days|months|years|hours)\(([A-Za-z_][A-Za-z0-9_]*)\)|[A-Za-z_][A-Za-z0-9_]*)$"
)

#: JSONPath-lite: ``$.a.b`` dotted paths only (S-0019/spec-model-surface).
JSONPATH_PATTERN = r"^\$(?:\.[A-Za-z_][A-Za-z0-9_]*)+$"

#: Names the compiler generates, so neither an authored member (a field, a
#: metric, a date role) nor an authored relation (an entity, a mart) may claim
#: one — the generated column would collide silently. ``metric_time`` is
#: MetricFlow's canonical query-time dimension (S-0019/D-10, S-0030 R4); the
#: rest are the data-quality columns and the bronze ingestion-metadata contract
#: (S-0033/schema-additions-and-the-array-capability, S-0033/quarantine-one-reject-table-per-entity, S-0033/D-9, S-0033/D-21, S-0033/D-23). Each carries the reason its message
#: quotes: a bare "reserved" tells an author nothing about which layer owns it.
#:
#: **Adding to this dict is the one change that can stop a document loading
#: without minting a new spec version** — the exception the stability reference
#: states and bounds. It is admissible because the outcome is binary: the
#: document loads unchanged, or it is refused with a message naming the name,
#: the owning layer and the fix. A reserved name can never reinterpret a
#: document, which is what a version bump exists to prevent. Two obligations
#: come with that: the reason string below is part of the contract rather than
#: a comment, and every addition is a ``CHANGELOG.md`` entry under *Changed*.
RESERVED_MEMBER_REASONS: dict[str, str] = {
    "metric_time": "S-0030 R4: the canonical query-time dimension",
    "_quality_flags": "S-0033/D-9: the generated silver quality-flag column",
    "_quality_ok": "S-0033/D-9: generated from _quality_flags",
    "_quality_repairs": "S-0033/D-87: the generated repair marker",
    "_load_id": "S-0033/D-21: bronze ingestion metadata",
    "_ingested_at": "S-0033/D-21: bronze ingestion metadata",
    "_source_row_id": "S-0033/D-21: the stable source-row identity",
    # Reserved unconditionally, not only on merged entities (S-0041/D-18): a
    # name that is legal until a second mapping arrives is a trap laid for the
    # change that adds one.
    "_source": "S-0041/D-7: the generated union-merge provenance column",
    "has_quality_flags": "S-0033/D-9: the generated mart dimension",
}

#: The reserved names, sorted — the message vocabulary lives in
#: :data:`RESERVED_MEMBER_REASONS`, which is public for the same reason the
#: reason strings are contract: a second surface refusing these names has to
#: give the *same* account of why, and the only way to guarantee that is to
#: read this one.
RESERVED_MEMBER_NAMES = tuple(sorted(RESERVED_MEMBER_REASONS))


def _reject_reserved(name: str, *, rename: str) -> str:
    """Refuse a reserved name, telling the author what to rename.

    ``rename`` is not decoration. The stability reference makes a newly
    reserved name the one change that may refuse a ``spec_version: 1``
    document without minting a version, and it is admissible *because* the
    refusal is actionable — so a message naming a surface the author is not
    using undoes the argument. One validator served both annotations and said
    "field/dimension/role" to everyone, so an **entity** called
    ``metric_time`` was told to rename a field it does not have. Only
    ``metric_time`` and ``has_quality_flags`` reach that path: the other seven
    reserved names begin with ``_`` and :data:`RELATION_NAME_PATTERN` refuses
    them before this runs.
    """
    reason = RESERVED_MEMBER_REASONS.get(name)

    if reason is not None:
        msg = f"{name!r} is a reserved name ({reason}); pick a different {rename} name"
        raise ValueError(msg)

    return name


# ....................... #


def _reject_reserved_member(name: str) -> str:
    #: Every surface :data:`MemberName` guards: entity and mapping fields,
    #: metrics, and a mart's role-playing date dimension.
    return _reject_reserved(name, rename="field/metric/dimension-role")


# ....................... #


def _reject_reserved_relation(name: str) -> str:
    #: :data:`RelationName`'s two surfaces (S-0019/D-14).
    return _reject_reserved(name, rename="entity/mart")


# ....................... #


#: How deep authored SQL may nest, in edges from the root of its parsed tree
#: (S-0088/D-3). SQLGlot spends roughly 20 frames per level at every site that
#: parses the text again, so a text that only just parses here can overflow a
#: site a few frames deeper. A cap well under that window means no admitted
#: text can, and a new re-parse site needs no guard of its own.
MAX_SQL_DEPTH = 32


def sql_depth(tree: exp.Expr) -> int:
    """The deepest node of ``tree``, in edges from its root.

    Iterative, because the trees this measures are the ones a recursive walk
    exists to refuse.
    """
    deepest = 0
    stack = [(tree, 0)]
    while stack:
        node, depth = stack.pop()
        deepest = max(deepest, depth)
        stack.extend((child, depth + 1) for child in node.iter_expressions())
    return deepest


def _refuse_too_deep(parsed: exp.Expr) -> None:
    """Refuse a parsed tree deeper than :data:`MAX_SQL_DEPTH` (S-0088/D-3)."""
    depth = sql_depth(parsed)
    if depth > MAX_SQL_DEPTH:
        msg = (
            f"nests {depth} levels deep, past the {MAX_SQL_DEPTH} authored SQL may nest. "
            "Every later stage parses it again, deeper in the stack. Fix: flatten the "
            "expression"
        )
        raise ValueError(msg)


def reads_back(tree: exp.Expr) -> bool:
    """Whether SQLGlot parses the text it writes for ``tree`` (S-0102/D-1).

    Parsing is not a fixed point. ``SUM(a) OVER (w) OVER (PARTITION BY b)``
    parses, and is written back as ``... OVER w OVER (...)``, which does not
    (#438). The IR holds every expression as that written text and parses it
    again at emit, so a door that checks only the first parse admits text the
    compile then crashes on. Call it after the depth cap, so the text it parses
    is never deep enough to recurse.
    """
    try:
        parse_one(tree.sql())
    except SQLGLOT_PARSE_FAILURES:
        return False
    return True


def _refuse_unreadable(parsed: exp.Expr) -> None:
    """Refuse a tree whose written text SQLGlot cannot parse (S-0102/D-1)."""
    if not reads_back(parsed):
        msg = (
            f"SQLGlot parses it but writes it back as {parsed.sql()!s:.120}, which it "
            "cannot parse, and every later stage parses that text again. Fix: write the "
            "expression another way; a window over a named window, OVER (w) OVER (...), "
            "is one shape that does this"
        )
        raise ValueError(msg)


def _within_sql_depth(expr: str) -> str:
    """The depth half of :func:`_parses_as_sql`, and the read-back check, for
    authored SQL whose other refusals belong to a later stage with its own
    message, a quality rule's expression among them (S-0088/D-3, S-0102/D-1).

    A text the parser rejects is passed on for that stage to refuse; one it
    cannot parse for recursion is too deep by definition, so it is refused here
    rather than left to overflow a later re-parse. One that parses but cannot
    be read back once written is refused too: no later stage parses the
    author's text, only the written one.
    """
    try:
        parsed = parse_one(expr)
    except RecursionError:
        msg = (
            f"nests past the {MAX_SQL_DEPTH} levels authored SQL may nest. Every later "
            "stage parses it again, deeper in the stack. Fix: flatten the expression"
        )
        raise ValueError(msg) from None
    except SQLGLOT_REJECTIONS:
        return expr

    _refuse_too_deep(parsed)
    _refuse_unreadable(parsed)
    return expr


def _parses_as_sql(expr: str) -> str:
    """Refuse authored text that is not one SQL expression.

    Shape, like every other grammar here: whether the text *is* a single
    expression, never what it means. What it references, whether the operands
    share a unit and whether the result is boolean-shaped are all decided
    downstream, by stages that can see the entity.

    Here rather than at the dozen ``parse_one`` calls that consume these
    strings, because one authored field feeds several of them — a recipe's
    ``expr`` is parsed by the IR builder, the grain guardrail and the
    arithmetic guardrail — and a guard per call site refuses one mistake in
    three different voices, none of them naming the document it was written
    in. Refused at the parse stage, an unparseable expression is one batched
    :class:`~bloomery.errors.SpecParseError` at the authored address.

    :class:`~sqlglot.errors.SqlglotError`, not ``ParseError``: ``TokenError``
    is its *sibling*, so an unterminated string literal (``SELECT 'abc``)
    walks straight through a ``ParseError``-only handler — which is exactly
    how these expressions reached the compile boundary as raw SQLGlot
    exceptions before this existed (`bloomery.resolve.steps` documents the
    same trap at its own door).

    ``RecursionError`` beside it, because SQLGlot's parser recurses on nesting
    depth: several hundred nested parentheses exhaust the stack instead of
    raising. It predates this validator — the same expression crashed the IR
    builder — but this is now the first and only place these four fields are
    parsed, so catching it here is what makes "an authored expression cannot
    crash the compile boundary" true rather than nearly true. Safe to catch:
    the frames have unwound by the time the handler runs, and the only call
    inside the ``try`` is the parse itself.

    Parsing is necessary and not sufficient: ``a; b`` *parses*, as a
    :class:`~sqlglot.expressions.Block`, and every field here is spliced into
    a larger expression rather than executed. The trailing statement therefore
    lands **inside** the cast the column is wrapped in — ``CAST(total / qty;
    DROP TABLE x AS DECIMAL(12, 4))`` — which is not merely wrong output but
    text SQLGlot itself will not re-parse, so it crashed the emitter with the
    same raw ``ParseError`` this validator exists to prevent (PR #111 review).
    The quality guardrail reached the same refusal from the same reasoning for
    an expression rule (S-0033/D-95); this is that rule at the door the other
    four fields come through.

    A ``Block`` is the special case of that; a **statement** is the general
    one. ``SELECT 1`` parses to a perfectly good ``Select`` and splices to
    ``CAST(SELECT 1 AS DECIMAL(12, 4))``, which fails identically, so the
    scalar check is :func:`~sqlglot.parse_one` into a
    :class:`~sqlglot.expressions.Condition` — SQLGlot's own name for the
    expression grammar. Measured against every authored expression the fixture
    corpus owns: 0 of 39 refused, and every shape a macro body takes — casts,
    ``CASE``, window functions, a scalar subquery — parses to the identical
    node and the identical SQL (PR #111 review).

    Both checks, not one. ``into=exp.Condition`` returns a ``Block`` for
    ``a; b`` rather than refusing it, so dropping the ``Block`` check on the
    strength of the scalar one reintroduces exactly the case above.

    Bare first and the scalar check second, rather than the other way round,
    because ``into=`` replaces SQLGlot's syntax errors with its own: ``((a)``
    reports ``Expecting ). Line 1, Col: 4`` bare and ``Failed to parse '((a)'
    into <class 'sqlglot.expressions.core.Condition'>`` under ``into=``. The
    first tells an author where the mistake is; the second leaks a Python
    class path into a spec refusal. So the second parse's message is never
    shown — only the fact that it failed is used.
    """

    try:
        parsed = parse_one(expr)
    except SQLGLOT_PARSE_FAILURES as exc:
        msg = (
            f"not parseable SQL: {exc!s:.120}. Bloomery parses authored expressions at "
            "load, so this is refused here rather than by an engine reading the artifact"
        )
        raise ValueError(msg) from None

    if isinstance(parsed, exp.Block):
        msg = (
            "more than one statement, and an expression is spliced into a larger one "
            "rather than executed — the trailing statement lands inside the cast the "
            "column is wrapped in, which does not parse at all. Fix: write a single "
            "expression"
        )
        raise ValueError(msg)

    _refuse_too_deep(parsed)

    try:
        scalar = parse_one(expr, into=exp.Condition)
    except SQLGLOT_PARSE_FAILURES:
        scalar = None

    if scalar is None or scalar != parsed or isinstance(parsed, exp.Command):
        msg = (
            f"a {parsed.key.upper()} statement, not an expression. These are spliced into "
            "a larger expression rather than executed, so a statement lands inside the "
            "cast the column is wrapped in and the artifact does not parse at all. Fix: "
            "write the expression itself, without the surrounding statement"
        )
        raise ValueError(msg)

    # Last, so a statement is named as one: `WHILE*2` is written back as
    # nothing, which no parse reads, but the message above says why.
    _refuse_unreadable(parsed)

    return expr


# ....................... #


TypeString = Annotated[str, StringConstraints(pattern=TYPE_STRING_PATTERN)]
PartitionSpecString = Annotated[str, StringConstraints(pattern=PARTITION_SPEC_PATTERN)]
JsonPath = Annotated[str, StringConstraints(pattern=JSONPATH_PATTERN)]
CurrencyCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]

#: An IANA zone name — ``UTC``, ``America/New_York``,
#: ``America/Argentina/Buenos_Aires`` (S-0076/zonein-is-how-a-utc-source-says-so).
#:
#: **Shape, not membership.** Validating against the shipped zone database
#: would read the filesystem, which compilation does not do (S-0020), and
#: would make acceptance a fact about the machine: ``zoneinfo.TZPATH`` names
#: four directories and what they hold differs between them. The zone that is
#: *used* — ``to_utc``'s argument — already reaches SQL unchecked and is the
#: engine's to refuse; checking the one that is merely *declared* against a
#: database would put the stricter gate on the weaker claim
#: (logs/T-0062.md, the unlisted row).
ZONE_NAME_PATTERN = r"^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}$"
ZoneName = Annotated[str, StringConstraints(pattern=ZONE_NAME_PATTERN)]

#: The spellings that mean "this wall clock is already UTC" — the claim
#: ``zone_in:`` exists to carry, which no ``to_utc`` step can express because
#: ``to_utc: UTC`` converts nothing and nobody writes it (S-0076/zonein-is-how-a-utc-source-says-so).
#: Two rather than one because ``Etc/UTC`` is the same zone under the name the
#: database files it as, and refusing it would teach the author that the key
#: wants a spelling rather than a fact.
UTC_ZONES = frozenset({"UTC", "Etc/UTC"})
MemberName = Annotated[str, AfterValidator(_reject_reserved_member)]


def _not_empty(value: str) -> str:
    if not value:
        msg = "an annotation may not be empty once stripped (S-0094/D-2)"
        raise ValueError(msg)
    return value


def _one_line(value: str) -> str:
    if "\n" in value or "\r" in value:
        msg = "a label is one line: it names a column or a metric, and a description holds the sentence (S-0094/D-2)"
        raise ValueError(msg)
    return value


def _distinct(values: tuple[str, ...]) -> tuple[str, ...]:
    if (twice := next((value for value in values if values.count(value) > 1), None)) is not None:
        msg = f"synonym {twice!r} appears twice (S-0094/D-3)"
        raise ValueError(msg)
    return values


#: A description: free text, refused empty once stripped (S-0094/D-2).
Annotation = Annotated[str, AfterValidator(_not_empty)]
#: A label: a short display name on one line (S-0094/D-2).
Label = Annotated[str, AfterValidator(_not_empty), AfterValidator(_one_line)]
#: Synonyms: distinct non-empty strings, for a front end matching a question to
#: a member; they never reach a label or a description (S-0094/D-3, D-5).
Synonyms = Annotated[tuple[Annotation, ...], AfterValidator(_distinct)]
#: Which direction of change in a metric is good news (S-0094/D-11). A consumer
#: colouring a delta or reading a target as a floor or a ceiling needs it, and
#: no SELECT does.
BetterName = Literal["higher", "lower", "neither"]

#: What a SQLGlot parse raises when it rejects its input: its own error class,
#: and the bare ``ValueError`` its JSON-arrow path parser raises on a number
#: token it cannot turn into an integer (``x->1e5``, ``x->>8e``; #281). Named
#: once here so every door that turns a parse into a refusal or a pass-on
#: agrees on which exceptions mean "the parser said no" — the same reasoning
#: S-0008/D-7 gave for widening a narrow catch, held to the class a
#: reproduction showed rather than to ``Exception``.
SQLGLOT_REJECTIONS: tuple[type[Exception], ...] = (SqlglotError, ValueError)

#: What every handler around a parse catches: the parser's rejections above,
#: and the ``RecursionError`` its recursive descent raises on a deeply nested
#: text instead of a SQLGlot class (S-0008/D-7). The union is computed here
#: because a starred tuple in an ``except`` is the one spelling mypy will not
#: read, and every site can then name it once.
SQLGLOT_PARSE_FAILURES: tuple[type[Exception], ...] = (
    *SQLGLOT_REJECTIONS,
    RecursionError,
)

#: An authored SQL expression — a recipe body, a metric expression, a
#: derived metric's formula. Proved parseable at load; everything about what
#: it *means* is decided downstream.
SqlText = Annotated[str, AfterValidator(_parses_as_sql)]

#: Authored SQL whose only refusals at load are its depth (S-0088/D-3) and
#: whether its written text parses (S-0102/D-1); every other judgement is a
#: later stage's, with its own message.
DepthCappedSql = Annotated[str, AfterValidator(_within_sql_depth)]

#: A bare lower-snake identifier — the shape a name must have to be safe in a
#: context that does not quote it. Two such contexts exist, and they are
#: deliberately the *only* two: the SQLMesh ``MODEL (...)`` envelope, which is
#: Jinja over pre-rendered strings (:data:`RelationName`, S-0019/D-14), and a
#: metric filter's dimension reference, which is Jinja on MetricFlow and
#: ``{member}`` templating on Cube (:data:`DimensionName`, S-0050/D-8).
#:
#: One constant because it is one rule. Both names below travel outside
#: SQLGlot's quoting, so both need it; a second spelling of the same pattern is
#: how the two would come to differ about what an identifier is.
IDENTIFIER_PATTERN = r"^[a-z][a-z0-9_]*$"

#: A name that becomes a **relation** — an entity or a mart (S-0019/D-14).
#:
#: Stricter than :data:`MemberName` because it travels further. A field name
#: reaches SQL through SQLGlot, which quotes and escapes it; a relation name
#: also reaches the SQLMesh ``MODEL (...)`` envelope, which is Jinja over
#: pre-rendered strings and quotes nothing — so an entity named
#: ``t"; DROP TABLE x --`` put those characters into the model definition
#: verbatim. The pattern is the fix rather than escaping at the envelope: a
#: relation name has no business carrying anything but identifier characters,
#: and ``StepRef`` is pinned the same way for the same reason.
RELATION_NAME_PATTERN = IDENTIFIER_PATTERN
RelationName = Annotated[
    str, StringConstraints(pattern=RELATION_NAME_PATTERN), AfterValidator(_reject_reserved_relation)
]

#: A member name *referenced from a place that does not quote it* — today, the
#: dimension of a metric filter (S-0050/D-8).
#:
#: :data:`MemberName` is deliberately unpatterned, on the reasoning quoted
#: above: a field name reaches SQL through SQLGlot, which quotes it. A metric
#: filter breaks that premise — the name is interpolated into
#: ``{{ Dimension('<entity>__<name>') }}`` on MetricFlow and ``{CUBE}.<name>``
#: on Cube, and neither is SQLGlot. A field named ``evil') }} = 1 OR 1=1 --``
#: therefore closed the template and made the filter match every row: a metric
#: declared as a restricted subset silently returning the whole population.
#:
#: The pattern rather than per-target escaping, for the same reason D13 refuses
#: template braces in a *value*: two escaping rules that can disagree is worse
#: than one refusal both targets inherit. Filtering on a column whose name is
#: not a bare identifier is the narrow thing this gives up.
DimensionName = Annotated[
    str, StringConstraints(pattern=IDENTIFIER_PATTERN), AfterValidator(_reject_reserved_member)
]

#: What class of data a column holds (S-0062/classification), and **closed** (D3).
#:
#: An open string would be a tag that means whatever its writer meant, and the
#: routing is the whole reason this is not a `meta:` passthrough: `pii` and
#: `secret` set `public: false` on a Cube member, which is a visibility hint
#: rather than an access control. Four values, because
#: four is enough to route and the vocabulary is easier to widen later than to
#: narrow — a value nobody uses costs nothing, a value someone relies on cannot
#: be taken back.
#:
#: A declaration bloomery does not verify: a column marked `public` that is not
#: reads exactly like one that is.
ClassificationName = Literal["public", "internal", "pii", "secret"]

#: The authored aggregation classes — the members of :class:`~bloomery.ir.Additivity`
#: a project can write (S-0053/D-1). ``snapshot`` is deliberately absent: its
#: declaration is ``semi_additive`` with a ``rule`` (logs/T-0028.md).
AdditivityName = Literal["additive", "semi_additive", "non_additive", "ratio", "distinct_count"]
CardinalityName = Literal["many_to_one", "one_to_one", "one_to_many"]
MaterializationName = Literal["full", "incremental_by_key", "incremental_by_partition"]

# ....................... #
# Base model (S-0019/the-base-model)


class SpecModel(BaseModel):
    """Base of every spec model: strict (unknown keys are hard errors), frozen
    (a parsed spec is immutable), whitespace-stripped strings."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


# ....................... #


def _refuse_seeds(value: object) -> object:
    """Refuse a ``seeds:`` key, by name (S-0062/D-7).

    A permanent refusal rather than a gap. A seed is a table of *data* in the
    repository, and bloomery reads no files while compiling (S-0020) — so
    the only way it could emit one is for the rows to be in a spec, which
    would make the spec a data file and undo the split the entity/mapping/
    metric documents exist to draw.

    The key is declared here **in order to be refused**: without it, writing
    ``seeds:`` gets pydantic's "Extra inputs are not permitted", which tells an
    author that the key is unknown and leaves them expecting it in a later
    release. It is not unknown; it is refused, and the difference is the whole
    content of the answer.
    """

    msg = (
        "'seeds:' is refused, permanently, and not missing (S-0062/D-7). A seed is a "
        "table of data in your repository, and bloomery reads no files while compiling "
        "(S-0020) — so the rows would have to live in a spec, which would make the spec "
        "a data file. Fix: land the CSV with your loader, declare the relation it writes "
        "as a bronze source, and map an entity onto it like any other"
    )
    raise ValueError(msg)


#: A key that exists so that writing it gets an answer.
#:
#: ``Any`` and **not** ``... | None``, which is the difference between refusing
#: every value and refusing every value but one: a union sends ``None`` down
#: the ``None`` branch without running the validator, so ``seeds:`` with
#: nothing after it — still someone asking for seeds — parsed clean. Pydantic
#: does not validate defaults, so an absent key costs nothing either way.
SeedsRefusal = Annotated[Any, AfterValidator(_refuse_seeds)]


# ....................... #


class Grants(SpecModel):
    """Who may read the relation a node becomes (S-0062/grants).

    The one annotation of this RFC with a *consequence*: an emitted grant is
    applied by the framework, on the engine, so being wrong here changes who
    can read data rather than only what a catalogue says.

    ``select`` alone, and required. More permissions are additive later; a
    second key today would buy nothing and cost D6 its clarity, because
    ``grants: {}`` would then be a third state meaning neither "no opinion" nor
    "no role may select".

    **An empty list is not an absent block** (D6). ``grants: {select: []}``
    says no role may select; no ``grants:`` at all says bloomery has no opinion
    and the warehouse's existing grants stand. What the empty list can promise
    is bounded by the adapter: dbt reconciles its grants on every run, SQLMesh
    applies them at creation, and a warehouse may carry privileges across a
    replace regardless of either — so it is a statement about the
    framework-managed grant set, never about every privilege the object holds.
    """

    select: tuple[str, ...]


# ....................... #


class RatioSpec(SpecModel):
    """Additive decomposition of a ratio metric (S-0019/D-9, S-0028/D-5, S-0053/D-2)."""

    numerator: str
    denominator: str
    #: Which rows this ratio is about, where a row can contribute to the
    #: numerator and nothing to the denominator (S-0077/D-2).
    #:
    #: ``true`` is the *inclusive* reading — "total over units, overheads
    #: included" — and it is a declaration rather than a switch: a shipment
    #: that moved no parcels still cost money, and an author who means that
    #: number says so. The default is not the other reading; it is **no
    #: reading**, which R019 refuses until one is stated, because the two
    #: answers are spelled identically today and picking one is a decision
    #: about somebody's business that a compiler has no standing to make (D1).
    includes_zero_denominator: bool = False


# ....................... #


class SemiAdditivePolicy(SpecModel):
    """Typed semi-additive policy (S-0019/spec-model-surface): the dimension the metric is
    not additive over, and the rule applied along it."""

    over: str
    rule: Literal["last", "first", "avg", "min", "max"]


# ....................... #
# Source paths (S-0019/source-paths)


# ....................... #


def source_path_from_loc(document: str, loc: tuple[int | str, ...]) -> str:
    """Convert a Pydantic ``loc`` tuple into a document-prefixed source path.

    Dict keys join with ``.``, list indices render as ``[n]``, and the document
    name prefixes the path: ``mappings/shopify: fields.unit_price.from``.
    Pydantic's ``[key]`` marker (a failing dict *key*) is dropped — the path
    already ends at the key itself.
    """
    parts: list[str] = []

    for item in loc:
        if isinstance(item, int):
            parts.append(f"[{item}]")
        elif item == "[key]":
            continue
        else:
            parts.append(f".{item}" if parts else str(item))

    if not parts:
        return document

    return f"{document}: {''.join(parts)}"


# ....................... #


def _with_document_identity(
    model_cls: type[SpecModel],
    data: object,
    *,
    document: str,
) -> tuple[object, SpecParseError | None]:
    """Bind ``document`` on a mapping's data; leave every other kind alone.

    An authored ``document:`` is **refused rather than overwritten**
    (S-0049/D-3): the field is a fact about where the document was read from,
    and a document asserting its own filename is a second source of truth that
    can disagree with the first. Silently discarding the author's value would
    make that disagreement invisible, which is the failure the refusal exists
    to prevent.

    Refused here rather than by ``extra="forbid"``, which cannot see it: once
    ``document`` is a declared field of :class:`~bloomery.spec.mapping.Mapping`
    it is a *known* key, so the shape check that refuses every other unknown
    key would accept this one.

    **The refusal is returned, not raised**, so that it joins the document's
    other shape failures instead of pre-empting them (S-0019/D-6). Raising
    here would report the authored key and hide every other error in the same
    document, which is the one-at-a-time fixing that batching exists to
    prevent — and the caller has the author's value bound to a real field by
    then, so it must be a refusal rather than a value either way.
    """
    from bloomery.spec.mapping import Mapping

    if model_cls is not Mapping or not isinstance(data, AbcMapping):
        return data, None

    if "document" in data:
        msg = (
            "'document' is not part of the mapping vocabulary — it is the name this "
            "document was loaded under, which bloomery supplies (S-0049/D-3)"
        )
        # The authored value is dropped and the loader's bound in its place, so
        # the rest of the document still validates and reports its own errors.
        refusal = SpecParseError(msg, source_path=source_path_from_loc(document, ("document",)))

        return {**data, "document": document}, refusal  # pyright: ignore[reportUnknownVariableType]

    return {**data, "document": document}, None  # pyright: ignore[reportUnknownVariableType]


# ....................... #


def validate_document[ModelT: SpecModel](
    model_cls: type[ModelT], data: object, *, document: str
) -> ModelT:
    """Validate one parsed YAML document against a spec model.

    Pydantic's ``ValidationError`` never escapes (S-0019/D-3): every failure
    is converted to a :class:`SpecParseError` with a document-prefixed source
    path, and multiple failures in one document are batched into a single
    aggregate error listing every path (S-0019/D-6).

    ``document`` also **binds a mapping's identity** (S-0049/D-1, S-0049/D-3). It is
    already the name this document is known by — it prefixes every refusal
    raised here — so a :class:`~bloomery.spec.mapping.Mapping` takes its
    ``document`` field from the same argument rather than from a second one
    that could disagree. Bound here rather than in ``load_project`` because
    this is the one gate every parsed document passes: a caller validating a
    mapping directly gets an identity too, instead of a
    ``document: Field required`` from a model it has no way to complete.
    """

    data, identity_refusal = _with_document_identity(model_cls, data, document=document)

    # Raised after the `except`, never inside it (S-0088/D-1): an exception
    # raised in a handler keeps the `ValidationError` alive as its context, so
    # a caller refusing documents by the thousand would hold every one.
    collected: tuple[SpecParseError, ...] = ()
    try:
        validated = model_cls.model_validate(data)
    except PydanticValidationError as exc:
        collected = (
            *((identity_refusal,) if identity_refusal is not None else ()),
            *(
                SpecParseError(
                    str(err["msg"]),
                    source_path=source_path_from_loc(document, tuple(err["loc"])),
                )
                for err in exc.errors()
            ),
        )

    if len(collected) == 1:
        raise collected[0]
    if collected:
        raise SpecParseError.from_collected(collected)

    if identity_refusal is not None:
        raise identity_refusal

    return validated


# ....................... #
# YAML parsing (S-0019/yaml-parsing)


# ....................... #


#: The caps below exist because the spec path is the one that takes files from
#: other teams, and the filter parser already promises its half ("adversarial
#: nesting yields FilterTooComplex, never a RecursionError"). Each was sized
#: from the failure it prevents, not from what a spec needs — real documents
#: sit orders of magnitude below all three.
#:
#: Depth: PyYAML's composer recurses per nesting level, so ~1000 levels is a
#: raw ``RecursionError`` out of ``yaml.load`` (measured). 120 stays far under
#: the interpreter limit while no hand-written spec nests a tenth of it.
_MAX_DEPTH = 120

#: Aliases: PyYAML composes an alias as a *shared* node, so a billion-laughs
#: document loads cheaply here — and then costs whoever walks the result. A
#: 399-byte document was measured expanding to 10^8 leaves for its first
#: consumer (validation, in this package). The budget bounds the document's
#: *expanded* node count — every node counted once per path from the root —
#: relative to its distinct nodes, so a dense but alias-free document is
#: never refused for its honest size while a bomb's ratio is astronomical:
#: legitimate anchor reuse measures well under 2×.
_ALIAS_EXPANSION_FACTOR = 10
_ALIAS_EXPANSION_FLOOR = 10_000

#: Size: parse cost and every later cost scale with the document, so refuse
#: the pathological ones with a reason instead of an OOM kill. Five million
#: characters is ~three orders of magnitude above the largest fixture.
_MAX_SPEC_CHARS = 5_000_000


class _RecursiveAlias(Exception):
    """A node reachable from itself — an alias inside its own anchor."""

    def __init__(self, node: yaml.Node) -> None:
        super().__init__()
        self.node = node


def _children(node: yaml.Node) -> list[yaml.Node] | None:
    """A collection node's children, or ``None`` for a scalar."""
    if isinstance(node, yaml.SequenceNode):
        return list(cast("list[yaml.Node]", node.value))
    if isinstance(node, yaml.MappingNode):
        pairs = cast("list[tuple[yaml.Node, yaml.Node]]", node.value)
        return [child for pair in pairs for child in pair]
    return None


def _expanded_size(root: yaml.Node, memo: dict[int, int]) -> int:
    """The document's expanded node count — every node counted once per path
    from the root, which is exactly the cost a consumer walking the
    constructed value pays.

    Iterative post-order with a proper subtree memo, so an aliased subtree is
    measured once however many times it is named, and the whole computation
    costs the *distinct* nodes — never the expansion it bounds. A node found
    on its own path (an alias inside its own anchor) raises
    :class:`_RecursiveAlias`: the constructed value would be a cyclic
    structure no consumer can walk at all. Iterative for the same reason the
    depth cap exists: a walker that recursed would fall to the nesting it is
    part of bounding.
    """
    in_progress: set[int] = set()
    stack: list[tuple[yaml.Node, bool]] = [(root, False)]
    while stack:
        current, children_done = stack.pop()
        if children_done:
            in_progress.discard(id(current))
            done_children = _children(current) or []
            memo[id(current)] = 1 + sum(memo[id(child)] for child in done_children)
            continue
        if id(current) in memo:
            continue
        if id(current) in in_progress:
            raise _RecursiveAlias(current)
        children = _children(current)
        if children is None:
            memo[id(current)] = 1
            continue
        in_progress.add(id(current))
        stack.append((current, True))
        stack.extend((child, False) for child in children)
    return memo[id(root)]


class _StrictSafeLoader(yaml.SafeLoader):
    """``yaml.SafeLoader`` that rejects duplicate mapping keys and caps
    adversarial shape.

    PyYAML's default silently keeps the last value — exactly the silent
    failure the spec layer exists to prevent (S-0019/D-5). The two structural
    caps (nesting depth, alias expansion) turn the two quiet
    resource-exhaustion shapes into refusals with the limit named; the module
    constants above record the measurements behind them.
    """

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._depth = 0

    # ....................... #

    def compose_node(self, parent: yaml.Node | None, index: int | None) -> yaml.Node | None:
        self._depth += 1
        if self._depth > _MAX_DEPTH:
            event = self.peek_event()  # type: ignore[no-untyped-call]  # types-PyYAML leaves it untyped
            mark = cast("yaml.error.Mark", event.start_mark)  # pyright: ignore[reportUnknownMemberType]
            raise yaml.MarkedYAMLError(
                problem=(
                    f"nested more than {_MAX_DEPTH} levels deep — a spec document does"
                    " not nest this far, and deeper would exhaust the parser"
                ),
                problem_mark=mark,
            )
        try:
            # The stub narrows `index` to int; PyYAML itself passes None for
            # the document root, hence the wider parameter and the cast here.
            return super().compose_node(parent, cast("int", index))
        finally:
            self._depth -= 1

    # ....................... #

    def get_single_node(self) -> yaml.Node | None:
        """The composed document, measured before anything constructs it.

        Accounting runs here — once, on the finished node graph — rather than
        per alias during composition, because an alias *inside its own anchor*
        resolves to a node whose children are not composed yet: a per-alias
        walk sees an empty shell, undercounts it, and lets a cyclic document
        through to construct a recursive Python value no consumer can walk
        (measured: ``a: &x {b: *x}`` loaded and made ``d["a"]["b"] is
        d["a"]`` true). On the finished graph the cycle is visible and the
        weights are final.
        """
        root = super().get_single_node()
        if root is None:
            return root
        memo: dict[int, int] = {}
        try:
            expanded = _expanded_size(root, memo)
        except _RecursiveAlias as cycle:
            raise yaml.MarkedYAMLError(
                problem=(
                    "an alias refers to a node inside its own anchor — the"
                    " document would construct a recursive value no consumer"
                    " can read; name a completed anchor instead"
                ),
                problem_mark=cycle.node.start_mark,
            ) from None
        budget = max(_ALIAS_EXPANSION_FACTOR * len(memo), _ALIAS_EXPANSION_FLOOR)
        if expanded > budget:
            raise yaml.MarkedYAMLError(
                problem=(
                    f"aliases expand this document to {expanded:,} nodes from"
                    f" {len(memo):,} written ones, over the {budget:,} allowed —"
                    " write the repeated content out, or split the document"
                ),
                problem_mark=root.start_mark,
            )
        return root

    # ....................... #

    def scan_flow_scalar_non_spaces(self, double: bool, start_mark: yaml.error.Mark) -> list[str]:
        """A ``\\U`` escape past the last code point is a YAML error, here.

        PyYAML checks that the eight digits are hex and hands them to ``chr``,
        whose ``ValueError`` (``OverflowError`` past a C int) would cross the
        loader as itself.
        """
        try:
            return cast(
                "list[str]",
                super().scan_flow_scalar_non_spaces(double, start_mark),  # pyright: ignore[reportUnknownMemberType]
            )
        except (ValueError, OverflowError):
            raise yaml.MarkedYAMLError(
                context="while scanning a double-quoted scalar",
                context_mark=start_mark,
                problem="found a \\U escape past U+10FFFF, the last code point",
                problem_mark=self.get_mark(),
            ) from None

    # ....................... #

    def construct_object(self, node: yaml.Node, deep: bool = False) -> Any:
        """A value its YAML type cannot hold is a YAML error at its line.

        The safe loader reads ``2026-13-01`` as a date, and PyYAML's builders
        check nothing before they read: ``2026-13-01`` raises ``ValueError``,
        ``!!int ""`` an ``IndexError``, ``!!bool maybe`` a ``KeyError`` and
        ``!!timestamp x`` an ``AttributeError``. Whatever a builder raises that
        is not already a YAML error says the value cannot be built, so all of
        it is caught. A value built from children carries the first child's
        error, which is a YAML error by then and passes through unwrapped.
        """
        try:
            return super().construct_object(node, deep=deep)  # pyright: ignore[reportUnknownMemberType]
        except yaml.YAMLError:
            raise
        except Exception as exc:  # every builder's failure, as above
            kind = node.tag.rsplit(":", 1)[-1]
            value = repr(node.value) if isinstance(node, yaml.ScalarNode) else "the value"
            reason = f" ({exc})" if isinstance(exc, ValueError) else ""
            raise yaml.MarkedYAMLError(
                problem=(
                    f"cannot read {value} as a YAML {kind}{reason}; if it is text,"
                    " quote it and drop any !! tag"
                ),
                problem_mark=node.start_mark,
            ) from None

    # ....................... #

    def _construct_key(self, node: yaml.Node) -> object:
        """``construct_object`` pinned to ``object`` — types-PyYAML leaves it untyped."""

        return cast(
            "object",
            self.construct_object(node, deep=True),  # pyright: ignore[reportUnknownMemberType]
        )

    # ....................... #

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        if not isinstance(node, yaml.MappingNode):  # `!!set [a]`: SafeLoader names the node kind
            return super().construct_mapping(node, deep=deep)

        seen: set[object] = set()

        for key_node, _value_node in node.value:
            key = self._construct_key(key_node)
            if not isinstance(key, Hashable):  # SafeLoader rejects it below
                continue
            if key in seen:
                raise yaml.MarkedYAMLError(
                    problem=f"duplicate key {key!r}",
                    problem_mark=key_node.start_mark,
                )
            seen.add(key)

        return super().construct_mapping(node, deep=deep)


# ....................... #


def load_yaml_mapping(text: str, *, document: str) -> dict[str, object]:
    """Parse one YAML document into a mapping, strictly.

    Duplicate keys, YAML syntax errors, unsafe tags, and non-mapping roots are
    all :class:`SpecParseError` with the document name as source path. So are
    the three adversarial shapes — an oversized document, nesting past the
    parser's depth, aliases that expand a small document into a huge value —
    which is the same guarantee the filter parser makes for its input: a
    hostile document yields a refusal naming the limit, never a
    ``RecursionError`` and never memory exhaustion.
    """
    if len(text) > _MAX_SPEC_CHARS:
        raise SpecParseError(
            f"the document is {len(text):,} characters, over the"
            f" {_MAX_SPEC_CHARS:,} limit — split it into multiple spec files",
            source_path=document,
        )

    try:
        # SafeLoader subclass: only plain YAML types construct (S-0019/yaml-parsing).
        data = yaml.load(text, Loader=_StrictSafeLoader)  # noqa: S506 — a SafeLoader subclass, see above
    except yaml.YAMLError as exc:
        raise SpecParseError(f"invalid YAML: {exc}", source_path=document) from exc

    if not isinstance(data, dict):
        raise SpecParseError(
            f"a spec document must be a YAML mapping, got {type(data).__name__}",
            source_path=document,
        )

    mapping = cast("dict[object, object]", data)
    bad_keys = [key for key in mapping if not isinstance(key, str)]

    if bad_keys:
        raise SpecParseError(
            f"spec document keys must be strings, got {bad_keys[0]!r}",
            source_path=document,
        )

    return {str(key): value for key, value in mapping.items()}


# ....................... #


def flatten_collected(errors: list[BloomeryError]) -> tuple[BloomeryError, ...]:
    """Flatten already-aggregated errors into one flat collected tuple."""
    flat: list[BloomeryError] = []

    for err in errors:
        if err.collected:
            flat.extend(err.collected)
        else:
            flat.append(err)

    return tuple(flat)


# ....................... #
# Naming and binding a step (S-0034/step-manifest)
#
# Defined here rather than in ``spec.steps`` — which re-exports both, so every
# shipped import path is unchanged — because two documents name a step and
# ``spec.steps`` imports one of them: ``quality.Repair.via`` references a
# ``sql_macro`` (S-0033/D-87) while ``spec.steps`` reads ``quality``'s
# ``ExpressionRule`` for a step output's rules. Whichever way that pair is
# written it is a cycle, so the two primitives move below both.


# ....................... #


#: ``ref@version`` — the only way a spec names a step.
USE_PATTERN = r"^[a-z][a-z0-9_]*@[1-9][0-9]*$"

StepUse = Annotated[str, StringConstraints(pattern=USE_PATTERN)]

#: A parameter value a call site may set. ``float`` is deliberately absent
#: (S-0020/D-5) — a decimal arrives as ``Decimal``, and a YAML float would
#: reach emission as a binary approximation of what the author wrote.
ParameterValue = str | int | bool | Decimal
