"""The semantic plan (S-0054/semanticplan-ir, S-0054/tests).

§8 asks for each phase's accepted shapes and each phase's refused shapes; the
parity suite in `tests/unit/test_planner/test_parity.py` carries the third and
load-bearing one. What is here is the plan value itself — its shape, its
authorization rule, and the determinism it inherits from the proofs it holds.
"""

from __future__ import annotations

import ast
import dataclasses
import pathlib
from typing import Final, get_args
from dataclasses import dataclass

import bloomery
import pytest
from bloomery.ir import (
    Additivity,
    DerivedIR,
    MetricFilterIR,
    MetricInputIR,
    MetricIR,
    SqlExpr,
    TimeWindow,
)
from bloomery import MetricRequest
from bloomery.planner.explain import metric_restrictions
from bloomery.planner.policy import RowPolicy
from bloomery.planner.request import Op, Predicate
from bloomery.semantic import (
    Aggregate,
    PlanNode,
    Compute,
    Offset,
    ReadVersions,
    Reduce,
    Window,
    Filter,
    JoinAggregates,
    JoinBranch,
    Project,
    Proof,
    Provenance,
    Scan,
    SemanticFact,
    SemanticJudgement,
    SemanticPlan,
)
from bloomery.planner.semantic_plan import (
    _cumulative,
    _leaves,
    _measures_are_embedded,
    _read_at_a_shifted_range,
    _semi_additive,
    _shifted_reads,
)
from support.planning import fixture_ir, make_planner, variant_ir

pytestmark = pytest.mark.unit


def _plan(fixture: str, metric: str, dimensions: tuple[str, ...] = ()) -> SemanticPlan:
    planner = make_planner()
    query = planner.plan(
        fixture_ir(fixture),
        MetricRequest(metrics=(metric,), dimensions=dimensions),
        dialect="duckdb",
    )
    assert query.semantic is not None

    return query.semantic


# ----------------------- #
# Accepted shapes


def test_a_planned_request_carries_its_plan() -> None:
    """D7 closed as "beside": `QueryPlan` keeps everything it printed before
    and gains the plan, so nothing that reads it today reads differently."""
    plan = _plan("ecom_basic", "gross_revenue", ("order_date",))

    assert plan.shape == ("scan", "filter", "aggregate", "project")


def test_the_plan_names_the_mart_and_its_grain() -> None:
    plan = _plan("ecom_basic", "gross_revenue")
    scan = plan.nodes[0]

    assert isinstance(scan, Scan)
    assert (scan.relation, scan.grain) == ("order_items", "order_item")


def test_the_aggregate_stays_inside_the_mart_at_p1() -> None:
    """P1 plans within one pre-joined mart, so nothing is rolled *between*
    grains — input and output are the mart's own. An aggregate that claimed a
    coarser output grain here would be asserting a cross-entity rollup this
    phase never checked (logs/T-0021.md, D-116)."""
    plan = _plan("ecom_basic", "gross_revenue", ("order_date",))
    (aggregate,) = [node for node in plan.nodes if isinstance(node, Aggregate)]

    assert aggregate.input_grain == aggregate.output_grain == "order_item"
    assert aggregate.measures == ("gross_revenue",)
    assert aggregate.dimensions == ("order_date",)


def test_the_aggregate_cites_the_mart_contract() -> None:
    """R008, and not a grain rule. What authorizes a P1 aggregate is that a
    mart may embed a measure only at its own grain — checked when the project
    compiled — rather than any claim about reaching one entity from another."""
    plan = _plan("ecom_basic", "gross_revenue")
    (proof,) = plan.proofs

    assert proof.rule == "R008"
    assert proof.closed
    assert "mart:order_items.gross_revenue" in {fact.source for fact in proof.leaves}


def test_a_measure_is_one_fact_each_not_one_for_the_mart() -> None:
    """The mart contract is per-measure: two measures on one mart are two
    separate claims that each originates there, and a single fact naming the
    mart would let one of them be wrong without the proof's leaves changing.

    Found by sabotage — reducing the facts to the first measure failed nothing,
    because every other test here asks for one metric.
    """
    planner = make_planner()
    query = planner.plan(
        fixture_ir("quality_precedence"),
        MetricRequest(metrics=("quality_rows_deduped", "quality_rows_evaluated")),
        dialect="duckdb",
    )
    assert query.semantic is not None
    (proof,) = query.semantic.proofs

    assert {fact.source for fact in proof.leaves} == {
        "mart:data_quality.quality_rows_deduped",
        "mart:data_quality.quality_rows_evaluated",
    }


def test_restrictions_compare_as_sets_not_as_written() -> None:
    """The clauses are ANDed, so two metrics restricted by the same clauses in
    different authored order are restricted identically — and
    `resolve.build._metric_filters` keeps authored order deliberately, since it
    is cosmetic in SQL and load-bearing in the artifact bytes. Comparing the
    tuples would refuse a plan those four nodes can state perfectly.
    """
    ir = fixture_ir("period_over_period")
    metrics = {metric.name: metric for metric in ir.metrics}
    original = metrics["large_recent_revenue"]
    assert len(original.filter) == 2, "the fixture stopped carrying two clauses"

    reversed_clauses = dataclasses.replace(
        original, name="reordered", filter=tuple(reversed(original.filter))
    )
    (mart,) = [candidate for candidate in ir.marts if original.name in candidate.measures]
    widened = dataclasses.replace(mart, measures=(*mart.measures, "reordered"))
    request = MetricRequest(metrics=(original.name, "reordered"))

    assert _measures_are_embedded(request, widened, {**metrics, "reordered": reversed_clauses})


def _restricted(ir: object, name: str, values: tuple[object, ...]) -> object:
    """A copy of `revenue` restricted to `status in values`, under a new name."""
    metrics = {metric.name: metric for metric in ir.metrics}  # type: ignore[attr-defined]

    return dataclasses.replace(
        metrics["revenue"],
        name=name,
        filter=(MetricFilterIR(dimension="status", op="in", values=values),),
    )


def _plannable_pair(ir: object, left: object, right: object) -> bool:
    metrics = {metric.name: metric for metric in ir.metrics}  # type: ignore[attr-defined]
    (mart,) = [
        candidate
        for candidate in ir.marts  # type: ignore[attr-defined]
        if "revenue" in candidate.measures
    ]
    widened = dataclasses.replace(mart, measures=(*mart.measures, "left", "right"))

    return _measures_are_embedded(
        MetricRequest(metrics=("left", "right")),
        widened,
        {**metrics, "left": left, "right": right},
    )


def test_membership_values_compare_as_a_set_of_rows_admitted() -> None:
    """The same argument one level down, and one more level after that: no
    operator in the vocabulary reads its values positionally, and a repeated
    member admits no extra row. So the three spellings below are one
    restriction. Authored value order is kept in the IR for the same reason
    clause order is, and means nothing here."""
    ir = fixture_ir("period_over_period")
    members = ("paid", "refunded")
    left = _restricted(ir, "left", members)

    assert _plannable_pair(ir, left, _restricted(ir, "right", tuple(reversed(members))))
    assert _plannable_pair(ir, left, _restricted(ir, "right", ("paid", "paid", "refunded")))


def test_a_literal_of_another_type_is_another_restriction() -> None:
    """Sets of the values, not of their text. `1` and `"1"` admit different
    rows, and canonicalizing through `str` flattened them onto one key —
    leaving this comparison to rely on the filter-type guardrail two layers
    away to keep them apart, which is not this function's to assume.
    """
    ir = fixture_ir("period_over_period")
    left, right = _restricted(ir, "left", (1,)), _restricted(ir, "right", ("1",))

    # `_measures_are_embedded` no longer decides this — both are statable, each
    # on its own scoped `Filter` (S-0071/per-measure-restriction). What still decides whether
    # they are *one* restriction is the rendered predicate the node carries,
    # and it keeps them apart: a helper comparing admitted rows used to answer
    # this and was deleted with its last caller.
    assert _plannable_pair(ir, left, right)
    by_name = {metric.name: metric for metric in (left, right)}
    assert metric_restrictions("left", by_name) != metric_restrictions("right", by_name)


