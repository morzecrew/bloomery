"""The metric-shape guard (S-0050/D-5–S-0050/D-9): the refusals the four time- and
filter-shaped metric forms need, and the one thing that used to be refused and
is now lowered.

Every case is the `period_over_period` fixture plus one metric, so what fails
is the metric under test and nothing around it — the same discipline the
`cumulative:` refusal these replace was pinned with.
"""

from __future__ import annotations

import pytest

from bloomery import build_project_ir, load_catalog, load_project
from bloomery.errors import (
    GuardrailError,
    InvalidMetricShape,
    MartMissingTimeDimension,
    MetricFilterInvalid,
    NonAdditiveWithoutComponents,
)
from bloomery.ir import ProjectIR
from bloomery.guardrails.additivity import _REMEDIES, _UNKNOWN_REMEDY
from support.compiling import FIXTURES, fixture_sources, load_fixture, spec_fixture_names
from support.steps import registry_for

pytestmark = pytest.mark.unit

FIXTURE = "period_over_period"

_MEASURES = "measures: [booked_since_march, large_recent_revenue, paid_revenue, revenue, revenue_mtd, revenue_trailing_7d]"


def compile_with(metric_yaml: str, *, served: str = "") -> ProjectIR:
    """The fixture with one more metric, optionally served by its mart.

    ``served`` matters: a filter is checked against the marts that list the
    metric among their measures (S-0050/D-9), so a filter case that leaves it
    unlisted is testing nothing.
    """

    _project, catalog = load_fixture(FIXTURE)
    sources = dict(fixture_sources(FIXTURE))
    sources["metrics"] = sources["metrics"] + metric_yaml
    if served:
        assert _MEASURES in sources["marts"]
        sources["marts"] = sources["marts"].replace(_MEASURES, _MEASURES[:-1] + f", {served}]")
    return build_project_ir(load_project(sources), catalog)


def violations(metric_yaml: str, *, served: str = "") -> tuple[GuardrailError, ...]:
    with pytest.raises(GuardrailError) as excinfo:
        compile_with(metric_yaml, served=served)
    return excinfo.value.collected


def one_violation(metric_yaml: str, *, served: str = "") -> GuardrailError:
    (leaf,) = violations(metric_yaml, served=served)
    return leaf


# ....................... #
# The ceiling actually lifted (S-0050/D-5)


def test_a_cumulative_metric_compiles_where_it_used_to_be_refused() -> None:
    """`cumulative:` parse-validated and no stage lowered it, so the guardrail
    stage refused every metric carrying one (S-0019/D-10). It lowers now, and
    the fixture's two forms reach the IR."""
    ir = build_project_ir(*load_fixture(FIXTURE))
    by_name = {metric.name: metric for metric in ir.metrics}

    assert by_name["revenue_mtd"].cumulative is not None
    assert by_name["revenue_mtd"].cumulative.grain_to_date == "month"
    assert by_name["revenue_trailing_7d"].cumulative is not None
    assert by_name["revenue_trailing_7d"].cumulative.window is not None


def test_a_derived_metric_satisfies_the_additivity_guard() -> None:
    """A derived metric is non-additive with no ratio, which is the shape
    `NonAdditiveWithoutComponents` exists to refuse — the `derived:` block is
    the decomposition that answers it (S-0023/additivity, S-0050/D-1)."""
    ir = build_project_ir(*load_fixture(FIXTURE))
    yoy = next(metric for metric in ir.metrics if metric.name == "revenue_yoy")

    assert yoy.ratio is None
    assert yoy.derived is not None


def test_a_non_additive_metric_with_neither_still_fails() -> None:
    """The guard is widened, not removed."""
    leaf = one_violation("  hollow:\n    additivity: non_additive\n")

    assert isinstance(leaf, NonAdditiveWithoutComponents)
    assert "'hollow'" in str(leaf)
    assert "derived: block" in str(leaf)


# ....................... #
# Incoherent declarations (S-0050/D-6, S-0050/D-7)


