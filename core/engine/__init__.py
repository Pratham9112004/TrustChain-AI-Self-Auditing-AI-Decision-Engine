"""The auditor engine: a staged pipeline that turns a DecisionProposal into an AuditTrace."""

from __future__ import annotations

from core.engine.context import ARTIFACT_SLOTS, AuditContext
from core.engine.pipeline import (
    AUDITOR_VERSION,
    AuditPipeline,
    PipelineConfigError,
    check_stages,
    component_versions,
    default_pipeline,
)
from core.engine.stage import Stage, StageContractError, StageOutput
from core.engine.store import EvidenceStore, InMemoryEvidenceStore

__all__ = [
    "ARTIFACT_SLOTS",
    "AUDITOR_VERSION",
    "AuditContext",
    "AuditPipeline",
    "EvidenceStore",
    "InMemoryEvidenceStore",
    "PipelineConfigError",
    "Stage",
    "StageContractError",
    "StageOutput",
    "check_stages",
    "component_versions",
    "default_pipeline",
]