def test_a_measureless_request_still_projects_its_dimensions() -> None:
    """Grouping with no dimensions is a total, and the plan says so rather than
    omitting the node — a reader asking what the shape was gets four nodes for
    every request."""
    plan = _plan("ecom_basic", "gross_revenue")
    (project,) = [node for node in plan.nodes if isinstance(node, Project)]

    assert project.columns == ("gross_revenue",)


def test_the_projection_keeps_request_order_not_sorted_order() -> None:
    """A result's column order is part of the answer. Everything else in this
    package canonicalizes; this deliberately does not."""
    plan = _plan("scd2_as_of", "revenue", ("order_date", "customer_segment"))
    (project,) = [node for node in plan.nodes if isinstance(node, Project)]

    assert project.columns == ("order_date", "customer_segment", "revenue")


def _filters(query: object) -> tuple[str, ...]:
    """The predicates restricting *every* measure — the unscoped node.

    There is exactly one, always: a plan states the shared restriction even when
    it is empty, and a metric's own `filter:` rides a scoped node beside it
    (S-0071/per-measure-restriction).
    """

    (node,) = [
        n
        for n in query.semantic.nodes  # type: ignore[attr-defined]
        if isinstance(n, Filter) and not n.measures
    ]

    return node.predicates


def _scoped(query: object) -> dict[tuple[str, ...], tuple[str, ...]]:
    """Every scoped filter, as measures → predicates."""

    return {
        node.measures: node.predicates
        for node in query.semantic.nodes  # type: ignore[attr-defined]
        if isinstance(node, Filter) and node.measures
    }


def test_the_plans_filters_are_the_explanations_filters_in_request_order() -> None:
    """One account of a request, not two. S-0005 (§7) refuses a second
    explanation surface reconstructed separately, and a plan that rendered its
    own predicates — or ordered them differently — would be exactly that.

    Two filters, deliberately not in sorted order. The single-filter and
    no-filter cases agree with the explanation no matter what either side
    does, which is how a `Filter` that sorted its predicates while the
    explanation kept request order shipped with a test asserting the two were
    equal.
    """
    planner = make_planner()
    query = planner.plan(
        fixture_ir("ecom_basic"),
        MetricRequest(
            metrics=("gross_revenue",),
            filters=(
                Predicate(dimension="quantity", op=Op.GTE, values=(2,)),
                Predicate(dimension="line_no", op=Op.EQ, values=(1,)),
            ),
        ),
        dialect="duckdb",
    )

    assert query.explanation.filters == ("quantity >= 2", "line_no = 1")
    assert _filters(query) == query.explanation.filters


def test_the_plan_names_the_row_policy_the_explanation_only_counts() -> None:
    """The `Explanation` reports a policy as a boolean, because rendering the
    scoping value into a provenance block shown to the requester would
    disclose it (S-0030/D-9). A plan is lowered rather than shown, and one
    that inherited that omission would be lowered into a broader answer than
    the SQL beside it.
    """
    planner = make_planner()
    query = planner.plan(
        fixture_ir("ecom_basic"),
        MetricRequest(metrics=("gross_revenue",)),
        dialect="duckdb",
        policy=RowPolicy(dimension="order_customer_id", op=Op.EQ, value="c1"),
    )

    assert query.explanation.filters == ()
    assert query.explanation.policy_applied
    assert _filters(query) == ("order_customer_id = 'c1'",)
    assert "c1" in query.sql


def test_the_plan_names_a_metrics_own_restriction() -> None:
    """A filtered metric restricts rows exactly as a request filter does — the
    explanation carries it on that measure's note rather than in `filters`, and
    a plan reading only `filters` would compute the unfiltered sibling.

    Also the control for the mixed-restriction rule below: what that rule
    refuses is metrics restricted *differently*, not filtered metrics, and
    returning `None` for every filtered request would satisfy it otherwise.
    """
    planner = make_planner()
    query = planner.plan(
        fixture_ir("period_over_period"),
        MetricRequest(metrics=("paid_revenue",)),
        dialect="duckdb",
    )
    assert query.semantic is not None

    # On a scoped node, because it narrows `paid_revenue` and nothing else.
    assert _filters(query) == ()
    assert _scoped(query) == {("paid_revenue",): ("status = 'paid'",)}


def test_a_cumulative_metric_states_its_window() -> None:
    """`revenue_trailing_7d` *is* a mart measure, so the guard written for the
    derived case let it through — and the plan read as a plain sum per day with
    the seven-day window and `period_agg` nowhere in it. That is why it was
    withheld until there was a node carrying both.

    `Window` is that node (S-0071/window-accumulation-across-rows-at-query-time), and it sits after the aggregate: the
    measure is reduced per period first, and the accumulation runs along the
    ordering over those totals.
    """
    planner = make_planner()
    ir = fixture_ir("period_over_period")
    query = planner.plan(
        ir,
        MetricRequest(metrics=("revenue_trailing_7d",), dimensions=("day",)),
        dialect="duckdb",
    )

    assert query.semantic is not None
    assert query.semantic.shape == ("scan", "filter", "aggregate", "window", "project")
    assert "revenue_trailing_7d" in {
        measure for mart in ir.marts for measure in mart.measures
    }

    (window,) = [node for node in query.semantic.nodes if isinstance(node, Window)]
    assert window.frame == "trailing 7 days"
    assert window.period_agg
    assert (proof := window.proof) is not None
    assert proof.rule == "R016"


def test_a_window_before_any_aggregate_is_refused() -> None:
    """The same guard `Compute` meets, for the same reason: accumulating over
    rows that were never reduced per period is not the operation R016
    authorizes."""

    with pytest.raises(ValueError, match="runs before anything is aggregated"):
        SemanticPlan(
            (
                Scan(relation="orders", grain="order"),
                Window(
                    measures=("revenue_trailing_7d",),
                    over="ordered_day",
                    frame="trailing 7 days",
                    period_agg="last",
                ),
                Project(columns=("revenue_trailing_7d",)),
            )
        )


def test_a_window_with_no_measures_is_refused() -> None:
    with pytest.raises(ValueError, match="accumulates nothing"):
        Window(measures=(), over="ordered_day", frame="trailing 7 days", period_agg="last")


def test_a_semi_additive_metric_is_reduced_then_aggregated() -> None:
    """`stock_on_hand` is lowered as a last-per-day pick joined back and then
    summed. `Aggregate` names a rollup and no aggregation with it, so a plan
    with only that node said the one operation this measure is not — which is
    why the plan was withheld until there was a node for the other half.

    `Reduce` is that node (S-0071/reduce-one-named-dimension-collapsed-by-a-declared-rule), and its position carries the
    meaning: the declaration says one row per group along `over:` *is* the
    measure, so the reduction happens before the aggregate rather than after.
    """
    planner = make_planner()
    ir = fixture_ir("semi_additive_inventory")
    query = planner.plan(
        ir, MetricRequest(metrics=("stock_on_hand",), dimensions=("day",)), dialect="duckdb"
    )

    assert query.semantic is not None
    assert query.semantic.shape == ("scan", "filter", "reduce", "aggregate", "project")
    assert "stock_on_hand" in {measure for mart in ir.marts for measure in mart.measures}

    (reduce,) = [node for node in query.semantic.nodes if isinstance(node, Reduce)]
    assert reduce.measures == ("stock_on_hand",)
    assert reduce.rule == "last"
    assert (proof := reduce.proof) is not None
    assert proof.rule == "R015"