def test_derived_and_cumulative_together_are_refused() -> None:
    """Two leaves, not one: the combination is refused *and* so is accumulating
    a metric with no measure. Both are true of this spelling, and S-0023/D-2
    batches rather than stopping at the first."""
    leaves = violations(
        "  both:\n"
        "    additivity: non_additive\n"
        "    cumulative: {grain_to_date: month}\n"
        "    derived:\n"
        '      expr: "a"\n'
        "      inputs: {a: {metric: revenue}}\n"
    )

    assert [type(leaf) for leaf in leaves] == [InvalidMetricShape, InvalidMetricShape]
    assert any("mutually exclusive shapes" in str(leaf) for leaf in leaves)
    assert {leaf.source_path for leaf in leaves} == {"metrics: metrics.both"}


def test_a_derived_metric_declared_additive_is_refused() -> None:
    """It has no measure to aggregate; declaring one would send the emitter
    looking for an `agg:` that cannot exist."""
    leaf = one_violation(
        "  wrong:\n"
        "    additivity: additive\n"
        "    derived:\n"
        '      expr: "a"\n'
        "      inputs: {a: {metric: revenue}}\n"
    )

    assert isinstance(leaf, InvalidMetricShape)
    assert "no measure to aggregate" in str(leaf)


def test_a_semi_additive_cumulative_metric_is_refused() -> None:
    """Both constructs lower, and their product is meaningless.

    Measured before it was refused: on this fixture the combination reported
    **2707** on a day whose revenue was 100, in a month totalling 257. A
    semi-additive metric declares that it may not be summed along its `over`
    dimension — always a date role — and a cumulative window accumulates along
    exactly that one, so the rule's self-join fans the measure out and the
    window sums the copies. A number with no reading is the failure class this
    compiler exists to refuse, and it compiled, emitted and planned.
    """
    leaf = one_violation(
        "  balance_mtd:\n"
        "    grain: sale\n"
        "    additivity: semi_additive\n"
        "    agg: sum\n"
        '    expr: "amount"\n'
        "    semi_additive: {over: sold_at, rule: last}\n"
        "    cumulative: {grain_to_date: month}\n",
        served="balance_mtd",
    )

    assert isinstance(leaf, InvalidMetricShape)
    assert "'sold_at'" in str(leaf)
    assert "fans the measure out" in str(leaf)


# ....................... #
# A semi-additive metric's over: names a date role's source column (S-0023/D-13)


def _balance(over: str) -> str:
    return (
        "  balance:\n"
        "    grain: sale\n"
        "    additivity: semi_additive\n"
        "    agg: sum\n"
        '    expr: "amount"\n'
        f"    semi_additive: {{over: {over}, rule: last}}\n"
    )


@pytest.mark.parametrize(
    "over",
    [
        # The bucket the `sold` role produces, not the column it buckets: the
        # spelling a reader of the mart's columns reaches for.
        "sold_day",
        # Not a date at all.
        "channel",
    ],
)
def test_an_over_naming_no_date_role_source_column_is_refused(over: str) -> None:
    leaf = one_violation(_balance(over), served="balance")

    assert isinstance(leaf, MartMissingTimeDimension)
    assert leaf.source_path == "metrics: metrics.balance"
    assert f"'balance' is semi_additive over {over!r}" in str(leaf)
    assert "mart 'sales'" in str(leaf)
    assert "Fix:" in str(leaf)
    assert "['sold_at']" in str(leaf)  # the source columns it could have named


def test_every_mart_listing_the_metric_needs_the_date_role() -> None:
    """Every listing mart, not only the owner (S-0050/D-9's quantifier): the
    owner is the cheapest mart, so checking only it would let a `cost_hint`
    edit decide whether the spec is valid."""
    _project, catalog = load_fixture(FIXTURE)
    sources = dict(fixture_sources(FIXTURE))
    sources["metrics"] += _balance("sold_at")
    sources["marts"] = sources["marts"].replace(_MEASURES, _MEASURES[:-1] + ", balance]") + (
        "  sales_by_booking:\n"
        "    grain: sale\n"
        "    base: sale\n"
        "    flatten:\n"
        "      - {date: booked_at, role: booked}\n"
        "    measures: [balance]\n"
    )

    with pytest.raises(GuardrailError) as excinfo:
        build_project_ir(load_project(sources), catalog)
    (leaf,) = excinfo.value.collected

    assert isinstance(leaf, MartMissingTimeDimension)
    assert "mart 'sales_by_booking'" in str(leaf)
    assert "['booked_at']" in str(leaf)


def test_an_over_naming_the_date_role_source_column_compiles() -> None:
    ir = compile_with(_balance("sold_at"), served="balance")

    assert any(metric.name == "balance" for metric in ir.metrics)


