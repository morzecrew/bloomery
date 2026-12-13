"""Filter rendering (S-0030/filters-the-highest-risk-surface–S-0030/row-policy, S-0030/D-8–S-0030/D-9; per-clause form per
S-0032/rendering-amends-rfc-0013-5-6-r6) — the highest-risk surface of the MetricFlow pivot:
``where_constraints`` are Jinja-templated strings, i.e. string construction
on the query path. Non-negotiable rules, all enforced here and fuzz-tested
(merge-blocking):

1. values are **never** interpolated raw — every literal goes through the
   typed renderer below, validated against the mart column's declared
   :class:`~bloomery.typing.LogicalType` (``FilterTypeMismatch`` on
   contradiction, never a cast);
2. the dimension name inside ``{{ Dimension('…') }}`` comes only from a
   validated :class:`~bloomery.planner.names.ResolvedDimension` via
   :mod:`bloomery.planner.names` — never from user input;
3. string literals double single quotes, refuse NUL, and neutralize Jinja
   delimiters character-by-character (``{`` → ``{{ "{" }}``) so template
   syntax inside a *value* survives as an inert SQL literal;
4. ``like``/``ilike`` operands are SQL ``LIKE`` **patterns** (S-0032
   decision 13): caller-owned wildcards with a fixed ``ESCAPE '\\'`` clause;
   the renderer adds nothing beyond injection safety — no auto-wrapping, no
   wildcard escaping (callers write ``\\%``/``\\_``/``\\\\`` themselves);
5. numbers render through ``int``/``Decimal`` repr (floats never survive
   request construction — S-0032/D-5); a ``str`` operand against a decimal
   dimension is the string carrier (S-0032/D-5): parsed as ``Decimal``
   here, non-finite refused as ``InvalidLiteral``, and **no SQL cast is
   ever emitted**; dates and timestamps are ISO-validated then
   re-serialized as typed literals (``DATE '…'``, ``TIMESTAMP '…'``), which
   are not casts: quoted text is a ``varchar`` on Trino, which refuses to
   compare it with a date (#351), where DuckDB and PostgreSQL coerce it.

One ``where_constraints`` entry is emitted per :class:`Clause` (S-0032
D11): an :class:`AnyOf` group renders as a parenthesized ``OR``-join —
always parenthesized, because ``policy AND a OR b`` leaks every row
matching ``b``. ``ilike`` lowers portably as ``LOWER(x) LIKE
LOWER(pattern)``: DuckDB and Postgres have ``ILIKE`` but Trino does not,
and the neutral lowering keeps one rendering per clause across all three
dialects. This is a **portability choice**, not a claim of perfect
equivalence: ``LOWER``/``LOWER`` and a native ``ILIKE`` can diverge on
locale-dependent Unicode case folding (Turkish dotted ``İ``, German ``ß``);
for ASCII data — the overwhelming BI case — they agree, and one rendering
across all dialects beats per-dialect divergence (the ``\\`` escape
character is caseless either way).

The row policy is rendered through this exact pipeline and **prepended** to
the user filters (S-0030/D-9), via ``RowPolicy.as_clause()``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING
from uuid import UUID

from sqlglot import TokenType
from sqlglot.dialects.dialect import Dialect

from bloomery.errors import (
    FilterTypeMismatch,
    InvalidLiteral,
    InvalidRequest,
    PlannerError,
)
from bloomery.planner.names import group_by_name
from bloomery.planner.request import COMPARISON_OPS, AnyOf, Op, clause_predicates
from bloomery.typing import (
    BoolType,
    DateType,
    DecimalType,
    IntType,
    StringType,
    TimestampType,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from bloomery.ir import MartIR
    from bloomery.planner.names import ResolvedDimension
    from bloomery.planner.policy import RowPolicy
    from bloomery.planner.request import Clause, Predicate, Scalar
    from bloomery.typing import LogicalType

# ----------------------- #

__all__ = [
    "PARAMSTYLES",
    "Binds",
    "to_where",
]

#: PEP 249's five placeholder styles; the caller names its driver's
#: (S-0097/D-1).
PARAMSTYLES = frozenset({"qmark", "numeric", "named", "format", "pyformat"})

#: The bare word a bound value travels through MetricFlow as: no spec
#: identifier can spell it, since none starts with an underscore (S-0097/D-5).
#: A metric's filter value can, so a marker counts only as an unquoted token.
_MARKER = re.compile(r"__bloomery_bind_([0-9]+)__")


@dataclass(slots=True)
class Binds:
    """The request values bound in place of literals, each behind a marker
    (S-0097/D-3, D-5).

    MetricFlow builds every where-filter with an empty bind set, so the values
    cannot ride its mechanism: they travel as markers, and :meth:`spelled`
    turns the rendered SQL's markers into the caller's placeholders, reading
    the SQL with ``dialect``'s tokenizer so a quoted literal stays text. It is
    the planner dialect, whose MetricFlow renderer wrote the SQL; each of the
    three ``sql_client_for_dialect`` wires has SQLGlot's name.
    """

    dialect: str
    values: list[Scalar] = field(default_factory=list)

    def marker(self, value: Scalar) -> str:
        self.values.append(value)
        return f"__bloomery_bind_{len(self.values)}__"

    def spelled(self, sql: str, paramstyle: str) -> tuple[str, tuple[tuple[str, Scalar], ...]]:
        """``sql`` with each marker as a placeholder in ``paramstyle``, and the
        params in placeholder order, named ``p1``, ``p2``, … by occurrence: a
        filter MetricFlow repeats in two subqueries is two placeholders
        (S-0097/D-2). Under ``format`` and ``pyformat`` every ``%`` already in
        the text is doubled first, because the driver reads every one."""

        def text(piece: str) -> str:
            return piece.replace("%", "%%") if paramstyle in {"format", "pyformat"} else piece

        params: list[tuple[str, Scalar]] = []
        pieces: list[str] = []
        start = 0

        for token in Dialect.get_or_raise(self.dialect).tokenize(sql):
            marker = _MARKER.fullmatch(token.text) if token.token_type is TokenType.VAR else None
            if marker is None:
                continue
            name = f"p{len(params) + 1}"
            params.append((name, self.values[int(marker.group(1)) - 1]))
            spellings = {
                "qmark": "?",
                "numeric": f":{len(params)}",
                "named": f":{name}",
                "format": "%s",
                "pyformat": f"%({name})s",
            }
            pieces += [text(sql[start : token.start]), spellings[paramstyle]]
            start = token.end + 1

        return "".join([*pieces, text(sql[start:])]), tuple(params)


#: Jinja delimiter neutralization (rule 3): emitted through Jinja string
#: literals, each brace renders back to itself *after* templating — so a
#: value containing ``{{ Dimension('x') }}`` reaches the SQL as exactly that
#: text inside a string literal, never as an evaluated template.
_BRACES = {"{": '{{ "{" }}', "}": '{{ "}" }}'}

_COMPARISONS = {
    Op.EQ: "=",
    Op.NE: "<>",
    Op.GT: ">",
    Op.GTE: ">=",
    Op.LT: "<",
    Op.LTE: "<=",
}


def _mismatch(
    dimension: str, declared: LogicalType, value: Scalar, want: str
) -> FilterTypeMismatch:
    msg = (
        f"filter value {value!r} does not fit dimension {dimension!r} "
        f"({type(declared).__name__}): expected {want} — values are never cast "
        "(S-0030/D-8)"
    )
    return FilterTypeMismatch(msg)


# ....................... #


def _quoted(text: str, *, dimension: str, template: bool = True) -> str:
    """``text`` as a quoted literal. ``template`` neutralizes Jinja braces,
    which only MetricFlow's where-filter template reads: SQL the planner writes
    itself is never rendered as one, so there a brace is a brace (S-0100/D-11)."""

    if "\x00" in text:
        msg = f"filter value for {dimension!r} contains a NUL byte — refused"
        raise InvalidRequest(msg)

    escaped = text.replace("'", "''")
    if not template:
        return f"'{escaped}'"
    neutral = "".join(_BRACES.get(char, char) for char in escaped)
    return f"'{neutral}'"


# ....................... #


def _decimal_carrier(value: str, declared: LogicalType, *, dimension: str) -> Decimal:
    """The string carrier (S-0032/D-5): an exact decimal bound JSON numbers
    cannot express, parsed here — never cast in SQL. Non-finite forms
    (``NaN``/``Infinity``/``-Infinity``) are ``InvalidLiteral``: ``lt
    'NaN'`` fails open on Postgres and matches every row."""

    try:
        parsed = Decimal(value)
    except InvalidOperation as error:
        raise _mismatch(dimension, declared, value, "a decimal number") from error

    if not parsed.is_finite():
        msg = (
            f"filter value {value!r} for dimension {dimension!r} is non-finite — "
            "NaN/Infinity comparisons fail open, refused (S-0032/D-5)"
        )
        raise InvalidLiteral(msg)

    return parsed


# ....................... #


def _typed(value: Scalar, declared: LogicalType, *, dimension: str) -> Scalar:
    """One filter value as the Python value of its dimension's type (rules 1, 3,
    5): the checks every literal passes, inline or bound (S-0097/D-4).
    Exhaustive over the closed ``LogicalType`` set; ``variant`` columns cannot
    be filtered."""

    match declared:
        case StringType():
            if isinstance(value, UUID):
                value = str(value)
            if not isinstance(value, str):
                raise _mismatch(dimension, declared, value, "a string")
            if "\x00" in value:
                msg = f"filter value for {dimension!r} contains a NUL byte — refused"
                raise InvalidRequest(msg)
            return value
        case BoolType():
            if not isinstance(value, bool):
                raise _mismatch(dimension, declared, value, "a bool")
            return value
        case IntType():
            if isinstance(value, bool) or not isinstance(value, int):
                raise _mismatch(dimension, declared, value, "an int")
            return value
        case DecimalType():
            if isinstance(value, str):
                return _decimal_carrier(value, declared, dimension=dimension)
            if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
                raise _mismatch(dimension, declared, value, "an int, Decimal, or carrier string")
            if isinstance(value, Decimal) and not value.is_finite():
                msg = (
                    f"filter value {value!r} for dimension {dimension!r} is non-finite — "
                    "NaN/Infinity comparisons fail open, refused (S-0032/D-5)"
                )
                raise InvalidLiteral(msg)
            return value
        case DateType():
            if isinstance(value, datetime):
                raise _mismatch(dimension, declared, value, "an ISO date")
            if isinstance(value, date):
                return value
            if not isinstance(value, str):
                raise _mismatch(dimension, declared, value, "an ISO date string")
            try:
                return date.fromisoformat(value)
            except ValueError as error:
                raise _mismatch(dimension, declared, value, "an ISO date string") from error
        case TimestampType():
            if isinstance(value, str):
                try:
                    value = datetime.fromisoformat(value)
                except ValueError as error:
                    raise _mismatch(
                        dimension, declared, value, "an ISO timestamp string"
                    ) from error
            if not isinstance(value, datetime):
                raise _mismatch(dimension, declared, value, "an ISO timestamp string")
            if value.tzinfo is None:
                return value
            # A timestamp dimension is the UTC wall clock (S-0045): a zoned
            # value is its instant there, never a `timestamptz` the engine reads
            # in its session zone, nor text whose offset the engine drops.
            try:
                return value.astimezone(UTC).replace(tzinfo=None)
            except OverflowError as error:
                raise _mismatch(
                    dimension, declared, value, "a timestamp in years 1 to 9999 in UTC"
                ) from error
        case _:
            msg = (
                f"dimension {dimension!r} has type {type(declared).__name__}, which "
                "cannot be filtered (S-0030/D-8)"
            )
            raise FilterTypeMismatch(msg)


# ....................... #


def _literal(value: Scalar, declared: LogicalType, *, dimension: str, template: bool = True) -> str:
    """One typed SQL literal, from :func:`_typed`'s value."""

    typed = _typed(value, declared, dimension=dimension)

    match typed:
        case bool():
            return "TRUE" if typed else "FALSE"
        case str():
            return _quoted(typed, dimension=dimension, template=template)
        case datetime():
            return f"TIMESTAMP '{typed.isoformat(sep=' ')}'"
        case date():
            return f"DATE '{typed.isoformat()}'"
        case _:
            return str(typed)


