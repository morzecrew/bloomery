"""The grain model's eight cases (S-0017 (§6)), each as itself.

What every one of them is really asking is whether the closure admits exactly
the facts D3 (`LOCKED`) lists and nothing else: an entity's own key, a
``many_to_one`` or ``one_to_one`` read in a direction that preserves the
left grain, a historical hop that came back anchored, and composition over
those. The value of every proof S-0005 and S-0054 build on this is
exactly the weakest fact admitted here, so each admission is asserted
positively and each exclusion negatively — "it happens not to appear" and "it
is refused" are different results and only one of them survives a refactor.
"""

from __future__ import annotations

import pytest

from bloomery import semantic
from bloomery.errors import InvariantViolated
from bloomery.ir import Cardinality, ProjectIR, SCDKind
from bloomery.semantic import (
    BASIS_RULES,
    AsOfState,
    ColumnRef,
    DependencyBasis,
    GrainRef,
    RefusalReason,
    RollupContext,
    RollupProof,
    RollupRefusal,
    can_roll_up,
    closure,
    dependencies,
    grain_of,
    qualify_as_of,
)
from bloomery.semantic.closure import determination_closure
from support.grain_model import (
    ADDRESS,
    CUSTOMER,
    CUSTOMER_TIER,
    ITEM_ORDER,
    ORDER,
    ORDER_BILLING,
    ORDER_CUSTOMER,
    ORDER_ITEM,
    ORDER_LINES,
    ORDER_PROMO,
    ORDER_SHIPPING,
    ORDER_TIER,
    ORDER_TIER_SHIPPED,
    PROMO,
    entity,
    grain,
    project,
    relationship,
)

pytestmark = pytest.mark.unit


def determined(source, built) -> dict[ColumnRef, tuple[str, ...]]:
    """The closure as ``{ref: relationships of its first derivation}`` — the
    shape most of these cases assert against."""

    return {member.ref: member.derivations[0].relationships for member in closure(source, built)}


# ....................... #
# 1 — direct many_to_one closure


def test_a_many_to_one_carries_the_target_entity_into_the_closure() -> None:
    scope = project((ORDER, CUSTOMER), (ORDER_CUSTOMER,))
    reached = determined(grain("order", "order_id"), dependencies(scope))

    # Not merely the joined key: once `customer.customer_id` is determined the
    # whole of `customer` is, because a key determines its own entity. That
    # unfolding is the point of a closure rather than an edge lookup.
    assert reached[ColumnRef("customer", "customer_id")] == ("order_customer",)
    assert reached[ColumnRef("customer", "country")] == ("order_customer",)
    # An order's own columns come with no relationship traversed at all.
    assert reached[ColumnRef("order", "customer_id")] == ()


# ....................... #
# 2 — transitive many_to_one closure


def test_two_many_to_one_hops_compose() -> None:
    scope = project((ORDER_ITEM, ORDER, CUSTOMER), (ITEM_ORDER, ORDER_CUSTOMER))
    reached = determined(grain("order_item", "order_id", "line_id"), dependencies(scope))

    assert reached[ColumnRef("customer", "country")] == ("item_order", "order_customer")


def test_a_transitive_member_carries_the_whole_chain_not_a_boolean() -> None:
    """D6: closure output carries a derivation per member.

    Asserted on the *steps* rather than on the relationship names, because
    S-0005 builds a proof tree out of these and S-0056 pins a case to the
    rule that decided it — a chain that named its relationships but lost which
    dependency each hop used would satisfy the sentence and not the documents
    that depend on it.
    """
    scope = project((ORDER_ITEM, ORDER, CUSTOMER), (ITEM_ORDER, ORDER_CUSTOMER))
    reached = {
        member.ref: member for member in closure(grain("order_item", "order_id", "line_id"), dependencies(scope))
    }
    country = reached[ColumnRef("customer", "country")].derivations[0]

    # No step unfolding `order`: the hop out of it needs only `order.order_id`,
    # which the first hop already determined. A derivation carries the
    # dependencies it *used*, so a redundant unfold would be a step that
    # proves nothing.
    assert [step.basis for step in country.steps] == [
        DependencyBasis.MANY_TO_ONE,  # order_item -> order
        DependencyBasis.MANY_TO_ONE,  # order -> customer
        DependencyBasis.ENTITY_KEY,  # unfold customer
    ]
    assert country.steps[-1].dependent == ColumnRef("customer", "country")


# ....................... #
# 3 — one_to_many does not enter the closure in the unsafe direction


def test_a_one_to_many_carries_no_dependency_in_the_declared_direction() -> None:
    scope = project((ORDER, ORDER_ITEM), (ORDER_LINES,))
    reached = determined(grain("order", "order_id"), dependencies(scope))

    # An order does not determine its lines: the relation holds many, and
    # admitting the edge here is exactly the fan-out D3 refuses.
    assert ColumnRef("order_item", "line_id") not in reached
    assert ColumnRef("order_item", "quantity") not in reached