# ....................... #
# A remediation prescribes a spec that compiles (S-0053/D-7)


def test_the_avg_remediation_prescribes_a_spec_that_compiles() -> None:
    """The guard's own advice, followed verbatim, must not land in a refusal.

    `_REMEDIES["avg"]` is what a `FalseAdditivityClaim` tells an author to
    write, and minting `RATIO` made the pairing it named — `non_additive` with
    a `ratio:` block — the thing the shape guard refuses. An author following
    the fix reached a second refusal, and no test in the tree could see it
    because remediation text is prose nothing executes.

    So execute it: build the spec the remedy describes and compile it.
    """
    assert "additivity: ratio with ratio:" in _REMEDIES["avg"]
    assert "non_additive" not in _REMEDIES["avg"]

    # Both operands unrestricted: R019 refuses a ratio of a filtered measure
    # over an unfiltered one as being about two row sets, and that is a
    # different piece of advice than the one under test here. The remedy names
    # "the additive components", and components of one quantity share a row set
    # by construction.
    compile_with(
        "  sale_count:\n"
        "    grain: sale\n"
        "    additivity: additive\n"
        "    agg: count\n"
        '    expr: "sale_id"\n'
        "  avg_sale_value:\n"
        "    requires_metrics: [revenue, sale_count]\n"
        "    additivity: ratio\n"
        "    ratio: {numerator: revenue, denominator: sale_count}\n"
    )


def test_the_count_distinct_remediation_prescribes_a_spec_that_compiles() -> None:
    """The same shape one member later (logs/T-0028.md).

    Before `distinct_count` was minted, `_REMEDIES["count_distinct"]` sent an
    author to `non_additive with a derived: block` — and a plain distinct
    count has no decomposition, so the advice named a spec nothing could
    write. It now names the word, and the word is executed here.
    """
    assert "additivity: distinct_count" in _REMEDIES["count_distinct"]
    assert "non_additive" not in _REMEDIES["count_distinct"]

    ir = compile_with(
        "  distinct_channels:\n"
        "    grain: sale\n"
        "    additivity: distinct_count\n"
        "    agg: count_distinct\n"
        '    expr: "channel"\n'
    )
    (metric,) = (m for m in ir.metrics if m.name == "distinct_channels")
    assert metric.additivity.value == "distinct_count"


def test_no_remediation_names_a_ratio_block_under_another_word() -> None:
    """The same defect, as the property rather than the one instance.

    Every string here is a `Fix:` an author is meant to be able to follow, and
    a `ratio:` block is legal under exactly one additivity now. A remedy naming
    the block must name that word with it — checked over the whole table, so a
    remedy added later cannot reintroduce the pairing quietly.
    """
    for label, text in (*_REMEDIES.items(), ("unknown", _UNKNOWN_REMEDY)):
        if "ratio: {" in text or "a ratio: block" in text:
            assert "additivity: ratio" in text, label
        before = text.split("non_additive")[0] if "non_additive" in text else text
        assert not before.endswith("additivity: ratio with a "), label
        # `non_additive` may still be prescribed — with a `derived:` block,
        # which stays legal under that word (S-0050/D-1).
        for fragment in text.split("non_additive")[1:]:
            assert "derived:" in fragment.split(".")[0], (label, fragment[:60])


# ....................... #
# The two halves of a ratio (S-0053/D-2, S-0053/D-7)


def test_a_ratio_block_under_another_additivity_is_refused() -> None:
    """The spelling every project used before the member existed.

    `non_additive` plus a `ratio:` block made the additivity a field the
    compiler read for one thing and the author wrote for another, and it is
    what the migration note names (logs/T-0023.md, D-145).
    """
    leaf = one_violation(
        "  aov:\n"
        "    additivity: non_additive\n"
        "    ratio: {numerator: revenue, denominator: revenue, includes_zero_denominator: true}\n"
    )

    assert isinstance(leaf, InvalidMetricShape)
    assert "'aov'" in str(leaf)
    assert "declares ratio: but additivity 'non_additive'" in str(leaf)
    assert "Fix: additivity: ratio" in str(leaf)