def test_two_measures_reduced_along_different_dimensions_get_a_node_each() -> None:
    """One `Reduce` states one dimension and one rule, so measures declared
    over different ones are *several* reductions — a longer plan, not an
    unstatable request.

    This returned `None` for the whole request while `Reduce` was first built,
    which is exactly the shape D1 exists to remove: a plan withheld because the
    vocabulary was asked to say two things with one node.

    Asserted on `_semi_additive` rather than through a fixture, because no
    fixture carries two semi-additive measures over different dimensions and
    inventing one would test the fixture.
    """

    ir = fixture_ir("semi_additive_inventory")
    metrics = {metric.name: metric for metric in ir.metrics}
    (declared,) = [m for m in ir.metrics if m.semi_additive is not None]
    assert declared.semi_additive is not None

    elsewhere = dataclasses.replace(
        declared,
        name="stock_by_warehouse",
        semi_additive=dataclasses.replace(
            declared.semi_additive,
            over=dataclasses.replace(declared.semi_additive.over, dimension="warehouse"),
        ),
    )
    metrics[elsewhere.name] = elsewhere

    assert _semi_additive([declared.name], metrics) == (
        ("stock_date", "last", ("stock_on_hand",)),
    )
    assert _semi_additive([declared.name, elsewhere.name], metrics) == (
        ("stock_date", "last", ("stock_on_hand",)),
        ("warehouse", "last", ("stock_by_warehouse",)),
    )


def test_metrics_restricted_differently_get_a_filter_each() -> None:
    """`Filter` used to be a node over the scan saying one thing about every
    measure beneath it. A metric's own filter narrows that measure alone —
    pairing `paid_revenue` with `revenue` produced a plan restricting both to
    `status = 'paid'`, a plan claiming a narrower answer than the query
    computes, so the plan was withheld instead.

    Scoping is what makes neither necessary (S-0071/per-measure-restriction): the restriction
    names the measure it narrows, and `revenue` is on no scoped node at all.
    """
    planner = make_planner()
    query = planner.plan(
        fixture_ir("period_over_period"),
        MetricRequest(metrics=("paid_revenue", "revenue")),
        dialect="duckdb",
    )

    assert query.semantic is not None
    assert _filters(query) == ()
    assert _scoped(query) == {("paid_revenue",): ("status = 'paid'",)}


def test_a_measure_the_mart_does_not_carry_gets_no_plan() -> None:
    """The condition that makes the R008 fact true, tested on its own.

    `average_order_value` is also non-additive, so once the guard grew an
    additivity condition the end-to-end test below stopped proving *which*
    condition refused it — deleting the mart-measure check left the suite
    green. An additive metric absent from the mart is the case only this
    condition catches; no fixture reaches it through `plan`, so it is asked of
    `_measures_are_embedded` directly.
    """
    ir = fixture_ir("ecom_basic")
    metrics = {metric.name: metric for metric in ir.metrics}
    (mart,) = [candidate for candidate in ir.marts if "gross_revenue" in candidate.measures]
    stripped = dataclasses.replace(
        mart, measures=tuple(m for m in mart.measures if m != "gross_revenue")
    )
    assert metrics["gross_revenue"].additivity is Additivity.ADDITIVE

    assert not _measures_are_embedded(MetricRequest(metrics=("gross_revenue",)), stripped, metrics)
    assert _measures_are_embedded(MetricRequest(metrics=("gross_revenue",)), mart, metrics)


def test_a_ratio_is_aggregated_then_computed() -> None:
    """`average_order_value` is a ratio over `order_count` and `revenue`, so
    the requested name is not a mart measure at all.

    S-0054/phasing (P-1) had no node for the division and returned no plan, on the
    argument that projecting a column no node produces — resting on a fact
    claiming the ratio is stored — would be a plan that lies twice. Both halves
    stay true; `Compute` is what makes neither necessary (S-0071/compute-arithmetic-above-an-aggregate).

    The order is the whole content: the operands are aggregated, and the
    quotient is taken over the result. A row-level `revenue / order_count`
    summed afterwards is a different number.
    """
    planner = make_planner()
    ir = fixture_ir("non_additive_aov")
    query = planner.plan(ir, MetricRequest(metrics=("average_order_value",)), dialect="duckdb")

    assert query.semantic is not None
    assert query.semantic.shape == ("scan", "filter", "aggregate", "compute", "project")
    assert "average_order_value" not in {
        measure for mart in ir.marts for measure in mart.measures
    }

    (aggregate,) = [n for n in query.semantic.nodes if isinstance(n, Aggregate)]
    (compute,) = [n for n in query.semantic.nodes if isinstance(n, Compute)]

    # The aggregate carries the operands, never the quotient.
    assert aggregate.measures == ("order_count", "revenue")
    assert compute.outputs == (("average_order_value", "revenue / order_count"),)
    # Sorted on the node, like every other IR collection (S-0020) — the
    # expression names them, so their order here carries nothing.
    assert compute.inputs == ("order_count", "revenue")


def test_a_compute_before_any_aggregate_is_refused() -> None:
    """R014 premises on the aggregate beneath, so a `Compute` with nothing
    aggregated above it claims an ordering that did not happen — the same
    reason `JoinAggregates` requires its branches to end in an aggregate
    rather than trusting the proof beside it (S-0055/D-2)."""

    with pytest.raises(ValueError, match="runs before anything is aggregated"):
        SemanticPlan(
            (
                Scan(relation="orders", grain="order"),
                Compute(outputs=(("aov", "revenue / orders"),), inputs=("orders", "revenue")),
                Project(columns=("aov",)),
            )
        )


def test_a_compute_with_no_outputs_is_refused() -> None:
    """The empty case decided rather than inherited: `check` would report a
    node computing nothing as authorized, which is the shape of a proof
    resting on no facts."""

    with pytest.raises(ValueError, match="computes nothing"):
        Compute(outputs=())


def test_the_plan_renders_as_a_pipeline() -> None:
    """The form a human reads, and eventually what `explain` prints (§7).

    Found by patch coverage: every node had a `render` and no test called one,
    so the whole readable half of this IR was shipping unexercised while
    `shape` and `serialize` were well covered.
    """
    plan = _plan("ecom_basic", "gross_revenue", ("order_date",))

    assert plan.render().splitlines() == [
        "Scan(order_items @ order_item)",
        "  -> Filter(none)",
        "    -> Aggregate(gross_revenue : order_item -> order_item by order_date)",
        "      -> Project(order_date, gross_revenue)",
    ]


def test_an_empty_grouping_renders_as_a_total_not_as_nothing() -> None:
    """`Aggregate` with no dimensions is a grand total, and a reader seeing an
    empty parenthesis would not know whether the grouping was absent or lost."""
    plan = _plan("ecom_basic", "gross_revenue")
    (aggregate,) = [node for node in plan.nodes if isinstance(node, Aggregate)]

    assert aggregate.render().endswith("by total)")


# ----------------------- #
# The authorization rule (D2)


@dataclass(frozen=True, slots=True)
class _Multiplying:
    """A node that duplicates rows, which no P1 node type does.

    D2's check cannot be reached by any plan this phase builds — a mart is
    pre-joined and an aggregate reduces — so without a stand-in the rule is a
    detection branch that has never run, trusted at P2 on the strength of never
    having been exercised. This is the smallest thing that reaches it.
    """

    proof: Proof | None = None

    @property
    def multiplies(self) -> bool:
        return True

    def document(self) -> dict[str, object]:
        return {"node": "multiplying"}

    def render(self) -> str:
        return "Multiplying()"