def test_the_same_one_to_many_read_inversely_is_a_many_to_one() -> None:
    """D3 excludes ``one_to_many`` *in the preserving direction*, and §6 asks
    for exactly that asymmetry. Reading it the other way is not a second rule:
    a line determines its order, which is what a foreign key means, and
    :mod:`bloomery.guardrails.grain` already reads a relationship inversely
    this way."""
    scope = project((ORDER, ORDER_ITEM), (ORDER_LINES,))
    reached = determined(grain("order_item", "order_id", "line_id"), dependencies(scope))

    assert reached[ColumnRef("order", "customer_id")] == ("order_lines",)


def test_a_one_to_many_is_reported_as_the_edge_that_blocked_the_path() -> None:
    scope = project((ORDER, ORDER_ITEM), (ORDER_LINES,))
    answer = can_roll_up(grain("order", "order_id"), grain("order_item", "order_id", "line_id"), scope)

    assert isinstance(answer, RollupRefusal)
    # Refinement, not "cardinality expanding": a measure at order grain moved
    # onto order_item is D2's forbidden move, and reporting the fan-out edge
    # would send the author to correct a `cardinality:` that is already right.
    assert answer.reason is RefusalReason.REFINEMENT


# ....................... #
# 4 and 5 — SCD2 without and with an anchor


def test_an_unanchored_type2_hop_establishes_no_dependency() -> None:
    scope = project((ORDER, CUSTOMER_TIER), (ORDER_TIER,))
    built = dependencies(scope)

    assert ColumnRef("customer_tier", "tier") not in determined(grain("order", "order_id"), built)
    assert [(e.relationship, e.state) for e in built.blocked] == [
        ("order_tier", AsOfState.UNANCHORED)
    ]


def test_a_type2_hop_anchored_on_a_temporal_column_does() -> None:
    scope = project((ORDER, CUSTOMER_TIER), (ORDER_TIER,))
    context = RollupContext((("order_tier", "ordered_at"),))
    reached = determined(grain("order", "order_id"), dependencies(scope, context))

    assert reached[ColumnRef("customer_tier", "tier")] == ("order_tier",)


@pytest.mark.parametrize(
    ("anchor", "state"),
    [
        ("shipping", AsOfState.ANCHOR_NOT_TEMPORAL),
        ("no_such_column", AsOfState.ANCHOR_UNKNOWN),
    ],
)
def test_an_anchor_that_does_not_qualify_leaves_the_hop_blocked(anchor: str, state: AsOfState) -> None:
    """An anchor is compared against a validity interval, so it has to exist
    and it has to order against one. Neither is a formality: a string compared
    to an interval bound is a comparison an engine performs happily and
    answers wrongly."""
    scope = project((ORDER, CUSTOMER_TIER), (ORDER_TIER,))
    built = dependencies(scope, RollupContext((("order_tier", anchor),)))

    assert ColumnRef("customer_tier", "tier") not in determined(grain("order", "order_id"), built)
    assert [(e.relationship, e.state) for e in built.blocked] == [("order_tier", state)]


def test_an_anchor_on_a_relation_that_keeps_no_versions_is_refused() -> None:
    """Not ignored. There is no version to read as of, so the anchor names a
    reading that does not exist — accepted quietly it would be a predicate
    against columns the relation does not have."""
    scope = project((ORDER, CUSTOMER), (ORDER_CUSTOMER,))
    built = dependencies(scope, RollupContext((("order_customer", "ordered_at"),)))

    assert [(e.relationship, e.state) for e in built.blocked] == [
        ("order_customer", AsOfState.ANCHOR_ON_CURRENT)
    ]


def test_an_anchor_without_history_is_not_reported_as_unqualified_history() -> None:
    """The two are different repairs and only one of them mentions `scd:`.
    Calling this "unqualified historical" names history the model does not
    have and sends the author to a declaration that is correct as it stands.
    """
    scope = project((ORDER, CUSTOMER), (ORDER_CUSTOMER,))
    answer = can_roll_up(
        grain("order", "order_id"),
        grain("customer", "customer_id"),
        scope,
        RollupContext((("order_customer", "ordered_at"),)),
    )

    assert isinstance(answer, RollupRefusal)
    assert answer.reason is RefusalReason.ANCHOR_WITHOUT_HISTORY
    assert [e.state for e in answer.blocked] == [AsOfState.ANCHOR_ON_CURRENT]