# ....................... #


def _pattern_literal(
    value: Scalar, declared: LogicalType, *, dimension: str, template: bool = True
) -> str:
    """One ``like``/``ilike`` pattern (rule 4): the caller-owned pattern as a
    quoted literal with the fixed ``ESCAPE`` clause appended by the caller —
    nothing escaped here beyond injection safety (quote doubling, NUL,
    Jinja neutralization)."""

    if not isinstance(declared, StringType) or not isinstance(value, str):
        raise _mismatch(dimension, declared, value, "a string dimension and pattern")

    return _quoted(value, dimension=dimension, template=template)


# ....................... #


def _column_type(mart: MartIR, column: str) -> LogicalType:
    for mart_column in mart.columns:
        if mart_column.name == column:
            return mart_column.type

    raise PlannerError(  # pragma: no cover — coverage resolution guarantees it
        f"resolved dimension {column!r} is not a column of mart {mart.name!r}"
    )


# ....................... #


def _predicate(
    predicate: Predicate,
    resolved: ResolvedDimension,
    *,
    mart: MartIR,
    entity: str,
    binds: Binds | None = None,
    reference_of: Callable[[ResolvedDimension], str] | None = None,
) -> str:
    """One rendered predicate: a ``{{ Dimension('<validated dunder>') }}``
    reference plus typed literals — nothing else ever enters the template
    (rule 2).

    ``reference_of`` renders the column reference instead, for a predicate
    the planner applies in SQL of its own rather than in MetricFlow's
    template; the literals and binds are the same (S-0100/D-11)."""
    template = reference_of is None
    reference = (
        f"{{{{ Dimension('{group_by_name(resolved, entity=entity)}') }}}}"
        if reference_of is None
        else reference_of(resolved)
    )
    declared = _column_type(mart, resolved.name)
    dimension = resolved.name
    op = predicate.op
    values = predicate.values

    def literal(value: Scalar) -> str:
        # Bound, the value is the typed one the literal would have spelled,
        # checked by the same rules (S-0097/D-4).
        if binds is None:
            return _literal(value, declared, dimension=dimension, template=template)
        return binds.marker(_typed(value, declared, dimension=dimension))

    if op in COMPARISON_OPS:
        return f"{reference} {_COMPARISONS[op]} {literal(values[0])}"

    if op in (Op.IN, Op.NOT_IN):
        rendered = ", ".join(literal(v) for v in values)
        keyword = "IN" if op is Op.IN else "NOT IN"
        return f"{reference} {keyword} ({rendered})"

    if op in (Op.LIKE, Op.ILIKE):
        subject = reference if op is Op.LIKE else f"LOWER({reference})"
        matches: list[str] = []
        for value in values:
            pattern = _pattern_literal(value, declared, dimension=dimension, template=template)
            if binds is not None:
                # The whole pattern binds; `ESCAPE '\\'` stays text (S-0097/D-3).
                pattern = binds.marker(_typed(value, declared, dimension=dimension))
            pattern = pattern if op is Op.LIKE else f"LOWER({pattern})"
            matches.append(f"{subject} LIKE {pattern} ESCAPE '\\'")
        if len(matches) == 1:
            return matches[0]
        return f"({' OR '.join(matches)})"  # multi-pattern OR semantics (S-0032/types-replaces-rfc-0011-d2-s-filterexpr-orderspec)

    if op is Op.IS_NULL:
        keyword = "IS NULL" if values[0] else "IS NOT NULL"
        return f"{reference} {keyword}"

    msg = f"unknown filter operator {op!r}"  # pragma: no cover — request validation
    raise InvalidRequest(msg)  # pragma: no cover


