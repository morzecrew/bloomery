"""Which declared exposures can be built, and what blocks each (S-0099).

The claims, each against a spec that exercises it:

* **``READY`` needs ``COMPLETE``** (D4). A partial analysis never reads as
  ready, so a sibling of a blocked consumer is ``UNDETERMINED``.
* **Every reference resolves** (D6, D7): a decision is a ``canonical`` in
  ``unresolved``, a ``refused_at`` is a ``source_path`` in ``refusals``, an
  ``unreachable`` is a name in ``unreachable`` — swept over the corpus.
* **Attribution stops at the ``.`` boundary** (D7), so a refusal on
  ``ghost_v2`` is not ``ghost``'s.
* **Every declared exposure appears at every stage** (D1), and ``()`` means
  only that the project declares none.
"""

from __future__ import annotations

import pytest
from support.compiling import fixture_sources, load_fixture, spec_fixture_names
from support.steps import registry_for

from bloomery import (
    Catalog,
    ExposureReadiness,
    Readiness,
    SpecEvidence,
    Stage,
    build_project_ir,
    evaluate,
    load_project,
)

pytestmark = pytest.mark.unit


def _catalog() -> Catalog:
    return load_fixture("ecom_basic")[1] or pytest.fail("ecom_basic must carry a catalog")


def _evaluate(sources: dict[str, str], **kwargs: object) -> SpecEvidence:
    return evaluate(load_project(sources), catalog=_catalog(), **kwargs)  # type: ignore[arg-type]


def _with_exposure(name: str, body: str, sources: dict[str, str] | None = None) -> dict[str, str]:
    """`ecom_basic` plus one exposure; `body` is its `depends_on:` contents."""
    sources = sources if sources is not None else fixture_sources("ecom_basic")
    sources["exposures"] += (
        f"  {name}:\n    kind: application\n    owner: finance@example.com\n"
        f"    depends_on:\n{body}"
    )
    return sources


def _by_name(evidence: SpecEvidence) -> dict[str, ExposureReadiness]:
    return {exposure.name: exposure for exposure in evidence.exposures}


#: The issue's own specimen: `margin` is unreachable because no mapping supplies
#: `cogs`, which is `ecom_basic`'s deliberately unmapped canonical.
MARGIN_APP = "      metrics: [gross_revenue, margin]\n"


# ....................... #
# COMPLETE


def test_the_shipped_fixture_is_ready() -> None:
    evidence = _evaluate(fixture_sources("ecom_basic"))
    assert evidence.stage_reached is Stage.COMPLETE
    assert evidence.exposures == (
        ExposureReadiness("finance_extract", Readiness.READY),
        ExposureReadiness("weekly_revenue_review", Readiness.READY),
    )


def test_an_exposure_reading_an_unreachable_metric_is_blocked_and_names_the_decision() -> None:
    evidence = _evaluate(_with_exposure("margin_app", MARGIN_APP))
    assert evidence.stage_reached is Stage.COMPLETE
    margin_app = _by_name(evidence)["margin_app"]
    assert margin_app == ExposureReadiness(
        "margin_app", Readiness.BLOCKED, unreachable=("margin",), decisions=("cogs",)
    )
    # A key into `unresolved`, never a copy of it.
    assert margin_app.decisions[0] in {decision.canonical for decision in evidence.unresolved}


def test_a_metric_blocked_through_another_names_the_leafs_decision() -> None:
    sources = _with_exposure("ratio_app", "      metrics: [margin_rate]\n")
    sources["metrics"] += """
  margin_rate:
    requires_metrics: [margin, order_count]
    additivity: non_additive
    ratio: {numerator: margin, denominator: order_count}
"""
    ratio_app = _by_name(_evaluate(sources))["ratio_app"]
    assert (ratio_app.state, ratio_app.unreachable, ratio_app.decisions) == (
        Readiness.BLOCKED,
        ("margin_rate",),
        ("cogs",),
    )