def test_additivity_ratio_without_a_ratio_block_is_refused() -> None:
    """The other half, which no spec could write before and every spec can now:
    the word without the operands names nothing to recompute from."""
    leaf = one_violation("  aov:\n    additivity: ratio\n")

    assert isinstance(leaf, InvalidMetricShape)
    assert "'aov'" in str(leaf)
    assert "no ratio: block" in str(leaf)
    assert "{numerator, denominator}" in str(leaf)


def test_a_cumulative_ratio_is_refused_even_carrying_an_aggregation() -> None:
    """`_has_no_measure` reads the class, and the class is the whole answer.

    Without an `agg:` the second clause — no aggregation at all — answers this
    too, so the case that distinguishes the two is a ratio written *with* one:
    what a narrower predicate would let through is a window accumulating a
    measure the metric never emits (logs/T-0023.md, D-149). S-0053/D-13 now
    refuses the pairing on its own as well, a second mistake with its own
    message, so the cumulative refusal is found among two.
    """
    leaves = violations(
        "  aov_mtd:\n"
        "    additivity: ratio\n"
        "    agg: sum\n"
        '    expr: "revenue"\n'
        "    ratio: {numerator: revenue, denominator: revenue, includes_zero_denominator: true}\n"
        "    cumulative: {grain_to_date: month}\n"
    )

    assert all(isinstance(leaf, InvalidMetricShape) for leaf in leaves)
    (cumulative,) = [leaf for leaf in leaves if "no measure to accumulate" in str(leaf)]
    assert "is ratio" in str(cumulative)
    assert any("is a ratio and also declares agg:, expr:." in str(leaf) for leaf in leaves)


def test_a_derived_metric_is_told_one_thing_and_not_two() -> None:
    """`derived:` with `additivity: ratio` is one mistake, so it earns one
    message — the derived arm's, which names the word to write. Reaching this
    through the ratio check as well would report a missing `ratio:` block on a
    metric that must not have one."""
    leaf = one_violation(
        "  yoy:\n"
        "    additivity: ratio\n"
        "    derived:\n"
        '      expr: "a - b"\n'
        "      inputs: {a: {metric: revenue}, b: {metric: revenue}}\n"
    )

    assert isinstance(leaf, InvalidMetricShape)
    assert "declares additivity 'ratio'" in str(leaf)
    assert "Fix: additivity: non_additive" in str(leaf)


@pytest.mark.parametrize(
    ("body", "because"),
    [
        (
            "    additivity: ratio\n"
            "    ratio: {numerator: revenue, denominator: revenue, includes_zero_denominator: true}\n",
            "is ratio",
        ),
        # The second way to have nothing to accumulate, and the one that used to
        # reach the emitter: an additive metric with no aggregation at all
        # failed there as an `UnsupportedByTarget` in MetricFlow's vocabulary.
        ("    additivity: additive\n", "declares neither agg: nor expr:"),
    ],
)
def test_a_cumulative_metric_with_no_measure_is_refused(body: str, because: str) -> None:
    """There is nothing to accumulate: the additivity describes the measure and
    the window describes how it accumulates (D6)."""
    leaf = one_violation("  hollow_mtd:\n" + body + "    cumulative: {grain_to_date: month}\n")

    assert isinstance(leaf, InvalidMetricShape)
    assert "no measure to accumulate" in str(leaf)
    assert because in str(leaf)


@pytest.mark.parametrize(
    ("shape", "additivity", "body"),
    [
        (
            "derived",
            "non_additive",
            "    derived:\n"
            '      expr: "a"\n'
            "      inputs: {a: {metric: revenue}}\n",
        ),
        # The ratio is the case the audit found: it had the same hole and had
        # it *silently* — the RATIO lowering carries no filter, so a metric
        # declared as a restricted average returned the unrestricted one. Its
        # word is its own since S-0053 minted the member, which is why the
        # additivity is parametrized rather than shared: one refusal reached
        # through both members of `COMPUTED` is what the predicate claims.
        ("ratio", "ratio", "    ratio: {numerator: revenue, denominator: revenue, includes_zero_denominator: true}\n"),
    ],
)
def test_a_filter_on_a_metric_with_no_measure_is_refused(
    shape: str, additivity: str, body: str
) -> None:
    """A computed metric is never a measure, so a filter written on it
    restricts its *components* rather than the metric it is written on — a
    post-aggregate filter, which S-0050/what-is-deliberately-absent keeps out of scope rather than
    approximating."""
    leaf = one_violation(
        f"  filtered_{shape}:\n"
        f"    additivity: {additivity}\n"
        + body
        + "    filter: [{dimension: status, op: eq, values: [paid]}]\n"
    )

    assert isinstance(leaf, InvalidMetricShape)
    assert "post-aggregate filter" in str(leaf)
    assert f"'filtered_{shape}'" in str(leaf)