def test_two_anchors_for_one_relationship_are_refused_not_resolved() -> None:
    """Sorting them and taking the first is a silent choice between two
    readings of one join. Repeating the same anchor is not a conflict."""
    assert RollupContext((("r", "ordered_at"), ("r", "ordered_at"))).anchors == (
        ("r", "ordered_at"),
    )

    with pytest.raises(InvariantViolated, match="anchored more than once"):
        RollupContext((("r", "shipped_at"), ("r", "ordered_at")))


def test_the_unanchored_hop_is_named_as_the_reason_the_rollup_failed() -> None:
    scope = project((ORDER, CUSTOMER_TIER), (ORDER_TIER,))
    answer = can_roll_up(grain("order", "order_id"), grain("customer_tier", "customer_id"), scope)

    assert isinstance(answer, RollupRefusal)
    assert answer.reason is RefusalReason.UNQUALIFIED_HISTORICAL
    # A missing anchor and a missing relationship are opposite repairs, so the
    # refusal names the edge rather than reporting the absence of a path.
    assert [e.relationship for e in answer.blocked] == ["order_tier"]


def test_a_refusal_names_only_the_edges_that_are_holding_this_question() -> None:
    """`DependencySet.blocked` is project-wide, and a refusal that passes it
    through reports a relationship from an unrelated corner of the graph as
    the blocker. Both halves are asserted on the whole corpus, because that is
    where the wrong edge is available to be reported.
    """
    from support.grain_model import CORPUS

    historical = can_roll_up(
        grain("order", "order_id"), grain("customer_tier", "customer_id"), CORPUS
    )
    assert isinstance(historical, RollupRefusal)
    # `visit_session` is blocked for the same reason and sits in a component
    # this question never touches.
    assert [e.relationship for e in historical.blocked] == ["order_tier"]

    expanding = can_roll_up(grain("order", "order_id"), grain("promo", "promo_id"), CORPUS)
    assert isinstance(expanding, RollupRefusal)
    # `order_lines` is a fan-out edge on the same *component* — reachable on a
    # walk to `promo` and on no route to it. Only `order_promo` is the reason.
    assert [e.relationship for e in expanding.blocked] == ["order_promo"]


# ....................... #
# 6 — composite determinant equality is order-independent


def test_a_composite_grain_compares_structurally_not_by_authored_order() -> None:
    assert grain("order_item", "order_id", "line_id") == grain("order_item", "line_id", "order_id")
    assert hash(grain("order_item", "order_id", "line_id")) == hash(
        grain("order_item", "line_id", "order_id")
    )
    # Canonicalized on construction rather than refused, so there is no way to
    # hold an instance whose equality is wrong (§5.7).
    assert grain("order_item", "line_id", "order_id").determinants == (
        ColumnRef("order_item", "line_id"),
        ColumnRef("order_item", "order_id"),
    )


def test_a_composite_grain_is_not_a_concatenated_string() -> None:
    """§5.7. Two determinants whose names concatenate to the same text are
    different grains — the failure a string identity would produce silently."""
    assert grain("e", "ab", "c") != grain("e", "a", "bc")


def test_an_entity_key_determines_through_the_whole_composite_and_not_half_of_it() -> None:
    scope = project((ORDER_ITEM, ORDER), (ITEM_ORDER,))
    built = dependencies(scope)

    # `order_id` alone is not `order_item`'s grain, so it unfolds nothing.
    assert ColumnRef("order_item", "quantity") not in determined(grain("order_item", "order_id"), built)
    assert ColumnRef("order_item", "quantity") in determined(
        grain("order_item", "order_id", "line_id"), built
    )


# ....................... #
# A historical entity's own grain (§5.3, D4)


def test_a_versioned_entity_s_key_determines_nothing_of_its_own() -> None:
    """The business key of an `scd: type2` relation selects a *set* of
    versions, not a row — the same fact `HistoricalFanout` refuses on a mart's
    base, read about the entity rather than about a join onto it.

    Admitting it is a false *proof*: `customer_tier.tier` would be reported as
    determined, with an empty derivation, and every rollup built on that is a
    number computed from however many versions the key happens to have.
    """
    built = dependencies(project((CUSTOMER_TIER,)))
    reached = determined(grain("customer_tier", "customer_id"), built)

    assert ColumnRef("customer_tier", "tier") not in reached
    assert list(reached) == [ColumnRef("customer_tier", "customer_id")]


def test_a_rollup_out_of_a_versioned_grain_is_refused() -> None:
    scope = project((ORDER, CUSTOMER_TIER), (ORDER_TIER,))
    answer = can_roll_up(
        grain("customer_tier", "customer_id"), grain("order", "order_id"), scope
    )

    assert isinstance(answer, RollupRefusal)
    assert answer.reason is RefusalReason.HISTORICAL_GRAIN
    assert answer.unreached == (ColumnRef("customer_tier", "customer_id"),)