_CLOSED = Proof(
    rule="R002",
    conclusion=SemanticJudgement("Determines"),
    facts=(SemanticFact(source="spec:x", provenance=Provenance.DECLARED, statement="x"),),
)

_OPEN = Proof(
    rule="R002",
    conclusion=SemanticJudgement("Determines"),
    facts=(
        SemanticFact(
            source="guess:x", provenance=Provenance.INFERRED_HEURISTIC, statement="probably x"
        ),
    ),
)


def test_a_multiplying_node_without_a_proof_is_invalid_ir() -> None:
    """D2: not merely unexplained. The distinction decides whether the check
    can be skipped under time pressure, so it raises on construction rather
    than offering itself to a caller who has to remember to ask."""
    with pytest.raises(ValueError, match="without a closed proof"):
        SemanticPlan((_Multiplying(),))  # type: ignore[arg-type]


def test_a_proof_that_rests_on_a_heuristic_does_not_authorize() -> None:
    """Closed, not merely present. A leaf nothing closes is a derivation
    nobody stands behind, and a check reading the field for its existence
    rather than its content accepts one — the same shape as trusting a refusal
    because an exception object was constructed.
    """
    assert not _OPEN.closed

    with pytest.raises(ValueError, match="without a closed proof"):
        SemanticPlan((_Multiplying(proof=_OPEN),))  # type: ignore[arg-type]


def test_an_aggregate_without_a_proof_is_invalid_ir() -> None:
    """D2's sentence names the multiplicity-changing node, and no P1 node type
    multiplies — read literally it would hold over an empty set for this whole
    phase. The aggregate is itself a claim: that these measures may be rolled
    to this grain. An unproven one is the fan-out bug with a plan wrapped
    around it.
    """
    with pytest.raises(ValueError, match="without a closed proof"):
        SemanticPlan(
            (
                Scan(relation="m", grain="g"),
                Aggregate(input_grain="g", output_grain="g", measures=("m",)),
            )
        )


def test_a_plan_with_no_nodes_is_invalid() -> None:
    """The empty case, decided rather than inherited from the reduction.

    An empty sequence satisfies "every multiplying node carries a proof"
    perfectly, so without this a plan that computes nothing is one `check`
    calls valid — the same shape as a proof resting on no facts.
    """
    with pytest.raises(ValueError, match="computes nothing"):
        SemanticPlan(())


def _reads_semantic(source: str) -> list[int]:
    """Every line of ``source`` that reads a ``.semantic`` attribute."""

    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute) and node.attr == "semantic"
    ]


#: The one module admitted to read the plan, by path rather than by pattern.
#:
#: S-0070/phasing (P-1) renders each fact's evidence grade in ``bloomery explain``, which
#: reads ``query.semantic`` — the first reader in the tree. It is admitted
#: because what the guard below protects is that nothing changes *what the query
#: is generated from*, and a renderer generates nothing: the section is appended
#: to the CLI's output after the SQL and the explanation, which
#: ``test_the_evidence_section_changes_nothing_above_it`` pins byte for byte.
#:
#: A path and not a glob, so the next module wanting in has to be named here and
#: argued for, which is what the guard is for (logs/T-0031.md).
#:
#: The value is **how many reads that file is admitted for**, because a per-file
#: exemption is coarser than the claim it stands for: "the renderer reads the
#: plan" would let a second read anywhere in the same module ride in free,
#: including one that generated something from it. One read, and a second has to
#: be argued the way the first was (raised on PR #94).
_RENDERS_THE_PLAN = {"cli/__init__.py": 1}


def test_only_the_renderer_reads_the_plan() -> None:
    """Nothing *generates* from the plan, pinned rather than left for a reader
    to infer from a plan sitting beside the SQL.

    Wiring a target to the plan would change what the query is generated from,
    which is the one thing this phase must not do if §8's parity suite is to
    mean anything (D5). Asserted structurally because there is no behaviour to
    observe: the plan being unread by any generator is exactly why it changes
    nothing, so the only evidence is which modules read it.

    It began as "nothing in the tree reads the plan yet" and said that when P2
    wires a target, someone has to say so deliberately. S-0070/phasing (P-1) is not that
    phase — it renders the plan's facts in ``explain`` and emits nothing from
    them — so the guard narrows to a named allowlist instead of being deleted.

    Over the parsed tree, not a regex. A grep for ``.semantic`` matches every
    ``from bloomery.semantic import`` line in the package and does not match
    the construction site at all, so making it quiet took exclusions that
    would also have hidden a real reader landing in an excluded file — and the
    claim it was quoted for was wrong as written (logs/T-0021.md, D-127). An
    ``ast.Attribute`` named ``semantic`` is the thing being asserted about.
    """
    # The locator, checked against a reader before being trusted about their
    # absence. A structural canary asserts an empty result, so one that stopped
    # locating anything is indistinguishable from one finding nothing — the
    # sweep's own mutation to this line survived until this line existed.
    assert _reads_semantic("value = query.semantic\n") == [1]

    source = pathlib.Path(bloomery.__file__).parent
    readers = sorted(
        f"{path.relative_to(source)}:{line}"
        for path in source.rglob("*.py")
        if path.relative_to(source).as_posix() not in _RENDERS_THE_PLAN
        for line in _reads_semantic(path.read_text(encoding="utf-8"))
    )

    assert readers == [], f"something now generates from the plan: {readers}"

    # The allowlist is checked for *use* and for size, not just legality. An
    # entry that has stopped reading the plan is an exemption nobody needs, and
    # one left behind exempts whatever lands in that file next; an entry that
    # reads it more often than it was admitted for has grown a second reader
    # under cover of the first.
    admitted = {
        name: len(_reads_semantic((source / name).read_text(encoding="utf-8")))
        for name in _RENDERS_THE_PLAN
    }
    assert admitted == _RENDERS_THE_PLAN, (
        f"the allowlist no longer describes the tree: admitted {_RENDERS_THE_PLAN}, found {admitted}"
    )


def test_a_multiplying_node_with_a_closed_proof_is_accepted() -> None:
    """The control. Without it the rules above would pass for a check that
    refused every plan containing the stand-in, proof or not."""

    assert SemanticPlan((_Multiplying(proof=_CLOSED),)).nodes  # type: ignore[arg-type]


def test_no_node_type_this_phase_ships_can_multiply() -> None:
    """The claim the docstrings make, asserted rather than promised — and the
    canary for P2. Adding `PreservingJoin` makes this fail, which is where
    someone has to decide what authorizes it rather than inheriting a rule
    written for nodes that never needed one."""
    nodes = (
        Scan(relation="m", grain="g"),
        Filter(predicates=("x > 1",)),
        Aggregate(input_grain="g", output_grain="g", measures=("m",)),
        Project(columns=("a",)),
    )

    assert not any(node.multiplies for node in nodes)


# ----------------------- #
# Determinism (S-0020, carried from the proofs)


def test_a_plan_serializes_identically_for_one_request() -> None:
    left = _plan("ecom_basic", "gross_revenue", ("order_date",))
    right = _plan("ecom_basic", "gross_revenue", ("order_date",))

    assert left.serialize() == right.serialize()


def test_serialization_carries_nothing_process_varying() -> None:
    encoded = _plan("ecom_basic", "gross_revenue", ("order_date",)).serialize()

    assert "0x" not in encoded
    assert "object at" not in encoded


