"""The ``MetricSet`` spec kind (S-0019/spec-model-surface; original spec §3.2 templates).

Project-authored metrics mirroring the catalog's ``metric_templates``: a
metric either references a template by ``template:`` or is fully inline
(``expr``/``agg``/``grain``). Additivity is typed — ``semi_additive`` carries
a :class:`~bloomery.spec.common.SemiAdditivePolicy`, ``ratio`` a
:class:`~bloomery.spec.common.RatioSpec` and ``non_additive`` a
:class:`DerivedSpec`; their
*presence* is shape-validated here, their necessity is enforced at the
guardrail stage (``NonAdditiveWithoutComponents``, S-0023).

The time-shaped forms (S-0050) also live here, and this module owns their
grammar because both readers of it are metric-shaped: ``derived:`` computes a
metric from other metrics, each input optionally read at an ``offset:``;
``cumulative:`` accumulates a metric's own measure over a window. ``filter:``
restricts the rows a metric aggregates, as a typed predicate list and never
as a SQL string (S-0050/D-8).

Parse validates shape and grammar only (S-0019/D-4). What needs the marts —
that a filter's dimension is flattened somewhere and fits the column's type,
that a derived expression references only declared aliases — is checked at
the guardrail stage, batched with every other model error.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BeforeValidator, Field, StringConstraints, model_validator

from bloomery.spec.common import (
    AdditivityName,
    BetterName,
    DimensionName,
    Label,
    MemberName,
    RatioSpec,
    SemiAdditivePolicy,
    SpecModel,
    SqlText,
    Synonyms,
)

# ----------------------- #

__all__ = [
    "TIME_WINDOW_PATTERN",
    "CumulativeSpec",
    "DerivedSpec",
    "FilterOpName",
    "FilterValue",
    "Metric",
    "MetricFilter",
    "MetricInputSpec",
    "MetricOffset",
    "MetricSet",
    "PeriodAggregationName",
    "TimeGrainName",
    "TimeWindowString",
    "parse_time_window",
]

# ....................... #
# Time vocabulary (S-0050/D-2)

#: The grains an offset window, an offset target and a cumulative window may
#: name — the mart's own date buckets (S-0027/D-4), one definition shared by
#: all three. ``hour`` is deliberately absent even though MetricFlow accepts
#: it: the emitted time spine is day-grain (S-0025/D-13), so an hourly window
#: would resolve against a spine that cannot express it.
TimeGrainName = Literal["day", "week", "month", "quarter", "year"]

#: ``"<count> <grain>"`` — ``"1 year"``, ``"7 days"``, ``"3 months"``. A
#: plural ``s`` is accepted and normalized away by :func:`parse_time_window`;
#: a zero count is refused, because a window of nothing is a metric equal to
#: its own input written the long way.
TIME_WINDOW_PATTERN = r"^[1-9][0-9]* (?:day|week|month|quarter|year)s?$"

TimeWindowString = Annotated[str, StringConstraints(pattern=TIME_WINDOW_PATTERN)]


# ....................... #
# Filter vocabulary (S-0050/D-8, S-0050/D-10, S-0050/D-12)

#: The operators a metric *definition* may pin. Deliberately **not**
#: :class:`bloomery.planner.request.Op`, which is what a *request* may ask:
#: that set carries ``like``/``ilike``, whose ``\`` escape language, ``ESCAPE``
#: clause and case-folding portability argument (S-0032 decision 13) buy
#: nothing in a definition, where the author knows the values. Two vocabularies
#: by decision (D12), not by accident — a future reader seeing both should not
#: reach for the merge.
FilterOpName = Literal["eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "is_null"]

#: What a ``ne`` or ``not_in`` filter does with a row whose dimension is NULL
#: (S-0050/D-17): ``include`` keeps it, ``exclude`` is SQL's three-valued answer.
FilterNulls = Literal["include", "exclude"]

#: The operators taking exactly one value; everything else takes one or more.
_SINGLE_VALUE_OPS = frozenset({"eq", "ne", "gt", "gte", "lt", "lte", "is_null"})

#: Both semantic targets template with braces — Jinja on MetricFlow,
#: ``{member}`` on Cube — so a value carrying one would need per-target
#: neutralization, and two escaping rules that can disagree is the defect this
#: project keeps finding in itself (S-0050/D-13).
_TEMPLATE_CHARS = re.compile(r"[{}]")


def _filter_value(value: object) -> object:
    """One authored filter value, before coercion (S-0050/D-13).

    Runs *before* pydantic's union coercion so it sees what the document
    actually said: a YAML ``1.5`` arrives here as a ``float`` and is refused
    by type, where after coercion it would already have become a ``Decimal``
    and the refusal would have nothing left to see.
    """

    if isinstance(value, float):
        msg = (
            f"filter value {value!r} is a float, and no float ever reaches an emission "
            'path (S-0020/D-5). Fix: write it as a quoted string — "1.5" — which parses '
            "as an exact Decimal"
        )
        raise ValueError(msg)

    if isinstance(value, Decimal) and not value.is_finite():
        msg = (
            f"filter value {value!r} is non-finite: `amount < nan` is never TRUE on some "
            "engines and always TRUE on others (S-0032/D-5). Fix: write a real value"
        )
        raise ValueError(msg)

    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("filter value contains a NUL byte — refused")
        if _TEMPLATE_CHARS.search(value):
            msg = (
                f"filter value {value!r} contains a template brace. Both semantic targets "
                "template with braces — Jinja on MetricFlow, {member} on Cube — and a value "
                "carrying one has no neutralization both agree on (S-0050/D-13)"
            )
            raise ValueError(msg)

    return value


#: A metric-filter literal. ``bool`` precedes ``int`` so ``true`` stays a
#: boolean; ``float`` is absent by construction and refused by name above.
FilterValue = Annotated[
    bool | int | Decimal | date | datetime | str, BeforeValidator(_filter_value)
]


class MetricFilter(SpecModel):
    """One row-level restriction on a metric (S-0050/D-8).

    ``dimension`` names a column flattened on the mart carrying the metric;
    that it is flattened, and that ``values`` fit its declared type, is a
    guardrail (D9) — this layer checks only what is decidable from the
    document: the operator/arity coherence, and that the name is a bare
    identifier. The second is not cosmetic — see
    :data:`~bloomery.spec.common.DimensionName`, which the reference is typed
    with: this is the one place a member name reaches a template unquoted.

    ``column`` names another dimension of the same mart to compare against in
    place of ``values`` (S-0007/D-9), with ``eq`` or ``ne`` only. Whether the
    two columns are comparable at all is R021's question, asked by the
    guardrail; this layer checks only that exactly one of the two keys is
    present and that the operator is one a column comparison takes.

    ``nulls`` says what ``ne`` or ``not_in`` does with a row whose dimension is
    NULL (S-0050/D-17). Whether the dimension can be NULL, and so whether the
    key is required, is the guardrail's question; this layer refuses it on any
    other operator.
    """

    dimension: DimensionName
    op: FilterOpName
    values: tuple[FilterValue, ...] = ()
    column: DimensionName | None = None
    nulls: FilterNulls | None = None

    # ....................... #

    @model_validator(mode="after")
    def _arity(self) -> MetricFilter:
        if self.nulls is not None and self.op not in ("ne", "not_in"):
            msg = (
                f"filter on {self.dimension!r} ({self.op}) sets nulls:, which only ne and "
                "not_in take: they are the operators whose answer on a NULL row reads as "
                "the opposite of what the filter says (S-0050/D-17)"
            )
            raise ValueError(msg)
        if self.column is not None:
            if self.values:
                msg = (
                    f"filter on {self.dimension!r} names both column: and values: — "
                    "compare against another dimension or against literals, not both"
                )
                raise ValueError(msg)
            if self.op not in ("eq", "ne"):
                msg = (
                    f"filter on {self.dimension!r} ({self.op}) compares against column "
                    f"{self.column!r}, which takes eq or ne only"
                )
                raise ValueError(msg)
        elif self.op == "is_null":
            if len(self.values) != 1 or not isinstance(self.values[0], bool):
                msg = (
                    f"filter on {self.dimension!r} (is_null) takes exactly one bool — "
                    "true renders IS NULL, false renders IS NOT NULL"
                )
                raise ValueError(msg)
        elif self.op in _SINGLE_VALUE_OPS:
            if len(self.values) != 1:
                msg = (
                    f"filter on {self.dimension!r} ({self.op}) takes exactly 1 value, "
                    f"got {len(self.values)}"
                )
                raise ValueError(msg)
        elif not self.values:
            msg = f"filter on {self.dimension!r} ({self.op}) needs at least one value"
            raise ValueError(msg)

        return self


# ....................... #


class MetricOffset(SpecModel):
    """How far back a derived metric's input reads (S-0050/D-2): exactly one
    of a fixed ``window`` or the start of the containing period.

    ``{window: "1 year"}`` against a monthly grouping is the same month one
    year earlier; ``{to_grain: month}`` against a daily grouping is the first
    day of each row's own month.
    """

    window: TimeWindowString | None = None
    to_grain: TimeGrainName | None = None

    # ....................... #

    @model_validator(mode="after")
    def _exactly_one(self) -> MetricOffset:
        if (self.window is None) == (self.to_grain is None):
            msg = "offset requires exactly one of 'window' or 'to_grain'"
            raise ValueError(msg)

        return self


# ....................... #


class MetricInputSpec(SpecModel):
    """One input of a derived metric — the metric read, and optionally the
    offset it is read at. Its *alias* is the key it sits under in
    :attr:`DerivedSpec.inputs`, because the alias is what the expression
    references (S-0050/D-1)."""

    metric: str
    offset: MetricOffset | None = None


# ....................... #


class DerivedSpec(SpecModel):
    """A metric computed by an expression over other metrics (S-0050/D-1).

    ``inputs`` is a mapping keyed by alias rather than a list: the alias is
    the input's identity because ``expr`` references it, and a mapping makes a
    duplicate alias unrepresentable instead of something to validate. That the
    expression references only declared aliases is a guardrail — it needs the
    parsed expression, which lives a layer up.
    """

    expr: SqlText
    inputs: dict[MemberName, MetricInputSpec] = Field(min_length=1)

    # ....................... #

    @property
    def input_metrics(self) -> tuple[str, ...]:
        """The distinct metrics this one depends on, sorted.

        The single definition of that set: the reference checker validates
        these names against the metric set, and the template merge unions them
        into ``requires_metrics`` so the resolution DAG carries the edges
        (S-0050/D-3). Two spellings of "what a derived metric depends on" is
        how the two come to disagree.
        """

        return tuple(sorted({spec.metric for spec in self.inputs.values()}))


# ....................... #


#: How a cumulative metric collapses to one value when the request asks for a
#: grain **coarser** than the accumulation — a month-to-date series asked for by
#: month has one value per day and must answer with one.
#:
#: ``last`` by default, which is a deliberate divergence from MetricFlow's own
#: ``first`` and the only one this project takes. Measured on the
#: ``period_over_period`` fixture: March 2024 totalled 257, and under ``first``
#: a metric named ``revenue_mtd`` reported **100** — the running total on the
#: 1st, which is a number nobody asks for and is not month-to-date by any
#: reading. ``last`` reports 257, the accumulation at the period's end, which is
#: what the metric's own name claims.
#:
#: The key exists because the default is not the whole answer: dbt lets an
#: author set this and bloomery pinned it, which removed a choice rather than
#: inheriting a convention. An author who wants ``first`` writes ``first``.
PeriodAggregationName = Literal["first", "last", "average"]


class CumulativeSpec(SpecModel):
    """A metric's accumulation over time (S-0019/D-10, lowered by S-0050
    D5): exactly one of a trailing ``window`` or a ``grain_to_date``.

    ``{window: "7 days"}`` is a trailing seven-day total; ``{grain_to_date:
    month}`` is month-to-date. The metric keeps its own measure and its own
    ``additivity`` — that describes the measure, while this describes how the
    measure accumulates (D6).

    ``period_agg`` decides what a request coarser than the accumulation gets;
    see :data:`PeriodAggregationName` for why it defaults to ``last``.
    """

    window: TimeWindowString | None = None
    grain_to_date: TimeGrainName | None = None
    period_agg: PeriodAggregationName = "last"

    # ....................... #

    @model_validator(mode="after")
    def _exactly_one(self) -> CumulativeSpec:
        if (self.window is None) == (self.grain_to_date is None):
            msg = "cumulative requires exactly one of 'window' or 'grain_to_date'"
            raise ValueError(msg)

        return self


# ....................... #


def parse_time_window(window: str) -> tuple[int, str]:
    """``"3 months"`` → ``(3, "month")``. The one place the plural is dropped.

    Total on :data:`TimeWindowString`, which is the only type that reaches it:
    the pattern has already established the shape, so this splits rather than
    validates.
    """

    count, _, grain = window.partition(" ")
    return int(count), grain.rstrip("s")


# ....................... #


class Metric(SpecModel):
    """One authored metric: a template instantiation or an inline definition.

    Shape-only at parse (S-0019/D-4): whether ``template`` exists, leaves are
    reachable, or the additivity policy is complete is checked downstream
    (resolution S-0022; guardrails S-0023).
    """

    #: A stable identity, minted once and never edited (S-0067/the-field). When
    #: present it replaces the name in this node's lineage id, so a rename
    #: relabels a vertex instead of deleting one node and adding another.
    #:
    #: **Opaque** (D2): compared for equality, never parsed, never used to
    #: derive a path, a relation name or an ordering. Absent everywhere, a
    #: project compiles byte for byte as it does today (D3).
    id: str | None = Field(default=None, min_length=1)
    template: str | None = None
    description: str | None = None
    #: A short display name; the description is the explanation (S-0094/D-3).
    label: Label | None = None
    #: ``None`` takes the template's, and an authored ``[]`` clears them (S-0094/D-3).
    synonyms: Synonyms | None = None
    #: Which direction of change is good news (S-0094/D-11). Absent, the
    #: template's; absent there too, undeclared.
    better: BetterName | None = None
    requires: tuple[str, ...] = ()
    requires_metrics: tuple[str, ...] = ()
    grain: str | None = None
    additivity: AdditivityName | None = None
    agg: str | None = None
    expr: SqlText | None = None
    ratio: RatioSpec | None = None
    semi_additive: SemiAdditivePolicy | None = None
    cumulative: CumulativeSpec | None = None
    derived: DerivedSpec | None = None
    filter: tuple[MetricFilter, ...] = ()
    #: Who is responsible for this, as a free string (S-0062/owner). Reaches
    #: every target's owner slot and changes no SQL.
    #:
    #: **A declaration bloomery does not verify.** Nobody is paged, the name is
    #: not checked against a directory, and an owner who has left reads exactly
    #: like one who has not. Not validated as an email, a handle or a team name
    #: either (D8): every project spells this differently, and a format rule
    #: would refuse spellings that are correct for their reader.
    owner: str | None = None
    #:
    #: **Never merged from a template.** A template is instantiated many times,
    #: so an owner it carried would appear on every instantiation as an owner
    #: nobody wrote — which is D2's argument against mart inheritance, at the
    #: other edge. `MetricTemplate` therefore has no `owner` key at all, the
    #: way it has no `id` (S-0067/the-field, same reasoning).


# ....................... #


class MetricSet(SpecModel):
    """The per-project metric document (``metrics_version``), at most one per
    project (S-0019/spec-model-surface)."""

    #: Pinned to the one version bloomery implements (S-0035/D-7). It was
    #: ``int`` with ``ge=1``, which accepted a document written for a future
    #: bloomery and silently applied v1 semantics to it — the exact misreading
    #: a version key exists to refuse. This key is also the document-kind
    #: discriminator, so it stays required: a document without one cannot be
    #: identified at all.
    metrics_version: Literal[1]
    metrics: dict[MemberName, Metric]

    # ....................... #

    @model_validator(mode="after")
    def _node_ids_are_unique(self) -> Self:
        """No two metrics mint the same lineage node id (S-0067/risks).

        **Over the resulting keys**, not over the ids: what has a uniqueness
        requirement is the string the node id is built from. Comparing ids to
        each other misses an ``id:`` equal to another node's *name* — the
        collision a partial rollout writes by accident — and comparing ids to
        names refuses a project whose keys do not collide at all.

        Here rather than in the guardrail stage, and the reason is where
        ``resolve()`` sits: it builds and returns the graph *before* the
        guardrails run, so a duplicate refused there would already have
        collapsed two nodes into one in a graph a library caller is holding.
        Every other guardrail leaves that graph accurate and unsafe; this one
        left it inaccurate (logs/T-0032.md, attempt 4). ``_refs_are_unique``
        below is the same shape for the same reason.
        """

        claimed: dict[str, list[str]] = {}

        for name in self.metrics:
            claimed.setdefault(self.metrics[name].id or name, []).append(name)

        collisions = {k: v for k, v in sorted(claimed.items()) if len(v) > 1}

        if collisions:
            spelled = "; ".join(
                f"{', '.join(repr(n) for n in names)} all mint 'metric.{node_key}'"
                for node_key, names in collisions.items()
            )
            msg = (
                f"two or more metrics claim one lineage identity: {spelled}. A stable "
                "'id:' is one identity, and two nodes claiming it leave the graph holding "
                "one vertex where this document declares two (S-0067/risks). Fix: give each "
                "an 'id:' of its own, and never copy one between specs"
            )
            raise ValueError(msg)

        return self
