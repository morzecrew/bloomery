"""The semantic grain model (S-0017): grain as structural identity,
functional dependencies carrying the basis that justifies them, and a
directional rollup question answered with a proof or a reason.

Vocabulary, not a stage. Nothing in the compile pipeline consults it yet —
S-0054's planner is the first consumer, and S-0017 (§7) is explicit that the
mart's existing ``GrainViolation`` keeps its own implementation until an RFC
amends it. What this package owes the documents built on it (0038's measure
types, 0039's proof IR, 0040's planner, 0041's multi-grain queries) is one
grain comparison rather than four.

It sits below every consumer and above nothing but the IR: it reads
:class:`~bloomery.ir.ProjectIR` and knows nothing of SQLMesh, dbt, Cube,
MetricFlow or SQL syntax (§8), which the import contract enforces rather than
this docstring promising.
"""

from bloomery.semantic.additivity import (
    RatioRowsRefusal,
    prove_additive_rollup,
    prove_ratio_reconstruction,
    prove_ratio_rows,
)
from bloomery.semantic.closure import (
    MAX_DERIVATIONS,
    can_roll_up,
    closure,
    dependencies,
    determination_closure,
    prove_rollup,
)
from bloomery.semantic.denomination import (
    Conversion,
    DenominationRefusal,
    consequence_of,
    prove_conversion,
)
from bloomery.semantic.historical import AsOfState, qualify_as_of
from bloomery.semantic.nodes import (
    NO_CONTEXT,
    BlockedEdge,
    ColumnRef,
    DependencyBasis,
    DependencySet,
    Derivation,
    Determined,
    FunctionalDependency,
    GrainRef,
    RefusalReason,
    RollupContext,
    RollupProof,
    RollupRefusal,
    grain_of,
)
from bloomery.semantic.plan import (
    Aggregate,
    Compute,
    Filter,
    JoinAggregates,
    JoinBranch,
    Offset,
    PlanNode,
    Project,
    ReadVersions,
    Reduce,
    Scan,
    SemanticPlan,
    Window,
)
from bloomery.semantic.proof import (
    BASIS_PROVENANCE,
    BASIS_RULES,
    RULES,
    SUPERSEDED,
    EvidenceGrade,
    Obligation,
    Proof,
    Provenance,
    Refutation,
    Rule,
    SemanticFact,
    SemanticJudgement,
)
from bloomery.semantic.rollup import prove_mart_rollup, prove_measure_rollup

# ----------------------- #

__all__ = [
    "SemanticPlan",
    "Scan",
    "Project",
    "ReadVersions",
    "Reduce",
    "PlanNode",
    "Filter",
    "JoinAggregates",
    "JoinBranch",
    "Offset",
    "Aggregate",
    "Compute",
    "Window",
    "BASIS_PROVENANCE",
    "MAX_DERIVATIONS",
    "BASIS_RULES",
    "prove_rollup",
    "consequence_of",
    "prove_conversion",
    "prove_additive_rollup",
    "prove_mart_rollup",
    "prove_measure_rollup",
    "prove_ratio_reconstruction",
    "prove_ratio_rows",
    "RatioRowsRefusal",
    "Conversion",
    "DenominationRefusal",
    "SemanticJudgement",
    "SemanticFact",
    "SUPERSEDED",
    "Rule",
    "Refutation",
    "RULES",
    "Provenance",
    "EvidenceGrade",
    "Proof",
    "Obligation",
    "NO_CONTEXT",
    "AsOfState",
    "BlockedEdge",
    "ColumnRef",
    "DependencyBasis",
    "DependencySet",
    "Derivation",
    "Determined",
    "FunctionalDependency",
    "GrainRef",
    "RefusalReason",
    "RollupContext",
    "RollupProof",
    "RollupRefusal",
    "can_roll_up",
    "closure",
    "dependencies",
    "determination_closure",
    "grain_of",
    "qualify_as_of",
]
