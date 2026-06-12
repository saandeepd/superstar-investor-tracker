"""Dependency wiring for the API_Server.

The API is a thin HTTP surface over the already-built components. To keep it
testable, all of those components are bundled into a single
:class:`AppDependencies` container that is constructed once and stored on
``app.state``. Endpoints reach it through the small ``Depends`` providers below
(:func:`get_dependencies`, :func:`get_orchestrator`), so a test can either:

* hand :func:`tracker.api.app.create_app` a pre-built :class:`AppDependencies`
  (e.g. an orchestrator wired to a temp DB and a fake scraper), or
* override the providers via ``app.dependency_overrides``.

:func:`build_dependencies` constructs the production wiring from a database
path and an optional ``config.yaml`` path, including the Playwright-backed
:class:`~tracker.scraper.trendlyne.TrendlyneScraper` (whose browser import is
lazy, so construction here never requires a browser).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fastapi import Request

from tracker.ai import AIAdapter, ProviderCall
from tracker.config import AppConfig, ConfigManager
from tracker.enrichment import EnrichmentService
from tracker.enrichment import EnrichmentData as ServiceEnrichmentData
from tracker.orchestrator import CollectionOrchestrator, TargetProvider
from tracker.retry import RetryHandler
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.scraper.base import Scraper
from tracker.store import DataStore
from tracker.store import EnrichmentData as StoreEnrichmentData


@dataclass
class AppDependencies:
    """The bundle of components the API endpoints operate over.

    Holding everything in one container (rather than reaching for globals) lets
    the app be constructed with a temp DB and an injected scraper in tests, and
    gives the later data/analysis/AI endpoints a single place to find the store,
    config, and analysis collaborators.
    """

    config_manager: ConfigManager
    store: DataStore
    schema_manager: SchemaManager
    scheduler: CollectionScheduler
    scraper: Scraper
    orchestrator: CollectionOrchestrator
    enrichment_service: EnrichmentService | None = None
    ai_adapter: AIAdapter | None = None
    ai_provider_call: ProviderCall | None = None

    @property
    def config(self) -> AppConfig:
        """The current in-memory application configuration."""
        return self.config_manager.config


class DataStoreEnrichmentSink:
    """Bridges the :class:`EnrichmentService` store surface onto :class:`DataStore`.

    The :class:`EnrichmentService` writes results through the minimal
    ``attach_enrichment(stock_id, data)`` / ``record_enrichment_error`` surface
    using its own :class:`~tracker.enrichment.service.EnrichmentData` value
    object, whereas :meth:`DataStore.attach_enrichment` expects the store's own
    :class:`~tracker.store.EnrichmentData`. This adapter translates between the
    two so the production wiring can persist enrichment without changing either
    component (Requirement 8.1).
    """

    def __init__(self, store: DataStore) -> None:
        self._store = store

    def attach_enrichment(
        self, stock_id: str, data: ServiceEnrichmentData
    ) -> None:
        info = data.info
        payload: dict[str, object] | None = None
        industry: str | None = None
        if info is not None:
            industry = info.industry
            payload = {
                "name": info.name,
                "industry": info.industry,
                "sector": info.sector,
                "market_cap": info.market_cap,
                "currency": info.currency,
                "exchange": info.exchange,
            }
        self._store.attach_enrichment(
            stock_id,
            StoreEnrichmentData(
                industry=industry,
                enrichment_data=payload,
                enrichment_status=data.status.value,
                yahoo_symbol=data.yahoo_symbol,
            ),
        )

    def record_enrichment_error(self, stock_id: str, message: str) -> None:
        self._store.attach_enrichment(
            stock_id,
            StoreEnrichmentData(
                enrichment_status="error",
                enrichment_data={"error": message},
            ),
        )


def build_dependencies(
    *,
    db_path: str | Path,
    config_path: str | Path | None = None,
    target_provider: TargetProvider | None = None,
) -> AppDependencies:
    """Construct the production dependency bundle.

    ``db_path`` is the SQLite database file (created/initialized on first use).
    ``config_path`` points at the ``config.yaml`` to load (defaults applied when
    absent). ``target_provider`` supplies the candidate target universe for full
    (non-validation) collection; when omitted, full collection of
    superstar/fund sources has no targets to iterate (validation mode still
    works from the configured subsets).
    """
    config_manager = (
        ConfigManager.load_from(config_path)
        if config_path is not None
        else ConfigManager()
    )
    store = DataStore(str(db_path))
    schema_manager = SchemaManager()
    scheduler = CollectionScheduler()
    retry_handler = RetryHandler(config_manager.retry_policy())
    from tracker.scraper.trendlyne import TrendlyneScraper

    scraper: Scraper = TrendlyneScraper(retry_handler)
    # If no explicit target_provider is supplied, build one that reads from
    # the discovery cache (populated by `python -m tracker discover`). This
    # provides the full universe of all investors found on Trendlyne's index
    # pages. Falls back to the configured validation subsets if no cache exists.
    effective_provider = target_provider
    if effective_provider is None:

        def _discovery_based_provider(source: "SourceType") -> list[str]:
            from tracker.scraper.discovery import get_target_provider

            provider = get_target_provider()
            targets = provider(source)
            if targets:
                return targets
            # Fallback: use the validation subsets from config as the universe
            from tracker.models import SourceType as ST

            cfg = config_manager.config.validation
            if source is ST.MUTUAL_FUND:
                return list(cfg.mutual_fund_subset)
            if source in (ST.INDIVIDUAL, ST.INSTITUTIONAL, ST.FII):
                return list(cfg.superstar_subset)
            return []

        effective_provider = _discovery_based_provider

    orchestrator = CollectionOrchestrator(
        scheduler,
        scraper,
        schema_manager,
        store,
        config_manager.config,
        target_provider=effective_provider,
    )
    from tracker.enrichment import YFinanceProvider

    enrichment_service = EnrichmentService(
        YFinanceProvider(),
        DataStoreEnrichmentSink(store),
        retry_handler,
    )
    return AppDependencies(
        config_manager=config_manager,
        store=store,
        schema_manager=schema_manager,
        scheduler=scheduler,
        scraper=scraper,
        orchestrator=orchestrator,
        enrichment_service=enrichment_service,
    )


def get_dependencies(request: Request) -> AppDependencies:
    """FastAPI provider returning the app's :class:`AppDependencies`.

    Reads the bundle stored on ``app.state`` by ``create_app``. Tests may
    override this provider (or replace ``app.state.dependencies``) to inject
    their own wiring.
    """
    return request.app.state.dependencies


def get_orchestrator(request: Request) -> CollectionOrchestrator:
    """FastAPI provider returning the wired :class:`CollectionOrchestrator`."""
    return get_dependencies(request).orchestrator


def get_store(request: Request) -> DataStore:
    """FastAPI provider returning the wired :class:`DataStore`."""
    return get_dependencies(request).store


def get_config_manager(request: Request) -> ConfigManager:
    """FastAPI provider returning the wired :class:`ConfigManager`."""
    return get_dependencies(request).config_manager


def get_enrichment_service(request: Request) -> EnrichmentService | None:
    """FastAPI provider returning the wired :class:`EnrichmentService` (or ``None``)."""
    return get_dependencies(request).enrichment_service


def get_analysis_engine(request: Request) -> "AnalysisEngine":
    """FastAPI provider returning an :class:`AnalysisEngine` over the store.

    The Analysis_Engine is a read-only, per-request collaborator constructed
    from the store's SQLAlchemy engine (it opens a short-lived session per
    query), so there is no shared mutable state to wire into
    :class:`AppDependencies`. Tests can still override this provider to inject a
    pre-seeded engine.
    """
    from tracker.analysis import AnalysisEngine

    return AnalysisEngine(get_store(request).engine)


def get_ai_adapter(request: Request) -> AIAdapter:
    """FastAPI provider returning the AI_Adapter for ``POST /api/ai/analyze``.

    Resolution order keeps the adapter fully overridable for tests:

    * if the bundle carries a pre-built ``ai_adapter``, return it directly;
    * otherwise build one with :func:`tracker.ai.create_ai_adapter` from the
      configured :class:`~tracker.config.AIConfig` and a
      :class:`~tracker.retry.RetryHandler` over the current Retry_Policy,
      passing the bundle's optional ``ai_provider_call``.

    When no provider is configured the factory returns a
    :class:`~tracker.ai.NullAIAdapter`, so the endpoint cleanly reports "AI not
    configured" and never disturbs non-AI functionality (Requirement 12.4). A
    configured provider with no supplied ``provider_call`` surfaces a
    configuration error at build time rather than on a core-flow path.
    """
    from tracker.ai import create_ai_adapter
    from tracker.retry import RetryHandler

    deps = get_dependencies(request)
    if deps.ai_adapter is not None:
        return deps.ai_adapter
    retry_handler = RetryHandler(deps.config_manager.retry_policy())
    return create_ai_adapter(
        deps.config_manager.ai_config(),
        retry_handler,
        provider_call=deps.ai_provider_call,
    )


__all__ = [
    "AppDependencies",
    "DataStoreEnrichmentSink",
    "build_dependencies",
    "get_dependencies",
    "get_orchestrator",
    "get_store",
    "get_config_manager",
    "get_enrichment_service",
    "get_analysis_engine",
    "get_ai_adapter",
]