@pytest.mark.parametrize(
    ("body", "also"),
    [
        ("    ratio: {numerator: revenue, denominator: revenue, includes_zero_denominator: true}\n", "ratio:"),
        ('    agg: sum\n    expr: "amount"\n', "agg:, expr:"),
    ],
)
def test_a_derived_metric_may_not_also_declare_another_shape(body: str, also: str) -> None:
    """The emitter branches on `derived` first, so a second declaration is not
    refused, not merged and not reported — it is dropped, and the metric quietly
    means only half of what it says."""
    leaf = one_violation(
        "  two_shapes:\n"
        "    additivity: non_additive\n"
        + body
        + "    derived:\n"
        '      expr: "a"\n'
        "      inputs: {a: {metric: revenue}}\n"
    )

    assert isinstance(leaf, InvalidMetricShape)
    assert f"and also {also}" in str(leaf)


@pytest.mark.parametrize(
    ("body", "also"),
    [
        ("    agg: count\n", "agg:"),
        ('    expr: "amount"\n', "expr:"),
        ('    agg: sum\n    expr: "amount"\n', "agg:, expr:"),
    ],
)
def test_a_ratio_may_not_also_declare_a_measure(body: str, also: str) -> None:
    """S-0053/D-13: a ratio is its operands, so the emitter ignores `agg:` and
    `expr:` beside it, while `MetricIR.agg` still carries them for any reader
    that skips the shape (#449; #448's planner zeroed such a ratio's NULL)."""
    leaf = one_violation(
        "  two_shapes:\n"
        "    additivity: ratio\n"
        "    ratio: {numerator: revenue, denominator: revenue, includes_zero_denominator: true}\n"
        + body
    )

    assert isinstance(leaf, InvalidMetricShape)
    # The period pins the list's end, so `agg:` alone cannot pass naming `expr:` too.
    assert f"is a ratio and also declares {also}. A ratio" in str(leaf)
    assert "Fix: delete them" in str(leaf)


def test_a_ratio_missing_its_block_hears_the_measure_refusal_in_the_same_run() -> None:
    """Either half of a ratio triggers S-0053/D-13, so `additivity: ratio` with
    `agg:` and no `ratio:` block gets both refusals at once; keyed on the block
    alone, following the first refusal's fix earned the second next run."""
    leaves = violations("  half_a_ratio:\n    additivity: ratio\n    agg: sum\n")

    assert len(leaves) == 2
    assert any("declares additivity: ratio but no ratio: block" in str(leaf) for leaf in leaves)
    assert any("is a ratio and also declares agg:." in str(leaf) for leaf in leaves)


def test_a_ratio_whose_template_supplies_a_measure_is_refused() -> None:
    """The check reads the merged metric, so `agg:` and `expr:` a template
    supplies are refused like the metric's own: a missing key falls back to the
    template's value, which the Fix clause names."""
    sources = dict(fixture_sources(FIXTURE))
    sources["metrics"] += (
        "  templated_ratio:\n"
        "    template: summed\n"
        "    additivity: ratio\n"
        "    ratio: {numerator: revenue, denominator: revenue, includes_zero_denominator: true}\n"
    )
    catalog_text = (FIXTURES / FIXTURE / "catalog.yaml").read_text(encoding="utf-8")
    catalog_text += (
        "metric_templates:\n"
        "  summed:\n"
        "    grain: sale\n"
        "    additivity: additive\n"
        "    agg: sum\n"
        '    expr: "amount"\n'
    )
    with pytest.raises(GuardrailError) as excinfo:
        build_project_ir(load_project(sources), load_catalog(catalog_text))
    (leaf,) = excinfo.value.collected

    assert isinstance(leaf, InvalidMetricShape)
    assert "'templated_ratio' is a ratio and also declares agg:, expr:." in str(leaf)
    assert "stop using a template that supplies them" in str(leaf)


