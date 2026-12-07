"""Error attribution: why judged audits went wrong, from counterfactual replays."""

from core.attribution.counterfactual import (
    Change,
    CounterfactualRunner,
    EvidenceEdit,
    ReplayError,
    apply_edits,
    rewrite,
    supply,
)
from core.attribution.engine import (
    METHOD,
    METHOD_VERSION,
    AttributionBatch,
    AttributionEngine,
    AttributionError,
    Skipped,
    raw_threshold,
)
from core.attribution.reference import AgentReplayer, AttributionReference, ProductionReference
from core.attribution.report import AttributionReport, Recommendation, build_report
from core.attribution.settings import (
    AttributionRegistry,
    AttributionSettings,
    AttributionSettingsError,
)
from core.attribution.store import AttributionConflictError, AttributionStore
from core.attribution.variants import (
    HistoryCase,
    PolicyVariant,
    VariantScores,
    backtest,
    generate_variants,
)

__all__ = [
    "METHOD",
    "METHOD_VERSION",
    "AgentReplayer",
    "AttributionBatch",
    "AttributionConflictError",
    "AttributionEngine",
    "AttributionError",
    "AttributionReference",
    "AttributionRegistry",
    "AttributionReport",
    "AttributionSettings",
    "AttributionSettingsError",
    "AttributionStore",
    "Change",
    "CounterfactualRunner",
    "EvidenceEdit",
    "HistoryCase",
    "PolicyVariant",
    "ProductionReference",
    "Recommendation",
    "ReplayError",
    "Skipped",
    "VariantScores",
    "apply_edits",
    "backtest",
    "build_report",
    "generate_variants",
    "raw_threshold",
    "rewrite",
    "supply",
]