# ....................... #


def _clause(
    clause: Clause,
    resolutions: tuple[ResolvedDimension, ...],
    *,
    mart: MartIR,
    entity: str,
    binds: Binds | None = None,
    reference_of: Callable[[ResolvedDimension], str] | None = None,
) -> str:
    """One rendered where-constraint per clause (S-0032/D-11): an ``AnyOf``
    group is a parenthesized ``OR``-join — **always** parenthesized, since
    the constraints are ANDed and ``policy AND a OR b`` leaks every row
    matching ``b``."""
    predicates = clause_predicates(clause)
    rendered = tuple(
        _predicate(
            predicate, resolved, mart=mart, entity=entity, binds=binds, reference_of=reference_of
        )
        for predicate, resolved in zip(predicates, resolutions, strict=True)
    )

    if isinstance(clause, AnyOf):
        return f"({' OR '.join(rendered)})"

    return rendered[0]  # a bare Predicate clause renders unwrapped


# ....................... #


def to_where(
    filters: tuple[Clause, ...],
    filter_dimensions: tuple[tuple[ResolvedDimension, ...], ...],
    *,
    mart: MartIR,
    entity: str,
    policy: RowPolicy | None = None,
    policy_dimension: ResolvedDimension | None = None,
    binds: Binds | None = None,
) -> tuple[str, ...]:
    """Every where-constraint for the MetricFlow request — one entry per
    clause (S-0032/D-11), policy **first** (S-0030/D-9 — the policy is
    always prepended to user filters).

    ``filter_dimensions`` pairs positionally with ``filters`` — one inner
    tuple of resolutions per clause, pairing with that clause's predicates —
    both come from :func:`bloomery.planner.coverage.resolve_request`.
    """
    constraints: list[str] = []

    if policy is not None:
        if policy_dimension is None:  # pragma: no cover — the planner resolves it
            msg = "a row policy requires its resolved dimension"
            raise PlannerError(msg)
        constraints.append(
            _predicate(policy.as_clause(), policy_dimension, mart=mart, entity=entity, binds=binds)
        )

    constraints.extend(
        _clause(clause, resolutions, mart=mart, entity=entity, binds=binds)
        for clause, resolutions in zip(filters, filter_dimensions, strict=True)
    )

    return tuple(constraints)