def test_an_anchored_hop_determines_the_whole_version_row() -> None:
    """The other side of it, and why the rule above is not simply "historical
    entities are unreachable": an as-of anchor picks one version, so the hop
    determines the target's columns outright. That is the only way they enter
    a closure — the entity's own key cannot do it for them.
    """
    scope = project((ORDER, CUSTOMER_TIER), (ORDER_TIER,))
    built = dependencies(scope, RollupContext((("order_tier", "ordered_at"),)))
    reached = determined(grain("order", "order_id"), built)

    assert reached[ColumnRef("customer_tier", "tier")] == ("order_tier",)
    assert all(
        dep.basis is DependencyBasis.AS_OF
        for dep in built.dependencies
        if dep.dependent.entity == "customer_tier"
    )


def test_two_hops_over_one_join_read_at_different_instants_are_two_routes() -> None:
    """A tier as of the order date and a tier as of the ship date are two
    numbers. The two hops join identical columns, so a route compared on its
    columns alone collapses them — and the collapse produces a `RollupProof`,
    which is the worst answer this compiler can give.
    """
    scope = project((ORDER, CUSTOMER_TIER), (ORDER_TIER, ORDER_TIER_SHIPPED))
    context = RollupContext(
        (("order_tier", "ordered_at"), ("order_tier_shipped", "shipped_at"))
    )
    answer = can_roll_up(
        grain("order", "order_id"), grain("customer_tier", "customer_id"), scope, context
    )

    assert isinstance(answer, RollupRefusal)
    assert answer.reason is RefusalReason.AMBIGUOUS_PATH


# ....................... #
# Ambiguity (§9) — the case a role-playing dimension produces


def test_two_routes_onto_one_entity_are_ambiguous() -> None:
    scope = project((ORDER, ADDRESS), (ORDER_BILLING, ORDER_SHIPPING))
    reached = {member.ref: member for member in closure(grain("order", "order_id"), dependencies(scope))}
    city = reached[ColumnRef("address", "city")]

    assert city.ambiguous
    assert sorted(d.relationships for d in city.derivations) == [
        ("order_billing",),
        ("order_shipping",),
    ]

    answer = can_roll_up(grain("order", "order_id"), grain("address", "address_id"), scope)
    assert isinstance(answer, RollupRefusal)
    assert answer.reason is RefusalReason.AMBIGUOUS_PATH


def test_one_relationship_declared_in_both_directions_is_one_meaning() -> None:
    """The counter-case, and the reason a derivation is compared on its joined
    columns rather than on its relationship names: ``item_order`` and the
    inverse reading of ``order_lines`` join ``order_id`` to ``order_id`` both
    times. Two names, one route — reporting it as ambiguous would refuse a
    perfectly ordinary model."""
    scope = project((ORDER_ITEM, ORDER, CUSTOMER), (ITEM_ORDER, ORDER_LINES, ORDER_CUSTOMER))
    answer = can_roll_up(
        grain("order_item", "order_id", "line_id"), grain("customer", "customer_id"), scope
    )

    assert isinstance(answer, RollupProof)


# ....................... #
# The rollup question itself (§5.4, §5.5, §9)


def test_a_rollup_to_a_coarser_grain_is_proven_with_one_derivation_per_determinant() -> None:
    scope = project((ORDER_ITEM, ORDER, CUSTOMER), (ITEM_ORDER, ORDER_CUSTOMER))
    answer = can_roll_up(
        grain("order_item", "order_id", "line_id"), grain("customer", "customer_id"), scope
    )

    assert isinstance(answer, RollupProof)
    assert [member.ref for member in answer.determinants] == [ColumnRef("customer", "customer_id")]
    assert answer.determinants[0].derivations[0].relationships == ("item_order", "order_customer")


def test_the_question_is_directional_and_not_reachability() -> None:
    """D5. The same two grains, the same single edge between them, and
    opposite answers — which is what "directional" has to mean if it is to
    stop anything."""
    scope = project((ORDER, CUSTOMER), (ORDER_CUSTOMER,))
    order, customer = grain("order", "order_id"), grain("customer", "customer_id")

    assert isinstance(can_roll_up(order, customer, scope), RollupProof)
    assert isinstance(can_roll_up(customer, order, scope), RollupRefusal)


def test_refinement_is_refused_even_though_the_join_exists(  ) -> None:
    """D2 (`LOCKED`), the guarantee the whole sequence rests on. The join is
    right there and SQL would produce the rows; the number would be plausible
    and wrong."""
    scope = project((ORDER_ITEM, ORDER), (ITEM_ORDER,))
    answer = can_roll_up(
        grain("order", "order_id"), grain("order_item", "order_id", "line_id"), scope
    )

    assert isinstance(answer, RollupRefusal)
    assert answer.reason is RefusalReason.REFINEMENT
    # Neither half of the composite is reached: `item_order` points the other
    # way, and nothing determines a line from its order.
    assert answer.unreached == (
        ColumnRef("order_item", "line_id"),
        ColumnRef("order_item", "order_id"),
    )


