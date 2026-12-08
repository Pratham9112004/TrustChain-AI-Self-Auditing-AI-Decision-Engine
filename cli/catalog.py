"""Rebuild the pipeline that produced a trace, from the components in a plugin directory.

A trace names its auditor configuration in ``component_versions``. The catalog picks, for
each component, the variant with that version in the plugin directory (ADR-049): a pack
registry from ``policy_packs/`` and ``verification_packs/`` or none, a priors file from
``source_priors/`` or the empty registry, the LLM by provider and model. The directory
defaults to the shipped ``plugins/``. A component it can't find is left at the default,
and the replay then reports the mismatch instead of guessing. LLM calls answer only
from the audit database's cache.
"""

from __future__ import annotations

from pathlib import Path

import plugins
from core.contracts import AuditTrace
from core.engine import AuditPipeline, EvidenceStore, default_pipeline
from core.evidence.reliability import SourceRegistry
from core.explain import LLMSummarizer, Summarizer
from core.policy.pack import PolicyRegistry
from core.replay import replay_only_llm
from core.storage import Database
from core.verification.llm import LLMEntailmentVerifier, SqlLLMCache
from core.verification.pack import PackRegistry

PLUGINS = Path(plugins.__file__).resolve().parent
NO_POLICY = "none@0.0.0"


def priors_candidates(plugins: Path = PLUGINS) -> list[SourceRegistry]:
    return [SourceRegistry()] + [
        SourceRegistry.from_yaml(p) for p in sorted((plugins / "source_priors").glob("*.yaml"))
    ]


def priors_for(version: str | None, db: Database, plugins: Path = PLUGINS) -> SourceRegistry:
    """A priors file in the plugin directory with this version, else a snapshot stored in
    the audit database (e.g. posteriors learned from outcomes), else the empty registry."""
    shipped = next((r for r in priors_candidates(plugins) if r.version == version), None)
    if shipped is not None:
        return shipped
    if version is not None and version in SourceRegistry.stored_versions(db):
        return SourceRegistry.load(db, version)
    return SourceRegistry()


def parse_llm_tag(tag: str) -> tuple[str, str]:
    """``provider:model@prompt`` -> (provider, model)."""
    provider, _, rest = tag.partition(":")
    model = rest.rsplit("@", 1)[0]
    if not provider or not model:
        raise ValueError(f"not an LLM component tag: {tag!r}")
    return provider, model


def pipeline_for(
    trace: AuditTrace, store: EvidenceStore, db: Database, *, plugins: Path = PLUGINS
) -> AuditPipeline:
    v = trace.component_versions
    reliability = priors_for(v.source_priors, db, plugins)
    cache = SqlLLMCache(db)
    free_text = None
    if v.llm is not None:
        free_text = LLMEntailmentVerifier(replay_only_llm(*parse_llm_tag(v.llm), cache))
    summarizer: Summarizer | None = None
    if v.summarizer is not None and v.summarizer.startswith(f"{LLMSummarizer.name}@"):
        # llm_summary@<version>+<provider>:<model>@<prompt>+<fallback>
        llm_tag = v.summarizer.split("+")[1]
        summarizer = LLMSummarizer(replay_only_llm(*parse_llm_tag(llm_tag), cache))
    return default_pipeline(
        store,
        policies=(
            PolicyRegistry.from_dir(plugins / "policy_packs")
            if v.policy_pack != NO_POLICY
            else None
        ),
        packs=PackRegistry.from_dir(plugins / "verification_packs")
        if v.verification_pack
        else None,
        reliability=reliability,
        free_text=free_text,
        summarizer=summarizer,
    )