def test_measures_and_dimensions_are_canonical_on_an_aggregate() -> None:
    """Node *order* is the plan's meaning and is never sorted; the collections
    inside a node are, so two aggregates over the same set compare equal."""
    forward = Aggregate(
        input_grain="g", output_grain="g", measures=("b", "a"), dimensions=("d", "c")
    )

    assert forward.measures == ("a", "b")
    assert forward.dimensions == ("c", "d")


def test_node_order_is_never_sorted() -> None:
    """The one thing in this package that must not be canonicalized: a plan is
    a pipeline, and sorting it would reorder the computation."""
    plan = SemanticPlan(
        (
            Project(columns=("a",)),
            Scan(relation="m", grain="g"),
        )
    )

    assert plan.shape == ("project", "scan")


# ....................... #
# The branch join — S-0055/phasing (P-1)


def _branch(relation: str, measure: str, keys: int = 1, prefix: str = "d") -> SemanticPlan:
    proof = Proof(
        rule="R008",
        conclusion=SemanticJudgement("ServedAtGrain", (("mart", relation),)),
        facts=(
            SemanticFact(
                source=f"mart:{relation}.{measure}",
                provenance=Provenance.DECLARED,
                statement=f"{measure} is a measure of {relation}",
            ),
        ),
    )

    return SemanticPlan(
        (
            Scan(relation=relation, grain=relation),
            Aggregate(
                input_grain=relation,
                output_grain=relation,
                measures=(measure,),
                dimensions=tuple(f"{prefix}{index}" for index in range(keys)),
                proof=proof,
            ),
        )
    )


def _joined(relation: str, measure: str, keys: int = 1) -> JoinBranch:
    """A branch and its own names for the join keys — what the node needs to
    check that it aggregated to *those* columns rather than to as many."""

    return JoinBranch(
        plan=_branch(relation, measure, keys=keys),
        keys=tuple(f"d{index}" for index in range(keys)),
    )


def _r010(branches: tuple[JoinBranch, ...]) -> Proof:
    return Proof(
        rule="R010",
        conclusion=SemanticJudgement("UniqueAtGrain", (("keys", "region"),)),
        facts=tuple(
            SemanticFact(
                source=f"branch:{index}",
                provenance=Provenance.DERIVED,
                statement="aggregated to the requested grain before the join",
            )
            for index, _branch in enumerate(branches)
        ),
    )


def test_a_join_needs_at_least_two_branches() -> None:
    """One branch is a plan, and a join node wrapped around it would claim a
    composition that composes nothing; zero is a join over nothing that
    `check` would then report as authorized."""
    with pytest.raises(ValueError, match="at least two branches"):
        JoinAggregates(keys=("region",), branches=(_joined("orders", "ship"),))


def test_a_join_without_a_proof_is_invalid_ir() -> None:
    """S-0055/D-2 through S-0054/D-2: "each side is unique at the key" is
    the whole reason the output is not a fan-out, so a join that does not say
    so on some authority is invalid rather than merely unexplained."""
    branches = (_joined("orders", "ship"), _joined("order_items", "disc"))

    with pytest.raises(ValueError, match="without a closed proof"):
        SemanticPlan((JoinAggregates(keys=("region",), branches=branches), Project()))


def test_a_join_whose_proof_rests_on_an_open_leaf_is_invalid_ir() -> None:
    """Closed, not merely present — the same rule the aggregate is held to.
    A uniqueness resting on a leaf nothing closes is a derivation nobody
    stands behind, and reading the field for its existence instead of its
    content is how it passes."""
    branches = (_joined("orders", "ship"), _joined("order_items", "disc"))
    open_proof = Proof(
        rule="R010",
        conclusion=SemanticJudgement("UniqueAtGrain", (("keys", "region"),)),
        facts=(
            SemanticFact(
                source="branch:orders",
                provenance=Provenance.INFERRED_HEURISTIC,
                statement="looks unique in the data we have",
            ),
        ),
    )

    with pytest.raises(ValueError, match="without a closed proof"):
        SemanticPlan(
            (JoinAggregates(keys=("region",), branches=branches, proof=open_proof), Project())
        )


def test_the_plan_s_proofs_reach_into_its_branches() -> None:
    """A composed plan's authorization is mostly *inside* it. Counting the
    proofs of a two-branch plan and finding one would say the branches rest on
    nothing."""
    branches = (_joined("orders", "ship"), _joined("order_items", "disc"))
    plan = SemanticPlan(
        (
            JoinAggregates(keys=("region",), branches=branches, proof=_r010(branches)),
            Project(columns=("region", "ship", "disc")),
        )
    )

    assert [proof.rule for proof in plan.proofs] == ["R010", "R008", "R008"]


def test_the_branches_are_reordered_with_the_keys() -> None:
    """Entry `i` of a branch is that branch's name for key `i`, so sorting the
    keys alone breaks the pairing — silently, because both sides still have
    the right *number* of entries and the aggregate check compares them
    sorted. A target lowering such a plan joins the wrong columns.

    Asserted through the node rather than through its builder: the pairing is
    a property of the value, and a caller constructing one directly has to get
    it too.
    """
    branches = (
        JoinBranch(plan=_branch("orders", "ship", keys=2), keys=("d1", "d0")),
        JoinBranch(plan=_branch("order_items", "disc", keys=2, prefix="e"), keys=("e1", "e0")),
    )
    node = JoinAggregates(keys=("tier", "signed_up"), branches=branches)

    assert node.keys == ("signed_up", "tier")
    # `signed_up` sorted to the front, so each branch's name for it comes too.
    assert [branch.keys for branch in node.branches] == [("d0", "d1"), ("e0", "e1")]


def test_the_join_keys_are_canonicalized() -> None:
    """Sorted like every other IR collection (S-0020): the keys name a set
    of columns, and two runs that wrote them in different orders would
    serialize two different plans for one decision."""
    branches = (_joined("orders", "ship", keys=2), _joined("order_items", "disc", keys=2))
    node = JoinAggregates(keys=("region", "day"), branches=branches, proof=_r010(branches))

    assert node.keys == ("day", "region")


def _bare(kind: str) -> object:
    """One node of each kind, with no proof, otherwise minimally valid."""

    branches = (_joined("orders", "ship"), _joined("order_items", "disc"))
    made: dict[str, object] = {
        "Aggregate": Aggregate(input_grain="order", output_grain="order", measures=("ship",)),
        "Compute": Compute(outputs=(("aov", "revenue / orders"),), inputs=("orders", "revenue")),
        "Filter": Filter(predicates=()),
        "JoinAggregates": JoinAggregates(keys=("region",), branches=branches),
        "Offset": Offset(
            reads=(("revenue_yoy", "prior", "revenue", "1 year earlier"),), over="sold_day"
        ),
        "Project": Project(columns=()),
        "ReadVersions": ReadVersions(
            entity="customer", at="2024-06-01T00:00:00", keys=("customer_id",), attributes=()
        ),
        "Reduce": Reduce(
            output_grain="order", over="as_of_day", rule="last", measures=("stock",)
        ),
        "Scan": Scan(relation="m", grain="order"),
        "Window": Window(
            measures=("rolling",), over="sold_day", frame="trailing 7 days", period_agg="last"
        ),
    }

    return made[kind]


def _plan_around(node: object) -> tuple[object, ...]:
    """`node` in the smallest plan that reaches `check` for it.

    A `JoinAggregates` stands alone; everything else that claims sits after an
    aggregate, because `check` refuses a compute, window or offset that runs
    before anything is reduced — and that refusal would mask the one under
    test.
    """

    if isinstance(node, JoinAggregates):
        return (node, Project(columns=("region",)))

    if isinstance(node, Aggregate):
        return (Scan(relation="m", grain="order"), node, Project(columns=()))

    return (
        Scan(relation="m", grain="order"),
        Aggregate(
            input_grain="order",
            output_grain="order",
            measures=("ship",),
            proof=_CLOSED,
        ),
        node,
        Project(columns=()),
    )