def test_two_unrelated_entities_have_no_functional_path() -> None:
    scope = project((ORDER, ADDRESS))
    answer = can_roll_up(grain("order", "order_id"), grain("address", "address_id"), scope)

    assert isinstance(answer, RollupRefusal)
    assert answer.reason is RefusalReason.NO_FUNCTIONAL_PATH


def test_a_path_that_only_exists_through_a_fan_out_edge_says_so() -> None:
    """The one shape that is genuinely cardinality-expanding rather than a
    refinement: the ``one_to_many`` joins on ``region``, which is neither
    side's key, so an order does not determine its promos and a promo does not
    determine its orders. The entities *are* related, and saying "no
    functional path" would send the author looking for a relationship that is
    already declared.
    """
    scope = project((ORDER, PROMO), (ORDER_PROMO,))
    answer = can_roll_up(grain("order", "order_id"), grain("promo", "promo_id"), scope)

    assert isinstance(answer, RollupRefusal)
    assert answer.reason is RefusalReason.CARDINALITY_EXPANDING
    assert [e.relationship for e in answer.blocked] == ["order_promo"]


def test_a_one_to_many_onto_the_left_key_is_a_refinement_not_a_fan_out_report() -> None:
    """The sibling case, and why the two are asked in this order. Here the
    ``via`` lands on the left entity's key, so the right side *does* determine
    the left — the relationship is fine and the request is the forbidden move.
    """
    scope = project((ORDER, ORDER_ITEM), (ORDER_LINES,))
    answer = can_roll_up(
        grain("order", "order_id"), grain("order_item", "order_id", "line_id"), scope
    )

    assert isinstance(answer, RollupRefusal)
    assert answer.reason is RefusalReason.REFINEMENT


@pytest.mark.parametrize(
    "bad",
    [
        GrainRef(()),
        GrainRef((ColumnRef("nowhere", "id"),)),
        GrainRef((ColumnRef("order", "shipping"),)),
    ],
    ids=["empty", "unknown-entity", "not-a-key-column"],
)
def test_a_grain_this_project_cannot_place_is_refused_as_unknown(bad: GrainRef) -> None:
    """Unknown is not safe (the sequence's invariant): a grain naming an
    entity with no mapping, or a column that is not part of that entity's key,
    is refused rather than treated as reaching nothing."""
    scope = project((ORDER, CUSTOMER), (ORDER_CUSTOMER,))
    answer = can_roll_up(bad, grain("customer", "customer_id"), scope)

    assert isinstance(answer, RollupRefusal)
    assert answer.reason is RefusalReason.UNKNOWN_GRAIN


def test_a_grain_rolls_up_to_itself() -> None:
    scope = project((ORDER,))

    assert isinstance(
        can_roll_up(grain("order", "order_id"), grain("order", "order_id"), scope), RollupProof
    )


def test_an_entity_with_no_declared_key_contributes_nothing() -> None:
    """It determines nothing and is determined by nothing. A grain of no
    determinants would read as "determined by the empty set", i.e. by a
    constant — which is the one answer that is worse than no answer."""
    keyless = entity("keyless", (), ("a", "b"))
    built = dependencies(project((keyless, ORDER)))

    assert all(dep.dependent.entity != "keyless" for dep in built.dependencies)
    assert all(dep.determinant.determinants[0].entity != "keyless" for dep in built.dependencies)


def test_a_relationship_read_from_a_keyless_entity_contributes_nothing() -> None:
    """The other half of the keyless case, and the one a closure could get
    wrong quietly: the entity has no grain to be the determinant, so the hop
    has nothing to hang off — including in the *inverse* reading, where the
    keyless side is the one doing the determining."""
    keyless = entity("keyless", (), ("order_id",))
    forward = relationship(
        "keyless_order", "keyless", "order", Cardinality.MANY_TO_ONE, (("order_id", "order_id"),)
    )
    backward = relationship(
        "order_keyless", "order", "keyless", Cardinality.ONE_TO_MANY, (("order_id", "order_id"),)
    )

    for rel in (forward, backward):
        built = dependencies(project((keyless, ORDER), (rel,)))
        assert all(dep.via is None for dep in built.dependencies)


def test_an_unsorted_context_is_canonicalized_like_a_grain() -> None:
    """Same reason, same treatment (§5.7): a value whose equality depends on
    the order it was written in is one that compares wrongly somewhere."""
    context = RollupContext((("zed", "a"), ("alpha", "b")))

    assert context.anchors == (("alpha", "b"), ("zed", "a"))
    assert context == RollupContext((("alpha", "b"), ("zed", "a")))