def test_a_derived_metric_with_a_ratio_and_a_measure_is_refused_once() -> None:
    """The `derived:` refusal already names every extra key, so the ratio arm
    stays quiet rather than report the same mistake twice."""
    leaf = one_violation(
        "  three_shapes:\n"
        "    additivity: non_additive\n"
        "    ratio: {numerator: revenue, denominator: revenue, includes_zero_denominator: true}\n"
        "    agg: sum\n"
        "    derived:\n"
        '      expr: "a"\n'
        "      inputs: {a: {metric: revenue}}\n"
    )

    assert "declares derived: and also agg:, ratio:" in str(leaf)


# ....................... #
# The expression against its inputs (S-0050/D-1)


def test_an_expression_naming_an_undeclared_alias_is_refused() -> None:
    leaves = violations(
        "  typo:\n"
        "    additivity: non_additive\n"
        "    derived:\n"
        '      expr: "currrent - prior"\n'
        "      inputs:\n"
        "        current: {metric: revenue}\n"
        "        prior: {metric: revenue, offset: {window: 1 year}}\n"
    )
    unknown = next(leaf for leaf in leaves if "references" in str(leaf))

    assert isinstance(unknown, InvalidMetricShape)
    assert "['currrent']" in str(unknown)
    assert "['current', 'prior']" in str(unknown)
    # The typo leaves `current` unread, and that is reported too — one mistake,
    # both of its consequences, rather than a fix-one-find-the-next round trip.
    assert any("['current']" in str(leaf) and "never" in str(leaf) for leaf in leaves)


def test_an_input_the_expression_never_reads_is_refused() -> None:
    """Not cosmetic: the unused input is a metric MetricFlow still computes —
    an offset join runs and its column is discarded."""
    leaf = one_violation(
        "  spare:\n"
        "    additivity: non_additive\n"
        "    derived:\n"
        '      expr: "current"\n'
        "      inputs:\n"
        "        current: {metric: revenue}\n"
        "        prior: {metric: revenue, offset: {window: 1 year}}\n"
    )

    assert isinstance(leaf, InvalidMetricShape)
    assert "never references" in str(leaf)
    assert "['prior']" in str(leaf)


# ....................... #
# Filters against the mart (S-0050/D-9)


def test_a_filter_on_an_unflattened_dimension_is_refused() -> None:
    leaf = one_violation(
        "  regional:\n"
        "    grain: sale\n"
        "    additivity: additive\n"
        "    agg: sum\n"
        '    expr: "amount"\n'
        "    filter: [{dimension: region, op: eq, values: [emea]}]\n",
        served="regional",
    )

    assert isinstance(leaf, MetricFilterInvalid)
    assert "does not flatten" in str(leaf)
    assert "'channel'" in str(leaf)  # the known list names what it does carry


def test_a_filter_on_a_date_role_dimension_is_refused() -> None:
    """A metric pinned to one period is a constant. The message routes to the
    two constructs that express a time relation properly."""
    leaf = one_violation(
        "  march:\n"
        "    grain: sale\n"
        "    additivity: additive\n"
        "    agg: sum\n"
        '    expr: "amount"\n'
        '    filter: [{dimension: sold_month, op: eq, values: ["2024-03-01"]}]\n',
        served="march",
    )

    assert isinstance(leaf, MetricFilterInvalid)
    assert "constant, not a metric" in str(leaf)


def test_a_filter_value_that_does_not_fit_the_column_is_refused() -> None:
    """`status` is a string column; comparing it to a number would need a cast,
    and filter values are never cast (S-0030/D-8)."""
    leaf = one_violation(
        "  numeric_status:\n"
        "    grain: sale\n"
        "    additivity: additive\n"
        "    agg: sum\n"
        '    expr: "amount"\n'
        "    filter: [{dimension: status, op: gt, values: [1]}]\n",
        served="numeric_status",
    )

    assert isinstance(leaf, MetricFilterInvalid)
    assert "StringType" in str(leaf)
    assert "never cast" in str(leaf)


def test_an_is_null_filter_needs_no_type_agreement() -> None:
    """Its one value is a bool that selects `IS NULL` or `IS NOT NULL`; it is
    never compared against the column, so a type check would be checking the
    wrong thing."""
    ir = compile_with(
        "  known_status:\n"
        "    grain: sale\n"
        "    additivity: additive\n"
        "    agg: sum\n"
        '    expr: "amount"\n'
        "    filter: [{dimension: status, op: is_null, values: [false]}]\n",
        served="known_status",
    )

    assert any(metric.name == "known_status" for metric in ir.metrics)