#: Every node kind, and whether it claims. Written out so that adding one to
#: `PlanNode` without deciding its authorization fails the test below.
_CLAIMS: Final = {
    "Aggregate": True,
    "Compute": True,
    "Filter": False,
    "JoinAggregates": True,
    "Offset": True,
    "Project": False,
    "ReadVersions": True,
    "Reduce": True,
    "Scan": False,
    "Window": True,
}


def test_every_node_answers_whether_it_claims() -> None:
    """The authorization rule reads a property of the node rather than a list
    of node types kept in step by hand. A membership test over a closed
    vocabulary is right until the vocabulary gains a member, and the member it
    silently exempts is the one nobody remembered to add.

    **This test was that list.** It named the original five and went on passing
    while four more nodes landed, so a node shipping with `claims = False`
    would have been exempt from proof permanently and invisibly — which is what
    S-0071/D-3 is `LOCKED` about and what §9 says review should look for
    first. It is now read off `PlanNode` itself: a tenth member fails here
    until somebody decides what it claims.
    """

    members = {member.__name__ for member in get_args(PlanNode)}

    assert members == set(_CLAIMS), "a node kind was added or removed without deciding its claim"


@pytest.mark.parametrize("kind", sorted(_CLAIMS))
def test_a_claiming_node_needs_a_closed_proof(kind: str) -> None:
    """`claims` is not a label — it is what `check` reads, so a node that
    claims and carries no closed proof must not construct inside a plan.

    Parametrized over the vocabulary rather than over the ones that were
    remembered: the previous version of this file asserted it for `Aggregate`
    alone, which is why four nodes could have declared `claims = False` with
    nothing to notice.
    """

    node = _bare(kind)

    # Against the table, not against the node. Gating the check on
    # `node.claims` would let a node that lies about it skip its own test —
    # rebuilding, one level down, the hole this test exists to close.
    assert node.claims is _CLAIMS[kind], f"{kind} disagrees with the decided vocabulary"

    if not _CLAIMS[kind]:
        return

    with pytest.raises(ValueError, match="without a closed proof"):
        SemanticPlan(_plan_around(node))


def test_a_composed_plan_serializes_its_branches() -> None:
    """The document is the plan, and a target lowering it needs the branches
    rather than a count of them."""
    branches = (_joined("orders", "ship"), _joined("order_items", "disc"))
    plan = SemanticPlan(
        (
            JoinAggregates(keys=("region",), branches=branches, proof=_r010(branches)),
            Project(columns=("region", "ship", "disc")),
        )
    )
    document = plan.document()["nodes"][0]

    assert document["node"] == "join_aggregates"
    assert [branch["nodes"][0]["relation"] for branch in document["branches"]] == [
        "orders",
        "order_items",
    ]
    assert [branch["keys"] for branch in document["branches"]] == [["d0"], ["d0"]]
    assert plan.serialize() == plan.serialize()


def test_a_branch_that_does_not_aggregate_cannot_enter_a_join() -> None:
    """R010's content is structural — one row per key *because of* the
    aggregate beneath — so a branch without one makes the sentence false while
    the proof beside it still reads as closed. The node requires the structure
    it claims, or the claim is decoration.
    """
    scan_only = JoinBranch(
        plan=SemanticPlan((Scan(relation="orders", grain="order"), Project(columns=("a",)))),
        keys=("d0",),
    )

    with pytest.raises(ValueError, match="do not end in an aggregate"):
        JoinAggregates(keys=("region",), branches=(scan_only, _joined("order_items", "disc")))


def test_a_branch_aggregating_to_the_wrong_number_of_keys_cannot_enter_a_join() -> None:
    """Two keys and a branch grouped by one is a branch with several rows per
    result-grain key, which is the multiplicity the split was supposed to
    remove."""
    branches = (_joined("orders", "ship"), _joined("order_items", "disc"))

    with pytest.raises(ValueError, match="do not end in an aggregate"):
        JoinAggregates(keys=("region", "day"), branches=branches)


def test_a_branch_grouped_by_other_columns_of_the_same_width_cannot_enter_a_join() -> None:
    """Counting columns is not identity. A branch grouped by two unrelated
    columns counts the same as one grouped by the keys, and the join would
    match rows that share nothing — so the node compares the branch's own
    names for the keys against what its last aggregate grouped by.
    """
    elsewhere = JoinBranch(plan=_branch("orders", "ship", keys=1), keys=("somewhere_else",))

    with pytest.raises(ValueError, match="do not end in an aggregate"):
        JoinAggregates(keys=("region",), branches=(elsewhere, _joined("order_items", "disc")))


def test_a_branch_that_re_aggregates_after_reaching_the_keys_cannot_enter_a_join() -> None:
    """The *last* aggregate decides the branch's output. An aggregate to the
    keys followed by one to a coarser grain leaves a relation unique at
    neither, and reading any aggregate would accept it.
    """
    rolled = _branch("orders", "ship", keys=1)
    twice = JoinBranch(
        plan=SemanticPlan(
            (
                *rolled.nodes,
                Aggregate(
                    input_grain="orders",
                    output_grain="orders",
                    measures=("ship",),
                    dimensions=(),
                    proof=rolled.proofs[0],
                ),
            )
        ),
        keys=("d0",),
    )

    with pytest.raises(ValueError, match="do not end in an aggregate"):
        JoinAggregates(keys=("region",), branches=(twice, _joined("order_items", "disc")))


def test_a_composed_plan_is_not_stated_when_a_branch_cannot_be() -> None:
    """`None` propagates rather than being worked around. A join whose
    branches are only partly expressible would document one half of what the
    query computes, and half a plan reads as a whole one — which is what
    `QueryPlan.semantic` being optional is for.
    """
    from bloomery.planner.semantic_plan import compose

    assert compose([(None, ("d0",)), (_branch("orders", "ship"), ("d0",))], ("region",), ("ship",)) is None



def test_the_window_rule_and_the_rollup_refusal_agree() -> None:
    """R016's terminal half, checked against the place that already enforces it.

    The rule says a cumulative metric's result may not be rolled further — a
    trailing 7-day total summed across weeks counts each day up to seven times.
    That is not an assertion this module can make true; what makes it true is
    the rollup lowering, which refuses a rollup carrying a `cumulative:` measure
    (S-0065/D-5). Two parts of the system have to agree about one fact, and
    this is the test that notices when they stop.

    Driven rather than read: an earlier version of this asserted that the
    string "cumulative" appeared in the lowering's source, which would have
    passed against a comment.

    It is here rather than in the corpus deliberately. The semantic corpus
    admits cases where the SQL is valid and the *number* is wrong; a cumulative
    metric is answered correctly today, so a case written for it would be
    admitted for the wrong reason and dilute what the corpus proves
    (logs/T-0037.md).
    """

    from bloomery import build_project_ir, load_project
    from bloomery.errors import GuardrailError
    from bloomery.semantic import RULES

    assert "not rolled further" in RULES["R016"].summary

    sources = {
        "entity_model": """\
spec_version: 1
entities:
  order_item:
    grain: one row per line
    key: [order_id, line_no]
    fields:
      order_id: {type: string, required: true}
      line_no: {type: int, required: true}
      amount: {type: "decimal(12,2)"}
      order_date: {type: date}
""",
        "mapping_items": """\
mapping_version: 1
source: src__items
target: order_item
key:
  order_id: {from: "$.oid", transform: [to_string]}
  line_no: {from: "$.line", transform: [to_int]}
fields:
  amount: {from: "$.amount"}
  order_date: {from: "$.od", transform: [{parse_date: ISO8601}]}
""",
        "metrics": """\
metrics_version: 1
metrics:
  rolling_revenue:
    grain: order_item
    additivity: additive
    agg: sum
    expr: "amount"
    cumulative: {window: 7 days}
""",
        "marts": """\
marts_version: 1
marts:
  items:
    grain: order_item
    base: order_item
    flatten:
      - {date: order_date, role: ordered}
    measures: [rolling_revenue]
rollups:
  monthly:
    of: items
    keep: [ordered_month]
    measures: [rolling_revenue]
""",
    }

    with pytest.raises(GuardrailError) as excinfo:
        build_project_ir(load_project(sources))

    assert "cumulative" in str(excinfo.value)