def test_a_relationship_onto_an_entity_no_mapping_lowers_is_blocked_not_ignored() -> None:
    scope = ProjectIR(
        entities=(ORDER,),
        relationships=(relationship(
            "order_ghost", "order", "ghost", Cardinality.MANY_TO_ONE, (("customer_id", "id"),)
        ),),
    )
    built = dependencies(scope)

    assert [(e.relationship, e.reason) for e in built.blocked] == [
        ("order_ghost", RefusalReason.UNKNOWN_GRAIN)
    ]


# ....................... #
# The as-of fact, read directly (D4)


def test_the_mart_guard_and_the_grain_model_read_one_as_of_fact() -> None:
    """Not a restatement of the cases above: this asserts the *function* the
    mart guard dispatches on is the one the grain model consults, which is
    what D4 asks for. Two readings of SCD2 validity in one compiler is the
    divergence the row exists to prevent, and it would not show up in either
    module's own tests.
    """
    from bloomery.marts import flatten

    assert flatten.qualify_as_of is qualify_as_of
    assert qualify_as_of(reading=ORDER, target=CUSTOMER_TIER, as_of=None) is AsOfState.UNANCHORED
    assert (
        qualify_as_of(reading=ORDER, target=CUSTOMER_TIER, as_of="ordered_at")
        is AsOfState.QUALIFIED
    )


def test_every_pairing_of_historical_ness_and_anchor_lands_somewhere() -> None:
    """Totality, asserted rather than assumed — the mart guard's ``match``
    ends in a catch-all, so a state added later without a case would silently
    take the non-temporal-anchor message."""
    plain = entity("plain", ("id",), ("id", "ordered_at"))
    versioned = entity("versioned", ("id",), ("id",), scd=SCDKind.TYPE2)
    states = {
        qualify_as_of(reading=plain, target=target, as_of=anchor, instant=instant)
        for target in (plain, versioned)
        for anchor in (None, "ordered_at", "id", "absent")
        for instant in (False, True)
    }

    assert states == set(AsOfState)


# ....................... #
# 8 — the mart's own grain refusals are untouched


def test_the_mart_guard_words_every_state_of_the_shared_fact_separately() -> None:
    """The seam's real hazard, and it is not in either module's own tests.

    ``_historical_leaf`` dispatches with a ``match`` ending in a catch-all, so
    a state added to :class:`AsOfState` later — for a validity shape nobody has
    built yet — would fall through and be reported to a mart author with a
    *neighbouring* state's message. That is a wrong answer rather than a crash,
    which is the class this compiler exists to refuse. Asserting one distinct
    wording per refusing state is what makes the new member visible: it lands
    on an existing message and collides.
    """
    from bloomery.marts.flatten import _historical_leaf
    from bloomery.spec.marts import ViaStep

    versioned = entity("versioned", ("customer_id",), ("customer_id", "tier"), scd=SCDKind.TYPE2)
    plain = entity("plain", ("customer_id",), ("customer_id", "tier"))
    anchors = {
        AsOfState.CURRENT: (plain, None),
        AsOfState.QUALIFIED: (versioned, "ordered_at"),
        AsOfState.UNANCHORED: (versioned, None),
        AsOfState.ANCHOR_ON_CURRENT: (plain, "ordered_at"),
        AsOfState.ANCHOR_UNKNOWN: (versioned, "absent"),
        AsOfState.ANCHOR_NOT_TEMPORAL: (versioned, "shipping"),
    }
    # INSTANT is a request's reading (S-0100/D-9): the mart guard never asks
    # for it, and the test below pins that it raises rather than borrowing a
    # neighbour's message if it ever arrives.
    assert set(anchors) == set(AsOfState) - {AsOfState.INSTANT}

    messages: dict[AsOfState, str] = {}
    for state, (target, anchor) in anchors.items():
        step = ViaStep(via="rel", prefix="p_", as_of=anchor)
        rel = relationship("rel", "order", target.name, Cardinality.MANY_TO_ONE, (("customer_id", "customer_id"),))
        leaves = _historical_leaf(step, rel, {target.name: target}, ORDER, "marts: m.flatten[0].via")
        # `qualify_as_of` produced the state this row is keyed by — otherwise
        # the table below would be asserting distinctness over the wrong rows.
        assert qualify_as_of(reading=ORDER, target=target, as_of=anchor) is state
        messages[state] = str(leaves[0]) if leaves else ""

    assert messages[AsOfState.CURRENT] == ""
    assert messages[AsOfState.QUALIFIED] == ""
    refusals = [text for state, text in messages.items() if text]
    assert len(set(refusals)) == len(refusals) == 4


