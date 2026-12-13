"""The metric-shape guard (S-0050/D-5, S-0050/D-7, S-0050/D-9) — the refusals the four
time- and filter-shaped metric forms need.

Everything here is decidable from the draft IR, and every failure is a *model*
error rather than a target's inability: a metric that declares two mutually
exclusive shapes, an expression naming an input that does not exist, a filter
on a dimension no mart flattens. Each one would otherwise reach a semantic
emitter as an invalid manifest or — worse — compile clean and answer with a
number nobody asked for.

This replaces the blanket ``cumulative:`` refusal that stood while nothing
lowered it (S-0019/D-10). The refusal was right for as long as it held; what
survives it is narrower and named per case, because "reserved surface" is no
longer why any of these fail.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final

from sqlglot import exp

from bloomery.errors import (
    GuardrailError,
    InvalidMetricShape,
    MartMissingTimeDimension,
    MetricFilterInvalid,
    RatioOperandsDisagree,
    UndeclaredRatioRows,
    guaranteed,
)
from bloomery.ir import COMPUTED, Additivity, mart_expr
from bloomery.semantic import RatioRowsRefusal, Refutation, prove_ratio_rows
from bloomery.semantic.proof import prove_comparable
from bloomery.typing import (
    BoolType,
    DateType,
    DecimalType,
    IntType,
    StringType,
    TimestampType,
)

if TYPE_CHECKING:
    from bloomery.ir import EntityIR, MartDimensionIR, MartIR, MetricFilterIR, MetricIR, ProjectIR
    from bloomery.typing import LogicalType

# ----------------------- #

__all__ = [
    "check_metrics",
    "day_columns",
    "literal_fits",
    "mart_roles",
]


def _is_temporal(value: str, *, with_time: bool) -> bool:
    """Whether a filter value really is the ISO temporal it looks like.

    Parsed rather than pattern-matched. A length-and-separator check passes
    ``"2026-99-99"``, which then reaches SQL as a literal compared against a
    date column and fails on the engine — a model error decidable from the spec
    alone, surfacing at run time with the engine's message instead of at compile
    time with the column's name. That is the trade S-0033/D-13 already refused
    for range bounds, and it is refused here for the same reason.

    ``date.fromisoformat`` accepts only a date; a ``timestamp`` column takes
    either, because a date is a valid instant in it and
    ``resolve.build._metric_filters`` writes whichever the author wrote.
    """

    try:
        date.fromisoformat(value)
    except ValueError:
        pass
    else:
        return True

    if not with_time:
        return False

    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False

    return True


def _within(value: Decimal, declared: DecimalType) -> bool:
    """Whether a decimal literal fits the column's declared ``(precision,
    scale)``.

    Finiteness alone let a 23-digit value through against a ``decimal(12,4)``
    column, and the emitted literal is never cast (S-0030/D-8) — so the
    comparison reached the engine as a number the column cannot represent. Both
    halves are checked: digits after the point beyond ``scale`` would be
    silently rounded, and digits before it beyond ``precision - scale`` cannot
    be stored at all.

    The width is read off the value, not off its spelling, and that is the whole
    difficulty. ``Decimal("1E+10")`` carries one digit and a *positive*
    exponent, so counting ``digits`` alone calls it one integral digit and lets
    it through; ``Decimal("1.23000")`` carries five and a scale of five, so
    counting them all rejects a value a ``decimal(9,2)`` column holds exactly.
    Trailing zeros are stripped by hand rather than by ``normalize()``, and the
    exponent is read rather than ``quantize`` called, because both of those
    consult the arithmetic context — 28 digits by default — and would round the
    very values this exists to reject.
    """

    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int):  # pragma: no cover — non-finite is refused above
        return False

    digits = list(value.as_tuple().digits)

    while exponent < 0 and digits and digits[-1] == 0:
        digits.pop()
        exponent += 1

    if not digits or digits == [0]:
        return True  # zero fits every (precision, scale)

    integral = len(digits) + exponent

    return max(-exponent, 0) <= declared.scale and integral <= declared.precision - declared.scale


# ....................... #


#: The range an ``int`` column holds: BIGINT, signed 64-bit, on every port.
_INT64_MIN, _INT64_MAX = -(2**63), 2**63 - 1


def literal_fits(value: str | int | bool | Decimal, declared: LogicalType) -> bool:
    """Whether one filter value can be compared against a column of this type
    without a cast (S-0030/D-8's rule, applied at compile time), and whether a
    mapping's constant can be that column's value (S-0019/D-16).

    ``str`` is the carrier for decimals YAML would round and for temporals the
    IR has no tag for, so it is accepted against a numeric or temporal column
    only when it parses as one — never as an implicit cast of arbitrary text.
    """

    if isinstance(declared, BoolType):
        return isinstance(value, bool)

    # ``bool`` is an ``int`` subclass, and a boolean against a numeric column
    # is an authoring mistake rather than a narrowing.
    if isinstance(value, bool):
        return False

    if isinstance(declared, IntType):
        # An `int` column is a BIGINT on every port: a signed 64-bit integer.
        return isinstance(value, int) and _INT64_MIN <= value <= _INT64_MAX

    if isinstance(declared, DecimalType):
        try:
            parsed = Decimal(value)
        except InvalidOperation:
            return False
        return parsed.is_finite() and _within(parsed, declared)

    if isinstance(declared, StringType):
        return isinstance(value, str)

    if isinstance(declared, (DateType, TimestampType)):
        return isinstance(value, str) and _is_temporal(
            value, with_time=isinstance(declared, TimestampType)
        )

    return False  # pragma: no cover — the logical-type set is closed


# ....................... #


def _check_measure_columns(
    metric: MetricIR, mart: MartIR, path: str, draft: ProjectIR
) -> list[GuardrailError]:
    """A measure's ``expr`` against one mart carrying it (S-0050/D-16).

    The expression reaches MetricFlow, Cube and the rollups as written and is
    read against the mart's columns. Nothing binds a template's canonical names
    to the fields they link, so `unit_price * quantity` over a mart that spells
    the field `qty` compiled clean and failed at query time (#338). Only an
    unqualified name is checked: a qualified one names a relation this mart
    does not have either, and is not this check's claim, and nor is a column
    inside a subquery, which reads its own relation.

    It reads the expression as this mart's emitters do, with a joined entity's
    canonical bound to the column the mart flattened it into (S-0022/D-12).
    """

    expr = mart_expr(metric, mart, draft)

    if expr is None:
        return []

    carried = {column.name for column in mart.columns}
    missing = sorted(
        {
            column.name
            for column in expr.ast().find_all(exp.Column)
            if not column.table
            and column.name not in carried
            and column.find_ancestor(exp.Select) is None
        }
    )

    if not missing:
        return []

    msg = (
        f"metric {metric.name!r} reads {', '.join(repr(name) for name in missing)}, which "
        f"mart {mart.name!r} carries no column for; its expr is emitted as written and read "
        f"against the mart's columns (S-0050/D-16). Fix: name the field after its canonical, "
        f"or write the metric's expr over the mart's column names"
    )
    return [InvalidMetricShape(msg, source_path=path)]


# ....................... #


def _check_filter(
    metric: MetricIR,
    clause: MetricFilterIR,
    mart: MartIR,
    path: str,
    entities: tuple[EntityIR, ...],
) -> list[GuardrailError]:
    """One filter clause against one mart carrying the metric (S-0050/D-9)."""

    categorical = {
        dimension.column: dimension for dimension in mart.dimensions if dimension.ref.role is None
    }

    if clause.dimension not in categorical:
        roles = sorted(
            dimension.column for dimension in mart.dimensions if dimension.ref.role is not None
        )
        if clause.dimension in roles:
            msg = (
                f"metric {metric.name!r} filters on date-role dimension "
                f"{clause.dimension!r}. A metric restricted to a fixed period is a "
                "constant, not a metric — express the time relation as cumulative: "
                "{window|grain_to_date} or as a derived metric with an offset: "
                "(S-0050)"
            )
            return [MetricFilterInvalid(msg, source_path=path)]

        known = sorted(categorical)
        msg = (
            f"metric {metric.name!r} filters on {clause.dimension!r}, which mart "
            f"{mart.name!r} does not flatten as a categorical dimension; known: {known}. "
            "Fix: flatten the column onto the mart, or filter on one it already carries"
        )
        return [MetricFilterInvalid(msg, source_path=path)]

    if clause.column is not None:
        compared = _check_comparison(metric, clause, clause.column, mart, path, categorical)
        return compared or _check_nulls(metric, clause, mart, path, entities)

    if clause.op == "is_null":
        return []

    declared = guaranteed(
        (column.type for column in mart.columns if column.name == clause.dimension),
        expected=f"a column backing dimension {clause.dimension!r} of mart {mart.name!r}",
        by="the mart flattener, which builds every dimension from a column it flattened",
    )
    unfit = [value for value in clause.values if not literal_fits(value, declared)]

    if unfit:
        msg = (
            f"metric {metric.name!r} filters {clause.dimension!r} "
            f"({type(declared).__name__}) against {unfit!r}, which does not fit the "
            "column's declared type — filter values are never cast (S-0030/D-8). "
            "Fix: write the value in the column's own type"
        )
        return [MetricFilterInvalid(msg, source_path=path)]

    return _check_nulls(metric, clause, mart, path, entities)


def _check_nulls(
    metric: MetricIR,
    clause: MetricFilterIR,
    mart: MartIR,
    path: str,
    entities: tuple[EntityIR, ...],
) -> list[GuardrailError]:
    """A ``ne`` or ``not_in`` on a dimension that can be NULL says what NULL
    means (S-0050/D-17): SQL's answer drops those rows, and the filter reads as
    keeping everything but its values."""

    if clause.op not in ("ne", "not_in") or clause.nulls is not None:
        return []

    nullable = [
        name
        for name in (clause.dimension, clause.column)
        if name is not None and _can_be_null(name, mart, entities)
    ]
    if not nullable:
        return []

    msg = (
        f"metric {metric.name!r} filters {clause.dimension!r} with {clause.op}, and "
        f"{' and '.join(repr(name) for name in nullable)} can be NULL on mart {mart.name!r}: "
        f"SQL's {clause.op} drops those rows, which reads as the opposite of the filter. "
        "Fix: say which you mean, nulls: include to keep them or nulls: exclude to drop them "
        "(S-0050/D-17)"
    )
    return [MetricFilterInvalid(msg, source_path=path)]


def _can_be_null(name: str, mart: MartIR, entities: tuple[EntityIR, ...]) -> bool:
    """Whether a mart column can hold NULL: unless it is a key or a required
    column of the mart's base entity. A column flattened from a joined entity
    is NULL wherever the LEFT JOIN misses, even when its own entity requires
    it. A base column keeps its own name; a joined one carries its prefix, so a
    self-join is told apart by name, not by entity.

    ``entities`` is the composed view (S-0002/D-9): a local mart may be built
    on an imported entity, which the draft's own entities do not carry.
    """

    column = guaranteed(
        (column for column in mart.columns if column.name == name),
        expected=f"a column backing dimension {name!r} of mart {mart.name!r}",
        by="the categorical check and R021, which name only flattened columns",
    )
    if column.source_entity != mart.base or column.name != column.source_column:
        return True

    base = guaranteed(
        (entity for entity in entities if entity.name == mart.base),
        expected=f"the base entity {mart.base!r} of mart {mart.name!r}",
        by="the mart flattener, which resolves the base before any column",
    )
    if column.source_column in base.key:
        return False
    return not any(field.name == column.source_column and field.required for field in base.columns)


# ....................... #


def mart_roles(mart: MartIR) -> dict[str, tuple[str, str]]:
    """The ``(dimension, member)`` pair each role-carrying column of ``mart``
    plays, the map R021 reads (S-0007/what-each-fact-buys)."""

    return {
        column.name: (column.role_of, column.source_column)
        for column in mart.columns
        if column.role_of is not None
    }


def day_columns(mart: MartIR) -> dict[str, str]:
    """Each date-role source column of ``mart`` → the day-bucket column serving
    it, the lookup a semi-additive ``over:`` goes through (S-0023/D-13).

    When two roles bucket the same column the lexicographically first role
    wins: columns are sorted by name, so first-seen is first. One copy, read by
    this guard, the MetricFlow emitter and the planner's explanation, so the
    three cannot disagree about which column ``over:`` names.

    A base column's buckets only: ``over`` names a column of the metric's own
    entity, and the buckets of a date flattened from a joined entity trace to
    that entity's column, whose name could be the same (S-0027/D-11).
    """

    day_by_source: dict[str, str] = {}

    for column in mart.columns:
        if column.ref is not None and column.ref.dimension == "day" and column.via is None:
            day_by_source.setdefault(column.source_column, column.name)

    return day_by_source


def _check_over(metric: MetricIR, mart: MartIR, path: str) -> list[GuardrailError]:
    """A semi-additive ``over:`` against one mart listing the metric (S-0023/D-13).

    Every listing mart rather than the owner, for S-0050/D-9's reason: the
    owner is the cheapest mart, so checking it alone would let a ``cost_hint``
    edit decide whether the spec is valid.
    """

    if metric.additivity is not Additivity.SEMI_ADDITIVE or metric.semi_additive is None:
        return []

    over = metric.semi_additive.over.qualified
    day_by_source = day_columns(mart)

    if over in day_by_source:
        return []

    msg = (
        f"metric {metric.name!r} is semi_additive over {over!r}, but mart {mart.name!r}, "
        "which lists it, declares no date role over a column of that name — over: names "
        "the column a {date: ..., role: ...} flatten step is declared over, not a bucket "
        "it produces, on every mart listing the metric (S-0023/D-13). Fix: set over: to "
        f"one of the columns mart {mart.name!r} declares a date role over, "
        f"{sorted(day_by_source)}, or add a date role over the column you meant"
    )

    return [MartMissingTimeDimension(msg, source_path=path)]


def _check_comparison(
    metric: MetricIR,
    clause: MetricFilterIR,
    other: str,
    mart: MartIR,
    path: str,
    categorical: dict[str, MartDimensionIR],
) -> list[GuardrailError]:
    """A ``column:`` filter (S-0007/D-9): the other side is a categorical
    dimension of the same mart, and R021 proves the two comparable."""

    if other not in categorical:
        msg = (
            f"metric {metric.name!r} compares {clause.dimension!r} to {other!r}, which "
            f"mart {mart.name!r} does not flatten as a categorical dimension; known: "
            f"{sorted(categorical)}. Fix: compare against a column the mart carries"
        )
        return [MetricFilterInvalid(msg, source_path=path)]

    answer = prove_comparable(clause.dimension, other, mart_roles(mart))

    if isinstance(answer, Refutation):
        msg = f"metric {metric.name!r} on mart {mart.name!r}: {answer.render()}"
        return [MetricFilterInvalid(msg, source_path=path)]

    return []


# ....................... #


def _has_no_measure(metric: MetricIR) -> bool:
    """Whether this metric has nothing of its own to aggregate.

    Two ways to arrive there and the window is meaningless under both: a
    :data:`~bloomery.ir.COMPUTED` metric is recomputed from components and
    never emits a measure, and a metric with no ``agg:``/``expr:`` has no
    aggregation to emit one from. The second reached the emitter before this,
    failing there as an `UnsupportedByTarget` in MetricFlow's vocabulary rather
    than here in the spec's — the stage argument D9 already makes for filters.
    """

    return metric.additivity in COMPUTED or (metric.agg is None and metric.expr is None)


# ....................... #


def _check_shape(metric: MetricIR, path: str) -> list[GuardrailError]:
    """The metric's own declaration, read against itself (S-0050/D-5–S-0050/D-7)."""

    violations: list[GuardrailError] = []

    if metric.cumulative is not None and metric.derived is not None:
        msg = (
            f"metric {metric.name!r} declares both derived: and cumulative:. A derived "
            "metric has no measure of its own and a cumulative window accumulates one, "
            "so the two name mutually exclusive shapes (S-0050/D-7). Fix: accumulate a "
            "simple metric, then derive from *it*"
        )
        violations.append(InvalidMetricShape(msg, source_path=path))

    if metric.derived is not None and (
        metric.ratio is not None or metric.agg is not None or metric.expr is not None
    ):
        # The emitter branches on `derived` first, so the other declaration is
        # not refused, not merged and not reported — it is dropped, and the
        # metric quietly means only half of what it says.
        also = sorted(
            name
            for name, present in (
                ("ratio:", metric.ratio is not None),
                ("agg:", metric.agg is not None),
                ("expr:", metric.expr is not None),
            )
            if present
        )
        msg = (
            f"metric {metric.name!r} declares derived: and also {', '.join(also)}. A metric "
            "has one shape: the emitter lowers the derived expression and silently discards "
            "the rest, so the metric would mean less than it says (S-0050/D-1). Fix: keep "
            "the derivation, or drop it and keep the measure"
        )
        violations.append(InvalidMetricShape(msg, source_path=path))

    if (
        metric.derived is None
        and (metric.ratio is not None or metric.additivity is Additivity.RATIO)
        and (metric.agg is not None or metric.expr is not None)
    ):
        # The same silence as `derived:` above: the emitter lowers the ratio
        # from its operands and drops these, but `MetricIR.agg` keeps them, and
        # a reader that skips the shape acts on them (#448 had to exclude
        # ratios by hand). Either half of a ratio triggers it, so a metric
        # missing the other half hears both refusals in one run, not this one
        # after fixing that. The keys are the merged ones: a template that
        # supplies them is refused too. Not for a `derived:` metric, which
        # the arm above already refuses for the same keys.
        extra = ", ".join(
            name
            for name, present in (
                ("agg:", metric.agg is not None),
                ("expr:", metric.expr is not None),
            )
            if present
        )
        msg = (
            f"metric {metric.name!r} is a ratio and also declares {extra}. A ratio is its "
            "numerator and denominator, recomputed at query time, and has no measure of its "
            "own to aggregate, so the emitter ignores these and the metric would say more "
            "than it means (S-0053/D-13). Fix: delete them, or stop using a template that "
            "supplies them; the operands carry the aggregation"
        )
        violations.append(InvalidMetricShape(msg, source_path=path))

    if metric.derived is not None and metric.additivity is not Additivity.NON_ADDITIVE:
        msg = (
            f"metric {metric.name!r} is derived: but declares additivity "
            f"{metric.additivity.value!r}. A derived metric has no measure to aggregate — "
            "it is recomputed from its inputs at query time, which is what non_additive "
            "means (S-0028/D-5). Fix: additivity: non_additive"
        )
        violations.append(InvalidMetricShape(msg, source_path=path))

    if metric.derived is None and (metric.ratio is not None) is not (
        metric.additivity is Additivity.RATIO
    ):
        # The two halves of one declaration, refused together rather than
        # separately: `ratio:` says what the operands are and `additivity:
        # ratio` says the quotient is never stored, and a metric carrying one
        # without the other means half of what it says. Before S-0053 minted
        # the member there was only one spelling — `non_additive` plus a
        # `ratio:` block — so this refuses specs that compiled yesterday, which
        # §7 licenses and CHANGELOG's migration note names
        # (logs/T-0023.md, D-145).
        #
        # Skipped for a `derived:` metric: the arm above already tells it to
        # declare `non_additive`, and two messages for one mistake is worse
        # than one.
        msg = (
            (
                f"metric {metric.name!r} declares ratio: but additivity "
                f"{metric.additivity.value!r}. A ratio is stored as its operands and never "
                "as the materialized quotient — SUM(num)/SUM(den) and AVG(ratio) differ, "
                "and the second is what a numeric-looking column invites (S-0053/D-2). "
                "Fix: additivity: ratio"
            )
            if metric.ratio is not None
            else (
                f"metric {metric.name!r} declares additivity: ratio but no ratio: block, so "
                "nothing names the numerator and denominator it is recomputed from at query "
                "time (S-0053/D-2). Fix: ratio: {numerator, denominator} naming its "
                "additive components, or a different additivity"
            )
        )
        violations.append(InvalidMetricShape(msg, source_path=path))

    if metric.cumulative is not None and metric.additivity is Additivity.SEMI_ADDITIVE:
        # Measured, not deduced: on the `period_over_period` fixture this
        # combination reported 2707 on a day whose revenue was 100 and whose
        # month totalled 257. A semi-additive metric declares that it may not be
        # summed along its `over` dimension — which the emitter resolves to a
        # date role, always — and a cumulative window accumulates along exactly
        # that dimension. MetricFlow lowers both: the `last`/`first` rule joins
        # the measure to its own MAX/MIN over the date, and the accumulation
        # then sums the fanned-out rows.
        msg = (
            f"metric {metric.name!r} is semi_additive over "
            f"{metric.semi_additive.over.qualified!r} and also declares cumulative:. "
            if metric.semi_additive is not None
            else f"metric {metric.name!r} is semi_additive and also declares cumulative:. "
        ) + (
            "A semi-additive metric may not be summed along its over: dimension, and that "
            "dimension is a date role; a cumulative window accumulates along it. Both "
            "lower, and the product is a number with no meaning — the rule's self-join "
            "fans the measure out and the window then sums the copies (S-0050/D-6). "
            "Fix: drop one of the two — accumulate an additive metric, or keep the "
            "point-in-time rule and read the series at its own grain"
        )
        violations.append(InvalidMetricShape(msg, source_path=path))

    if metric.cumulative is not None and _has_no_measure(metric):
        because = (
            f"is {metric.additivity.value}"
            if metric.additivity in COMPUTED
            else "declares neither agg: nor expr:"
        )
        msg = (
            f"metric {metric.name!r} is cumulative: but {because}, so it has no measure to "
            "accumulate. The additivity describes the measure and the window describes how "
            "it accumulates (S-0050/D-6). Fix: declare the aggregation this accumulates — "
            "agg:/expr: with an additive or semi_additive additivity"
        )
        violations.append(InvalidMetricShape(msg, source_path=path))

    if metric.filter and metric.additivity in COMPUTED:
        # Every shape of computed metric, not just `derived:`. A ratio has the
        # same hole and had it silently: the RATIO lowering carries no filter,
        # so a metric declared as a restricted average returned the unrestricted
        # one. `COMPUTED` is the right predicate because it is exactly the class
        # that never emits a measure — ratio, derived, and the
        # expression-over-components form alike.
        msg = (
            f"metric {metric.name!r} is {metric.additivity.value} and carries filter:. A "
            f"{metric.additivity.value} metric is never a measure — it is recomputed from "
            "its components at query time — so a filter here restricts those components "
            "rather than the metric it is written on: a post-aggregate filter, which "
            "bloomery does not express (S-0050/what-is-deliberately-absent). Fix: filter the components and "
            "decompose from the filtered ones"
        )
        violations.append(InvalidMetricShape(msg, source_path=path))

    violations.extend(_check_aliases(metric, path))

    return violations


# ....................... #


def _check_aliases(metric: MetricIR, path: str) -> list[GuardrailError]:
    """A derived expression references exactly its declared aliases.

    Both directions are refused. An **unknown** alias is a manifest MetricFlow
    would reject or, worse, resolve against something else. An **unused** one
    is an input computed and discarded: the offset join runs, the column is
    never read, and the author meant something they did not write.
    """

    if metric.derived is None:
        return []

    declared = {input_.alias for input_ in metric.derived.inputs}
    referenced = {column.name for column in metric.derived.expr.ast().find_all(exp.Column)}
    violations: list[GuardrailError] = []

    if unknown := sorted(referenced - declared):
        msg = (
            f"derived metric {metric.name!r} references {unknown} in its expr, which its "
            f"inputs: do not declare; declared: {sorted(declared)}. Fix: add the input, or "
            "correct the alias"
        )
        violations.append(InvalidMetricShape(msg, source_path=path))

    if unused := sorted(declared - referenced):
        msg = (
            f"derived metric {metric.name!r} declares inputs {unused} its expr never "
            "references — each one is a metric read and discarded. Fix: remove the input, "
            "or reference it"
        )
        violations.append(InvalidMetricShape(msg, source_path=path))

    return violations


# ....................... #


#: Which refusal class each of R019's two legs reaches an author as. Kept as a
#: table rather than as a branch, for the reason the denomination consequences
#: are one: a reason added to the rule and not here would take its neighbour's
#: class, and an author would be told to fix the question they did not get
#: wrong (S-0077/operand-restrictions-must-agree-whether-or-not-zero-is-invol).
_RATIO_ROW_REFUSALS: Final[dict[str, type[GuardrailError]]] = {
    RatioRowsRefusal.UNDECLARED_ROWS.value: UndeclaredRatioRows,
    RatioRowsRefusal.OPERANDS_DISAGREE.value: RatioOperandsDisagree,
}


def _check_ratio_rows(metric: MetricIR, draft: ProjectIR, path: str) -> list[GuardrailError]:
    """R019 over one metric: which rows this ratio is about (S-0077/the-refusal-is-the-product).

    The proof decides and this reports, which is the shape S-0076's zone
    guard took and R009's denomination check before it: an accepted ratio rests
    on the rule rather than on a guardrail staying quiet.

    Asked of every ratio rather than of the ones a mart carries, unlike the
    filter checks above. A ratio that no mart lists is still a metric an author
    can request through the planner, and the row question is about the metric's
    own declaration rather than about where it is stored.
    """

    if metric.ratio is None:
        return []

    # An operand that names no metric is a different refusal with a message
    # written for it (R012), and asking R019 about a ratio half of which does
    # not exist would mean two rules claiming one defect. It is also
    # `prove_ratio_rows`' caller contract, which raises rather than prove over
    # a missing half. Since S-0022/D-9 no compile reaches it: the reference
    # stage refuses an unknown operand, and a ratio over an unreachable one is
    # unreachable itself, so it is not in `draft.metrics`.
    declared = {one.name for one in draft.metrics}

    if not {metric.ratio.numerator, metric.ratio.denominator} <= declared:  # pragma: no cover
        return []

    answer = prove_ratio_rows(metric, draft)

    if not isinstance(answer, Refutation):
        return []

    (obligation,) = answer.obligations

    return [
        _RATIO_ROW_REFUSALS[answer.reason](
            f"{obligation.found} (S-0077 R019) — required: {obligation.required}. "
            f"Fix: {answer.remediation}",
            source_path=path,
        )
    ]


# ....................... #


def check_metrics(
    draft: ProjectIR, *, entities: tuple[EntityIR, ...] | None = None
) -> list[GuardrailError]:
    """Every metric-shape, metric-filter and semi-additive ``over:`` violation
    across the draft.

    Filters and ``over:`` are checked against **every** mart listing the
    metric among its measures, rather than against the one that will own it:
    ownership is the cheapest-mart rule of S-0027/D-8, which lives in the
    lowering package a layer above this one, and checking every candidate is a
    superset of what correctness needs (S-0050/D-9, S-0023/D-13). A metric no
    mart lists carries nothing checkable against a mart and none is claimed.

    ``entities`` is the view a filter's nullability is read in, the composed one
    when the project imports (S-0050/D-17): a local mart may be built on an
    imported base. The draft's own entities otherwise.
    """

    violations: list[GuardrailError] = []
    resolved = draft.entities if entities is None else entities

    for metric in draft.metrics:
        path = f"metrics: metrics.{metric.name}"
        violations.extend(_check_shape(metric, path))
        violations.extend(_check_ratio_rows(metric, draft, path))

        for mart in draft.marts:
            if metric.name not in mart.measures:
                continue
            violations.extend(_check_over(metric, mart, path))
            violations.extend(_check_measure_columns(metric, mart, path, draft))
            for clause in metric.filter:
                violations.extend(_check_filter(metric, clause, mart, path, resolved))

    return violations