def test_an_offset_input_is_read_at_a_shifted_range() -> None:
    """`revenue_yoy` reads `revenue` now and `revenue` a year earlier and
    subtracts. The second read is not a column of the relation the expression
    runs over, which is why `Compute` alone could not state it and the request
    had no plan at all — the last shape D1 was waiting on.

    What the node states is the *declared shift*, not the join that renders it.
    MetricFlow lowers this by joining the measure to the time spine at a
    shifted date under a full outer join; a plan naming that would be stating
    how the SQL is spelled rather than what is computed (S-0054/D-4).
    """

    planner = make_planner()
    query = planner.plan(
        fixture_ir("period_over_period"),
        MetricRequest(metrics=("revenue_yoy",), dimensions=("day",)),
        dialect="duckdb",
    )

    assert query.semantic is not None
    assert query.semantic.shape == ("scan", "filter", "aggregate", "offset", "compute", "project")

    (offset,) = [node for node in query.semantic.nodes if isinstance(node, Offset)]
    assert offset.reads == (("revenue_yoy", "prior", "revenue", "1 year earlier"),)
    assert (proof := offset.proof) is not None
    assert proof.rule == "R017"

    # R017 closes on `absent`, never zero: a missing prior period and one that
    # really summed to nothing are different answers.
    assert ("gaps", "absent") in proof.conclusion.operands



def test_an_offset_read_beneath_a_computed_input_is_still_stated() -> None:
    """A metric computed from `revenue_yoy` reads `revenue` a year earlier
    too, one level down. The plan computes `revenue_yoy` as a level of its
    own, so the shifted read beneath it belongs in the plan as well: the
    Offset node, its R017 proof and the ordering check all hang off it."""

    ir = variant_ir(
        "period_over_period",
        metrics=(
            "  # The offset's other form",
            "  yoy_doubled:\n"
            "    additivity: non_additive\n"
            "    derived:\n"
            '      expr: "2 * yoy"\n'
            "      inputs:\n"
            "        yoy: {metric: revenue_yoy}\n"
            "\n"
            "  # The offset's other form",
        ),
    )
    query = make_planner().plan(
        ir, MetricRequest(metrics=("yoy_doubled",), dimensions=("day",)), dialect="duckdb"
    )

    assert query.semantic is not None
    (offset,) = [node for node in query.semantic.nodes if isinstance(node, Offset)]
    assert offset.reads == (("revenue_yoy", "prior", "revenue", "1 year earlier"),)

def test_every_metric_of_a_fixture_carries_a_plan() -> None:
    """D1's criterion, asserted rather than typed.

    `QueryPlan.semantic` is non-optional, so this cannot fail by returning
    `None` — a dataclass does not enforce its annotations, and the guard at the
    call site raises instead. What this pins is that the guard never fires:
    every metric of the fixture that exercises all five shapes is answered
    *and* stated.
    """

    ir = fixture_ir("period_over_period")
    planner = make_planner()

    for metric in ir.metrics:
        query = planner.plan(
            ir, MetricRequest(metrics=(metric.name,), dimensions=("day",)), dialect="duckdb"
        )
        assert query.semantic is not None, metric.name
        assert query.semantic.proofs, f"{metric.name} rests on no facts"


def test_two_metrics_may_use_one_alias_for_different_measures() -> None:
    """An alias is scoped to the metric that declares it (S-0050/D-1), so two
    `derived:` metrics may both call their offset input `prior` and mean
    different measures.

    Flattening them into one namespace produced `Offset(prior = orders …,
    prior = revenue …)` — a plan naming one alias twice, which a target cannot
    lower because the `Compute` expressions above reference `prior` and there
    is no longer one answer to which. The read carries its owning metric for
    that reason.
    """

    def yearly(name: str, measure: str) -> MetricIR:
        return MetricIR(
            name=name,
            grain="sale",
            additivity=Additivity.NON_ADDITIVE,
            agg=None,
            expr=None,
            ratio=None,
            semi_additive=None,
            derived=DerivedIR(
                expr=SqlExpr("current - prior"),
                inputs=(
                    MetricInputIR(alias="current", metric=measure),
                    MetricInputIR(
                        alias="prior",
                        metric=measure,
                        offset_window=TimeWindow(count=1, grain="year"),
                    ),
                ),
            ),
        )

    metrics = {m.name: m for m in (yearly("revenue_yoy", "revenue"), yearly("orders_yoy", "orders"))}
    reads = _shifted_reads(("revenue_yoy", "orders_yoy"), metrics)

    assert reads == (
        ("orders_yoy", "prior", "orders", "1 year earlier"),
        ("revenue_yoy", "prior", "revenue", "1 year earlier"),
    )

    # The pair that identifies a read is (metric, alias) — one alias alone does
    # not, which is the whole finding.
    assert len({(metric, alias) for metric, alias, _m, _s in reads}) == 2


def test_both_offset_forms_reach_the_plan() -> None:
    """`offset_window` and `offset_to_grain` are the two forms a derived input
    may declare (S-0050/D-2), and only the first was ever asserted.

    A sabotage that ignored `offset_to_grain` left every suite green: the
    metric still planned, because dropping the read simply produced no `Offset`
    node, and the aggregate beneath still carried its proof. A plan silently
    missing the shift is exactly the shape this node exists to prevent.
    """

    planner = make_planner()
    query = planner.plan(
        fixture_ir("period_over_period"),
        MetricRequest(
            metrics=("revenue_yoy", "revenue_vs_month_start"), dimensions=("day",)
        ),
        dialect="duckdb",
    )

    assert query.semantic is not None
    (offset,) = [node for node in query.semantic.nodes if isinstance(node, Offset)]

    assert offset.reads == (
        ("revenue_vs_month_start", "month_start", "revenue", "at the start of its month"),
        ("revenue_yoy", "prior", "revenue", "1 year earlier"),
    )


def test_an_offset_node_sorts_its_reads() -> None:
    """Sorted like every other IR collection (S-0020), and asserted on the
    node rather than trusted from its caller: `_shifted_reads` already sorts,
    so the node's own ordering is only reachable — and only observable —
    through a direct construction.
    """

    unsorted = Offset(
        reads=(
            ("revenue_yoy", "prior", "revenue", "1 year earlier"),
            ("orders_yoy", "prior", "orders", "1 year earlier"),
        ),
        over="sold_day",
    )

    assert unsorted.reads == (
        ("orders_yoy", "prior", "orders", "1 year earlier"),
        ("revenue_yoy", "prior", "revenue", "1 year earlier"),
    )


def test_a_scoped_filter_carries_at_least_one_predicate() -> None:
    """Naming the measures it narrows while narrowing nothing reads as a
    restricted measure and is not one — a plan a target lowers into the same
    answer while saying it did something else."""

    with pytest.raises(ValueError, match="restricts nothing while naming"):
        Filter(predicates=(), measures=("paid_revenue",))