def test_the_mart_took_the_as_of_fact_and_nothing_else() -> None:
    """S-0017 (§7) and D8 (`OPEN`, decided: not on this branch). The substrate
    exists and the mart check has not moved onto it — the only thing the mart
    path reads from here is the as-of fact (D4). Asserted on the *names* the
    module holds, because a later silent migration would show up here before it
    showed up in a golden, and a golden that changed would already be the
    damage §7 forbids.
    """
    from bloomery.marts import flatten

    borrowed = {name for name in dir(flatten) if name in set(semantic.__all__)}

    assert borrowed == {"AsOfState", "qualify_as_of"}


# ....................... #
# Composition is a shape, not a basis (S-0017/D-20)


def test_a_composed_derivation_is_proved_by_r005() -> None:
    """The claim D20 rests on, asserted against the compiler rather than read.

    `TRANSITIVE` left `DependencyBasis` because nothing minted it: a
    composition is recognised by a derivation carrying more than one step, and
    the rule that names it is R005. Nothing checked that `_determined_proof`
    actually returns R005 there — swapping it for R007 killed no test — so the
    argument for the removal was resting on a read.

    `coverage_check` reaches `customer.name` from the `order` grain in two
    hops, `many_to_one` then `entity_key`, which is the shape this covers.
    """
    from bloomery.semantic.closure import (  # noqa: PLC0415
        _determined_proof,  # pyright: ignore[reportPrivateUsage]
    )
    from support.planning import fixture_ir  # noqa: PLC0415

    ir = fixture_ir("coverage_check")
    order = next(e for e in ir.entities if e.name == "order")
    reached = {
        member.ref: member
        for member in closure(grain_of(order.name, order.key), dependencies(ir))
    }
    composed = next(
        member
        for member in reached.values()
        if any(len(derivation.steps) > 1 for derivation in member.derivations)
    )

    proof = _determined_proof(composed)
    steps = composed.derivations[0].steps

    assert len(steps) > 1, "the fixture stopped composing — this test proves nothing"
    assert proof.rule == "R005"
    # One premise per hop, each named by its own basis. A composition that
    # flattened its hops would still be R005 and would have lost the argument.
    #
    # Compared as a sorted multiset rather than in step order: `Proof` sorts
    # its premises on `sort_key` at construction (D6, `LOCKED`), so the tuple
    # is canonical and not chronological. Asserting the sequence would be
    # asserting the sort.
    assert len(proof.premises) == len(steps)
    assert sorted(premise.rule for premise in proof.premises) == sorted(
        BASIS_RULES[step.basis.value] for step in steps
    )
    # And no step claims to *be* the composition.
    assert "transitive" not in {step.basis.value for step in steps}


def test_a_single_hop_is_not_wrapped_in_a_composition() -> None:
    """The other half: wrapping one hop would repeat its own rule a line higher
    and claim a composition that composed nothing."""
    from bloomery.semantic.closure import (  # noqa: PLC0415
        _determined_proof,  # pyright: ignore[reportPrivateUsage]
    )
    from support.planning import fixture_ir  # noqa: PLC0415

    ir = fixture_ir("coverage_check")
    order = next(e for e in ir.entities if e.name == "order")
    members = closure(grain_of(order.name, order.key), dependencies(ir))
    single = next(m for m in members if len(m.derivations[0].steps) == 1)

    proof = _determined_proof(single)

    assert proof.rule == BASIS_RULES[single.derivations[0].steps[0].basis.value]
    assert proof.rule != "R005"



# ....................... #
# Determination — the column-to-column closure (S-0007/determination)


def test_a_determination_closes_transitively() -> None:
    """Declared on the determinant, closed by the compiler: an author writes
    `city -> state` and `state -> country`, and nobody writes the third edge."""
    closed = determination_closure({"city": ("state",), "state": ("country",)})

    assert closed["city"] == frozenset({"state", "country"})
    assert closed["state"] == frozenset({"country"})


def test_a_determinant_fixes_several_columns_independently() -> None:
    """S-0007/D-4: a lattice, not a list. A `postcode` determining both a
    `state` and a `delivery_zone` is the ordinary case, and an ordered-levels
    spelling is exactly the shape that cannot hold it."""
    closed = determination_closure(
        {"postcode": ("state", "delivery_zone"), "state": ("country",)}
    )

    assert closed["postcode"] == frozenset({"state", "delivery_zone", "country"})
    # Keyed by the determinants that were declared: a column determining
    # nothing has nothing to say, and a consumer asks with a default.
    assert "delivery_zone" not in closed