def _filtered(clause: str) -> str:
    """One measure-carrying metric whose only distinguishing feature is its
    filter — the shape every type case below shares."""

    return (
        "  probe:\n"
        "    grain: sale\n"
        "    additivity: additive\n"
        "    agg: sum\n"
        '    expr: "amount"\n'
        f"    filter: [{clause}]\n"
    )


@pytest.mark.parametrize(
    "clause",
    [
        # The S-0032/D-5 carrier: `"50.5"` is how an exact decimal is written
        # in YAML, and it must not be read as an ill-typed string.
        '{dimension: amount, op: gte, values: ["50.5"]}',
        # Exactly the declared precision and scale still fits.
        '{dimension: amount, op: gte, values: ["12345678.1234"]}',
        "{dimension: amount, op: gte, values: [50]}",
        "{dimension: units, op: gte, values: [1]}",
        "{dimension: is_test, op: eq, values: [false]}",
        "{dimension: status, op: in, values: [paid, shipped]}",
        '{dimension: sold_at, op: gte, values: ["2024-01-01"]}',
        # `is_null` compares nothing against the column, so no type has to fit.
        "{dimension: status, op: is_null, values: [false]}",
        # A timestamp column takes a full instant *or* a bare date.
        '{dimension: booked_at, op: gte, values: ["2024-01-01T09:00:00"]}',
        '{dimension: booked_at, op: gte, values: ["2024-01-01"]}',
        # Zero fits every (precision, scale) — the one value whose digit tuple
        # strips to nothing.
        '{dimension: amount, op: gte, values: [0]}',
        '{dimension: amount, op: gte, values: ["0.0000"]}',
    ],
)
def test_a_value_in_the_columns_own_type_compiles(clause: str) -> None:
    ir = compile_with(_filtered(clause), served="probe")

    assert any(metric.name == "probe" for metric in ir.metrics)


@pytest.mark.parametrize(
    "clause",
    [
        # A boolean column takes booleans and nothing else.
        '{dimension: is_test, op: eq, values: ["yes"]}',
        # ...and a boolean is not a narrow integer: `true` against a numeric
        # column is an authoring mistake, not a 1.
        "{dimension: units, op: gte, values: [true]}",
        "{dimension: amount, op: gte, values: [true]}",
        # The string carrier is for values that *parse*, never an implicit cast
        # of arbitrary text.
        "{dimension: units, op: gte, values: [\"3\"]}",
        '{dimension: amount, op: gte, values: ["not a number"]}',
        "{dimension: status, op: eq, values: [1]}",
        # A decimal the column cannot hold: `amount` is decimal(12, 4), so four
        # fractional digits and eight integral ones. The literal is never cast
        # (S-0030/D-8), so a wider one reaches the engine as a number the
        # column cannot represent.
        '{dimension: amount, op: gte, values: ["1.12345"]}',
        '{dimension: amount, op: gte, values: ["999999999.0"]}',
        # A temporal column takes an ISO carrier, not a number and not prose —
        # on a `timestamp` column as much as on a `date` one, and there the
        # value is parsed as an instant before it is refused.
        "{dimension: sold_at, op: gte, values: [20240101]}",
        '{dimension: booked_at, op: gte, values: ["not a timestamp"]}',
        '{dimension: booked_at, op: gte, values: ["2024-01-01T99:00:00"]}',
        # ...and the carrier is *parsed*, not pattern-matched: these are the
        # right shape and no such day exists, and either would have reached SQL
        # as a literal the engine rejects at run time.
        '{dimension: sold_at, op: gte, values: ["2026-99-99"]}',
        '{dimension: sold_at, op: gte, values: ["2026-02-30"]}',
        '{dimension: sold_at, op: gte, values: ["last tuesday"]}',
    ],
)
def test_a_value_the_column_cannot_hold_is_refused(clause: str) -> None:
    leaf = one_violation(_filtered(clause), served="probe")

    assert isinstance(leaf, MetricFilterInvalid)
    assert "never cast" in str(leaf)


# ....................... #
# A filter comparing two dimensions asks R021 (S-0007/D-9)