def test_a_non_additive_metric_without_a_decomposition_is_not_statable() -> None:
    """The second condition `_measures_are_embedded` still checks, and the one
    its docstring claims is reachable only where the guardrail stage already
    refused — asserted rather than assumed, because `guaranteed` at the call
    site rests on it.

    A sabotage widening `_STATABLE` to every class left the suite green: no
    fixture carries such a metric on a mart, which is consistent with the claim
    and is not evidence for it.
    """

    ir = fixture_ir("period_over_period")
    metrics = {metric.name: metric for metric in ir.metrics}
    (mart,) = [m for m in ir.marts if "revenue" in m.measures]

    opaque = dataclasses.replace(
        metrics["revenue"],
        name="revenue",
        additivity=Additivity.NON_ADDITIVE,
        ratio=None,
        derived=None,
    )

    assert _measures_are_embedded(MetricRequest(metrics=("revenue",)), mart, metrics)
    assert not _measures_are_embedded(
        MetricRequest(metrics=("revenue",)), mart, {**metrics, "revenue": opaque}
    )


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        (
            Filter(predicates=("status = 'paid'",), measures=("revenue", "orders")),
            ("orders", "revenue"),
        ),
        (
            Reduce(
                output_grain="order", over="as_of_day", rule="last", measures=("b", "a")
            ),
            ("a", "b"),
        ),
        (
            Window(
                measures=("b", "a"),
                over="sold_day",
                frame="trailing 7 days",
                period_agg="last",
            ),
            ("a", "b"),
        ),
    ],
)  # fmt: skip
def test_every_node_sorts_the_measures_it_names(node: object, expected: tuple[str, ...]) -> None:
    """Sorted like every other IR collection (S-0020).

    Each of these canonicalizes in `__post_init__` and none was covered: the
    builders happen to hand them sorted input, so the lines only run through a
    direct construction — which is how a library caller reaches them, and how a
    plan's bytes would otherwise depend on a dict's iteration order.
    """

    assert node.measures == expected  # type: ignore[attr-defined]


def test_a_reduce_with_no_measures_is_refused() -> None:
    """Decided rather than inherited, and tested for the same reason the
    `Compute` and `Window` cases are: `check` reports a node reducing nothing
    as authorized, which is the shape of a proof resting on no facts."""

    with pytest.raises(ValueError, match="reduces nothing"):
        Reduce(output_grain="order", over="as_of_day", rule="last", measures=())


def test_an_offset_with_no_reads_is_refused() -> None:
    with pytest.raises(ValueError, match="shifts nothing"):
        Offset(reads=(), over="sold_day")


def test_a_windows_axis_is_a_date_role_not_the_first_dimension() -> None:
    """`ResolvedDimension.role` is set for a date-role bucket and `None` for a
    categorical one, and a request may list them in any order.

    Taking `dimensions[0]` recorded `status` as the ordering of a seven-day
    window whenever a caller asked for the category first — an axis nothing
    accumulates along, on a node whose whole job is to say what it accumulates
    along.
    """

    planner = make_planner()
    ir = fixture_ir("period_over_period")

    for dimensions in (("status", "day"), ("day", "status")):
        query = planner.plan(
            ir, MetricRequest(metrics=("revenue_trailing_7d",), dimensions=dimensions), dialect="duckdb"
        )
        assert query.semantic is not None
        (window,) = [n for n in query.semantic.nodes if isinstance(n, Window)]
        assert window.over == "sold_day", f"asked for {dimensions}"


def test_a_metric_with_two_shifted_inputs_keeps_both_facts() -> None:
    """`Proof` keeps one fact per `source`, so sourcing every read of one
    metric at `metric:{name}` collapsed them — and R017's proof then omitted a
    shifted read while still closing.

    The source is the read, not the metric.
    """

    reads = (
        ("revenue_swing", "prior", "revenue", "1 year earlier"),
        ("revenue_swing", "month_start", "revenue", "at the start of its month"),
    )
    proof = _read_at_a_shifted_range(reads, "sold_day")

    assert len(proof.facts) == 2
    assert {fact.source for fact in proof.facts} == {
        "metric:revenue_swing.prior",
        "metric:revenue_swing.month_start",
    }


def test_a_cumulative_metric_the_mart_stores_is_named_once() -> None:
    """The request's own metrics and the aggregate's measures overlap wherever
    a cumulative metric is itself stored, and neither the group nor `Window`
    deduplicates — so the node named it twice and `render()` and `serialize()`
    said so."""

    metrics = {metric.name: metric for metric in fixture_ir("period_over_period").metrics}

    assert _cumulative(("revenue_trailing_7d", "revenue_trailing_7d"), metrics) == (
        ("trailing 7 days", "last", ("revenue_trailing_7d",)),
    )


def test_a_request_filter_matching_a_metric_filter_stays_shared() -> None:
    """A request filter and a metric's own filter can render to the same text.

    The shared node was built by subtracting the per-metric predicates from the
    flat list, so an identical request filter was removed from it — leaving a
    plan saying `paid_revenue` alone was narrowed while the SQL narrowed every
    measure. Built from two sources now rather than by subtraction.
    """

    planner = make_planner()
    query = planner.plan(
        fixture_ir("period_over_period"),
        MetricRequest(
            metrics=("revenue", "paid_revenue"),
            dimensions=("day",),
            filters=(Predicate(dimension="status", op=Op.EQ, values=("paid",)),),
        ),
        dialect="duckdb",
    )

    assert query.semantic is not None
    assert _filters(query) == ("status = 'paid'",)
    assert _scoped(query) == {("paid_revenue",): ("status = 'paid'",)}


def test_resolving_leaves_answers_the_three_ways_it_can_fail() -> None:
    """`_leaves` walks a decomposition, and three of its exits only run on
    input the pipeline refuses before it gets here — so they are executed
    deliberately rather than called dead.

    * a **cycle**: `resolve` raises `CircularDerivation`, so the DAG that
      reaches a planner is acyclic. The guard bounds the walk anyway, for the
      reason coverage's does — a planner that hangs is worse than one that is
      wrong;
    * an **unknown** name: coverage refuses a metric no mart carries first;
    * a nested metric that **decomposes into nothing statable**: the additivity
      guardrail refuses a non-additive metric with no decomposition.
    """

    def stored(name: str) -> MetricIR:
        return MetricIR(
            name=name,
            grain="sale",
            additivity=Additivity.ADDITIVE,
            agg="sum",
            expr=SqlExpr("amount"),
            ratio=None,
            semi_additive=None,
        )

    def over(name: str, inner: str) -> MetricIR:
        return dataclasses.replace(
            stored(name),
            additivity=Additivity.NON_ADDITIVE,
            agg=None,
            expr=None,
            derived=DerivedIR(
                expr=SqlExpr("x + 1"), inputs=(MetricInputIR(alias="x", metric=inner),)
            ),
        )

    # A cycle: the walk stops rather than recurring forever.
    loop = {m.name: m for m in (over("a", "b"), over("b", "a"))}
    assert _leaves("a", loop) == ()

    # An unknown name, reached through a decomposition and asked for directly.
    assert _leaves("nope", {}) is None
    assert _leaves("a", {m.name: m for m in (over("a", "gone"),)}) == ("gone",)

    # A nested metric that decomposes into nothing statable.
    opaque = dataclasses.replace(stored("opaque"), additivity=Additivity.NON_ADDITIVE, agg=None, expr=None)
    nested = {m.name: m for m in (over("a", "mid"), over("mid", "opaque"), opaque)}
    assert _leaves("a", nested) == ("opaque",)

    # And the shape it exists for: two levels resolving to the stored measure.
    good = {m.name: m for m in (over("a", "mid"), over("mid", "revenue"), stored("revenue"))}
    assert _leaves("a", good) == ("revenue",)