def test_a_merged_entitys_leaf_is_undecided_rather_than_a_decision() -> None:
    """S-0047/D-9 withholds the decision; the exposure still says what blocks it."""
    sources = _with_exposure("margin_app", MARGIN_APP)
    sources["mapping_order_items_legacy"] = sources["mapping_order_items"].replace(
        "source: shopify__order_lines", "source: legacy__order_lines"
    )
    evidence = _evaluate(sources)
    assert evidence.unresolved == ()
    assert _by_name(evidence)["margin_app"] == ExposureReadiness(
        "margin_app", Readiness.BLOCKED, unreachable=("margin",), undecided=("cogs",)
    )


def test_an_imported_metric_is_ready() -> None:
    """Resolution runs without the upstream, so an imported name is in neither
    reachability tuple; the import guard is what checks it is carried."""
    upstream = build_project_ir(load_project(fixture_sources("ecom_basic")), catalog=_catalog())
    sources = fixture_sources("multi_mart_refusal")
    sources["imports"] = "imports_version: 1\nimports:\n  platform:\n    metrics: [gross_revenue]\n"
    sources["exposures"] = "exposures_version: 1\nexposures:\n"
    sources = _with_exposure("platform_app", "      metrics: [gross_revenue]\n", sources)
    evidence = _evaluate(sources, upstream={"platform": upstream})
    assert evidence.stage_reached is Stage.COMPLETE
    assert evidence.exposures == (ExposureReadiness("platform_app", Readiness.READY),)


# ....................... #
# Refused: blocked where attributed, undetermined everywhere else


def test_a_mart_measuring_an_unreachable_metric_blocks_its_consumers_only() -> None:
    sources = _with_exposure("orders_app", "      metrics: [order_count]\n")
    sources["marts"] = sources["marts"].replace(
        "measures: [gross_revenue]", "measures: [gross_revenue, margin]", 1
    )
    evidence = _evaluate(sources)
    assert evidence.stage_reached is Stage.GUARDRAILS
    exposures = _by_name(evidence)
    assert exposures["weekly_revenue_review"] == ExposureReadiness(
        "weekly_revenue_review",
        Readiness.BLOCKED,
        unreachable=("margin",),
        decisions=("cogs",),
        refused_at=("marts: marts.order_items.measures.margin",),
    )
    # Reads nothing the refusal is about: not blocked, and never ready.
    assert exposures["orders_app"] == ExposureReadiness("orders_app", Readiness.UNDETERMINED)


def test_a_refused_metric_blocks_the_exposures_reading_it() -> None:
    """The `metrics: metrics.<name>` family (D7): a ratio carrying `filter:` is
    refused at the metric's own key, and only its reader is blocked."""
    sources = _with_exposure("aov_app", "      metrics: [average_order_value]\n")
    sources["metrics"] = sources["metrics"].replace(
        "    ratio: {numerator: gross_revenue, denominator: order_count}\n",
        "    ratio: {numerator: gross_revenue, denominator: order_count}\n"
        '    filter: [{dimension: order_id, op: eq, values: ["o1"]}]\n',
        1,
    )
    evidence = _evaluate(sources)
    assert evidence.stage_reached is Stage.GUARDRAILS
    exposures = _by_name(evidence)
    assert exposures["aov_app"] == ExposureReadiness(
        "aov_app", Readiness.BLOCKED, refused_at=("metrics: metrics.average_order_value",)
    )
    assert exposures["finance_extract"].state is Readiness.UNDETERMINED


def test_a_dangling_name_blocks_at_the_exposures_own_path() -> None:
    evidence = _evaluate(_with_exposure("ghost", "      metrics: [no_such_metric]\n"))
    assert evidence.stage_reached is Stage.GUARDRAILS
    exposures = _by_name(evidence)
    assert exposures["ghost"] == ExposureReadiness(
        "ghost", Readiness.BLOCKED, refused_at=("exposures: exposures.ghost",)
    )
    assert exposures["finance_extract"].state is Readiness.UNDETERMINED