def test_a_cyclic_declaration_terminates_rather_than_recursing() -> None:
    """The spec layer refuses a cycle where the document that holds it can
    still be named, so this is never reached from a parsed project — and a
    caller building its own mapping is owed termination rather than a second
    refusal with nothing to cite. The fixpoint is what supplies it."""
    closed = determination_closure({"a": ("b",), "b": ("a",)})

    assert closed["a"] == frozenset({"a", "b"})
    assert closed["b"] == frozenset({"a", "b"})


# ....................... #
# A type2 entity read at its current version (S-0080/D-4, S-0017/A-1)

#: Customer tier rolls up to the customer it describes — a question only a
#: current reading lets `customer_tier` ask as a source.
TIER_CUSTOMER = relationship(
    "tier_customer", "customer_tier", "customer", Cardinality.MANY_TO_ONE, (("customer_id", "customer_id"),)
)
CURRENT_TIER = RollupContext(current=("customer_tier",))


def test_a_current_reading_is_the_shared_fact_s_current_state() -> None:
    """The mart guard and the closure read the current reading from the same
    call they read the anchor from (S-0017/D-4) — no second state for it."""
    assert (
        qualify_as_of(reading=ORDER, target=CUSTOMER_TIER, as_of=None, current=True)
        is AsOfState.CURRENT
    )


def test_a_current_read_type2_key_determines_its_columns() -> None:
    reached = determined(
        grain("customer_tier", "customer_id"),
        dependencies(project((CUSTOMER_TIER,)), CURRENT_TIER),
    )

    assert reached[ColumnRef("customer_tier", "tier")] == ()


def test_a_rollup_out_of_a_current_read_grain_proves() -> None:
    scope = project((CUSTOMER, CUSTOMER_TIER), (TIER_CUSTOMER,))
    source, target = grain("customer_tier", "customer_id"), grain("customer", "customer_id")

    assert isinstance(can_roll_up(source, target, scope, CURRENT_TIER), RollupProof)
    # The reading is the whole difference: without it the refusal stands.
    refused = can_roll_up(source, target, scope)
    assert isinstance(refused, RollupRefusal)
    assert refused.reason is RefusalReason.HISTORICAL_GRAIN


def test_a_hop_onto_a_current_read_entity_reaches_its_columns_through_its_key() -> None:
    """No anchor, and nothing blocked: the join is an ordinary many_to_one onto
    one row per key, and the key carries the rest of the row."""
    built = dependencies(project((ORDER, CUSTOMER_TIER), (ORDER_TIER,)), CURRENT_TIER)

    assert built.blocked == ()
    assert determined(grain("order", "order_id"), built)[ColumnRef("customer_tier", "tier")] == (
        "order_tier",
    )
    assert not any(dep.basis is DependencyBasis.AS_OF for dep in built.dependencies)


def test_the_mart_guard_admits_a_current_reading_through_the_shared_fact() -> None:
    from bloomery.marts.flatten import _historical_leaf
    from bloomery.spec.marts import ViaStep

    step = ViaStep(via="order_tier", prefix="tier_", reading="current")

    assert _historical_leaf(step, ORDER_TIER, {"customer_tier": CUSTOMER_TIER}, ORDER, "p") == []


def test_an_entity_read_current_and_as_of_in_one_context_is_refused() -> None:
    """A key that identifies a row everywhere beside a hop that picks a
    version by anchor would give a rollup through the hop two derivations
    (bloomery #226, CodeRabbit)."""
    mixed = RollupContext(anchors=(("order_tier", "placed_at"),), current=("customer_tier",))

    with pytest.raises(InvariantViolated, match="two readings of one entity"):
        dependencies(project((ORDER, CUSTOMER_TIER), (ORDER_TIER,)), mixed)


def test_a_current_context_is_canonical() -> None:
    assert RollupContext(current=("b", "a", "b")).current == ("a", "b")


def test_the_mart_guard_refuses_an_instant_it_never_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mart is built with no instant, so the guard's ``INSTANT`` case is an
    invariant, not a message: forced to see one, it raises instead of falling
    through to a refusal written for another state."""
    from bloomery.errors import InvariantViolated
    from bloomery.marts import flatten
    from bloomery.spec.marts import ViaStep

    versioned = entity("versioned", ("customer_id",), ("customer_id", "tier"), scd=SCDKind.TYPE2)
    rel = relationship(
        "rel", "order", "versioned", Cardinality.MANY_TO_ONE, (("customer_id", "customer_id"),)
    )
    monkeypatch.setattr(flatten, "qualify_as_of", lambda **_kwargs: AsOfState.INSTANT)

    with pytest.raises(InvariantViolated, match="instant"):
        flatten._historical_leaf(
            ViaStep(via="rel", prefix="p_", as_of="ordered_at"),
            rel,
            {"versioned": versioned},
            ORDER,
            "marts: m.flatten[0].via",
        )