def _compared(clause: str, *, role_of: bool = True) -> ProjectIR:
    """The two-roles project with ``revenue`` filtered by ``clause``, its
    flattens declared roles of ``address`` or left bare."""
    from golden.roles_of_one_dimension import CATALOG, DOCUMENTS

    marts = DOCUMENTS["marts"] if role_of else DOCUMENTS["marts"].replace(", role_of: address", "")
    sources = {
        **DOCUMENTS,
        "metrics": DOCUMENTS["metrics"] + f"    filter: [{clause}]\n",
        "marts": marts,
    }
    return build_project_ir(load_project(sources), load_catalog(CATALOG))


_COMPARED = "{dimension: billing_region, op: eq, column: shipping_region}"


def test_two_declared_roles_of_one_member_may_be_compared() -> None:
    (metric,) = _compared(_COMPARED).metrics
    assert metric.filter[0].column == "shipping_region"


def test_two_bare_prefixes_are_refused_with_r021s_remediation() -> None:
    with pytest.raises(GuardrailError) as excinfo:
        _compared(_COMPARED, role_of=False)
    (leaf,) = excinfo.value.collected
    assert isinstance(leaf, MetricFilterInvalid)
    assert "Cannot prove Comparable" in str(leaf)
    assert "declare role_of" in str(leaf)


def test_a_role_compared_to_its_own_key_is_refused() -> None:
    # Both columns come from `address`, but not from one member of it.
    with pytest.raises(GuardrailError) as excinfo:
        _compared("{dimension: billing_region, op: eq, column: shipping_address_id}")
    (leaf,) = excinfo.value.collected
    assert isinstance(leaf, MetricFilterInvalid)
    assert "Cannot prove Comparable" in str(leaf)


def test_a_column_the_mart_does_not_carry_is_refused() -> None:
    with pytest.raises(GuardrailError) as excinfo:
        _compared("{dimension: billing_region, op: ne, column: nowhere}")
    (leaf,) = excinfo.value.collected
    assert isinstance(leaf, MetricFilterInvalid)
    assert "does not flatten" in str(leaf)


# ....................... #
# A measure's expression reads the columns of every mart carrying it (S-0050/D-16, #338)


def test_a_measure_naming_a_column_its_mart_lacks_is_refused() -> None:
    """A measure's `expr` is emitted as written and read against the mart's
    columns, so a name the mart does not carry compiled clean and failed at
    query time in Cube and MetricFlow (#338)."""
    sources = fixture_sources("ecom_basic")
    old = "    template: gross_revenue\n"
    assert sources["metrics"].count(old) == 1
    sources["metrics"] = sources["metrics"].replace(
        old, old + '    expr: "unit_price * quantityy"\n'
    )
    _project, catalog = load_fixture("ecom_basic")

    with pytest.raises(GuardrailError) as excinfo:
        build_project_ir(load_project(sources), catalog)
    leaves = [leaf for leaf in excinfo.value.collected if "S-0050/D-16" in str(leaf)]

    assert len(leaves) == 1
    assert isinstance(leaves[0], InvalidMetricShape)
    assert "'quantityy'" in str(leaves[0])
    assert "mart 'order_items'" in str(leaves[0])
    assert leaves[0].source_path == "metrics: metrics.gross_revenue"


def test_a_subquery_s_own_column_is_not_the_mart_s() -> None:
    """A scalar subquery reads its own relation; its columns are not the mart's
    to carry, so they are not checked against it."""
    sources = fixture_sources("ecom_basic")
    old = "    template: gross_revenue\n"
    assert sources["metrics"].count(old) == 1
    sources["metrics"] = sources["metrics"].replace(
        old, old + '    expr: "unit_price * quantity * (SELECT MAX(weight) FROM other)"\n'
    )
    _project, catalog = load_fixture("ecom_basic")

    assert build_project_ir(load_project(sources), catalog) is not None


def test_no_fixture_s_measure_reads_a_column_its_mart_lacks() -> None:
    """The check refuses nothing in the corpus: a hit here would be a refusal
    of a project that runs. A fixture refused for another reason is still read,
    so its other leaves are checked for this one."""
    hits = []
    for name in spec_fixture_names():
        try:
            build_project_ir(*load_fixture(name), steps=registry_for(name))
        except GuardrailError as error:
            hits.extend(
                (name, str(leaf)) for leaf in error.collected or [error] if "S-0050/D-16" in str(leaf)
            )

    assert hits == []