def test_a_refusal_is_not_attributed_across_a_shared_prefix() -> None:
    """Without the `.` boundary, `exposures.ghost_v2` starts with `exposures.ghost`."""
    sources = _with_exposure("ghost", "      metrics: [gross_revenue]\n")
    sources = _with_exposure("ghost_v2", "      metrics: [no_such_metric]\n", sources)
    exposures = _by_name(_evaluate(sources))
    assert exposures["ghost_v2"].refused_at == ("exposures: exposures.ghost_v2",)
    assert exposures["ghost"] == ExposureReadiness("ghost", Readiness.UNDETERMINED)


def test_an_unmet_evidence_requirement_blocks_at_its_key() -> None:
    """`test_guardrails/test_evidence.py`'s strict exposure over an imported hop."""
    sources = fixture_sources("ecom_basic")
    sources["entity_model"] = sources["entity_model"].replace(
        "    cardinality: many_to_one",
        "    cardinality: many_to_one\n    imported_from: metricflow:semantic_manifest.json",
        1,
    )
    sources["exposures"] = sources["exposures"].replace(
        "    kind: dashboard", "    kind: dashboard\n    requires_evidence: locked", 1
    )
    exposures = _by_name(_evaluate(sources))
    assert exposures["weekly_revenue_review"].state is Readiness.BLOCKED
    assert exposures["weekly_revenue_review"].refused_at == (
        "exposures: exposures.weekly_revenue_review.requires_evidence",
    )


def test_a_refusal_before_resolution_lists_every_exposure_uncomputed() -> None:
    """An unknown recipe refuses inside resolve, where there is no graph."""
    sources = fixture_sources("ecom_basic")
    sources["entity_model"] = sources["entity_model"].replace(
        "      quantity: {type: int, canonical: quantity}\n",
        '      quantity: {type: int, canonical: quantity}\n'
        '      cogs: {type: "decimal(12,4)", canonical: cogs}\n',
    )
    sources["mapping_order_items"] = sources["mapping_order_items"].replace(
        "fields:\n", 'fields:\n  cogs: {recipe: nosuch, from: {cogs: "$.cost"}}\n'
    )
    evidence = _evaluate(sources)
    assert evidence.stage_reached is Stage.RESOLVE
    assert evidence.reachable == ()
    assert evidence.exposures == (
        ExposureReadiness("finance_extract", Readiness.UNDETERMINED),
        ExposureReadiness("weekly_revenue_review", Readiness.UNDETERMINED),
    )


@pytest.mark.parametrize("refused", [False, True])
def test_no_declared_exposure_is_the_one_empty_meaning(refused: bool) -> None:
    sources = fixture_sources("ecom_basic")
    del sources["exposures"]
    if refused:
        sources["marts"] = sources["marts"].replace(
            "measures: [gross_revenue]", "measures: [gross_revenue, margin]", 1
        )
    evidence = _evaluate(sources)
    assert (evidence.stage_reached is Stage.COMPLETE) is not refused
    assert evidence.exposures == ()


# ....................... #
# The corpus


@pytest.mark.parametrize("name", spec_fixture_names())
def test_every_reference_resolves_and_ready_means_complete(name: str) -> None:
    project, catalog = load_fixture(name)
    evidence = evaluate(project, catalog=catalog, steps=registry_for(name))
    assert [exposure.name for exposure in evidence.exposures] == sorted(
        exposure.name for exposure in evidence.exposures
    )
    declared = project.exposures.exposures if project.exposures is not None else {}
    assert {exposure.name for exposure in evidence.exposures} == set(declared)

    unreachable = {metric.name for metric in evidence.unreachable}
    canonicals = {decision.canonical for decision in evidence.unresolved}
    paths = {refusal.source_path for refusal in evidence.refusals}

    for exposure in evidence.exposures:
        for keys in (exposure.unreachable, exposure.decisions, exposure.undecided):
            assert list(keys) == sorted(set(keys))
        assert list(exposure.refused_at) == sorted(set(exposure.refused_at))
        assert set(exposure.unreachable) <= unreachable
        assert set(exposure.decisions) <= canonicals
        assert set(exposure.refused_at) <= paths
        if exposure.state is Readiness.READY:
            assert evidence.stage_reached is Stage.COMPLETE
            assert exposure == ExposureReadiness(exposure.name, Readiness.READY)
