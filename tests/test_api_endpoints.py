"""Cohesive, end-to-end API endpoint tests (task 14.5).

Where the per-router suites (``test_api_collection.py``, ``test_api_data.py``,
``test_api_analysis.py``, ``test_api_system.py``) exercise each endpoint in
isolation with directly-seeded state, this module verifies the
*requirement-level* acceptance behaviors of Requirement 13 (the full-stack
local interface) and Requirement 14.4 (validation display-failure handling)
**holistically**: a real Collection_Run drives data through the orchestrator,
schema manager, and store, and then the data and analysis endpoints are asked
to surface what the run produced.

Everything runs offline: an injected :class:`FakeScraper` (no browser/network)
is wired through :class:`AppDependencies` together with a ``target_provider``,
so ``POST /api/collect`` actually populates the temp-DB store and the listing
and analysis endpoints read real persisted records.

Coverage:
* 13.1 - initiating a Collection_Run for *each* supported source
  (individual, institutional, fii, bulk/block deals, mutual fund) returns a
  ``run_id`` with HTTP 202.
* 13.2 - listing collected Holding / Bulk_Deal / Mutual_Fund records via the
  data endpoints after runs populate the store.
* 13.3 - requesting industry-focus, success-rate, and combination analyses
  over collected data and getting results.
* 13.4 - run status reflecting the *actual* orchestrator state (polled to
  COMPLETED, per-source state/counts cross-checked against the stored rows).
* 14.4 - validation display-failure handling (see the test's own comment for
  the API-level interpretation).
"""

from __future__ import annotations

import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tracker.analysis import PUBLICATION_LAG_DAYS
from tracker.api import create_app
from tracker.api.dependencies import AppDependencies
from tracker.config import AnalysisConfig, AppConfig, ConfigManager, ValidationConfig
from tracker.models import RawRecord, SourceType, SuperstarCategory
from tracker.orchestrator import CollectionOrchestrator
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.store import DataStore, PriceHistory, Stock

# Stock identifiers the fake superstar scraper assigns. They are *shared*
# across superstar targets so different superstars hold the same stocks,
# which lets the combination analysis find common picks (Requirement 11).
SHARED_STOCKS = ["STK-0", "STK-1"]

# Superstar holdings report "2024-Q1"; the analysis engine seeks P_start on/
# after the period end + publication lag, so seeded prices use that anchor.
PERIOD_KEY = "2024-Q1"
PUB_DATE = date(2024, 3, 31) + timedelta(days=PUBLICATION_LAG_DAYS)
WINDOW_DAYS = 365
END_DATE = PUB_DATE + timedelta(days=WINDOW_DAYS)

# Candidate target universes per source for full (non-validation) collection.
SUPERSTAR_TARGETS = ["alpha", "beta"]
FUND_TARGETS = ["HDFC Top 100", "Axis Bluechip"]


class FakeScraper:
    """Deterministic, in-memory Scraper covering every source (no network).

    * superstar holdings: one :class:`RawRecord` per ``(target, shared stock)``
      pair, so two superstars end up holding the same ``SHARED_STOCKS``;
    * bulk/block deals: a fixed number of fully-populated deal records;
    * mutual fund holdings: one record per ``(fund, stock)`` pair.

    ``fail_targets`` lets a named superstar target raise so failure-isolation
    is observable through the status endpoint.
    """

    def __init__(
        self,
        *,
        deals: int = 3,
        fund_stocks: int = 2,
        fail_targets: set[str] | None = None,
    ) -> None:
        self._deals = deals
        self._fund_stocks = fund_stocks
        self._fail_targets = fail_targets or set()
        self.collected_superstars: list[str] = []
        self.collected_funds: list[str] = []
        self.deals_called = 0

    def collect_superstar_holdings(
        self, category: SuperstarCategory, targets: list[str]
    ):
        for target in targets:
            self.collected_superstars.append(target)
            if target in self._fail_targets:
                raise RuntimeError(f"boom collecting {target}")
            for stock in SHARED_STOCKS:
                yield RawRecord(
                    source=category.source_type,
                    entity=target,
                    columns=OrderedDict(
                        [("Stock", stock), ("Quarter", PERIOD_KEY)]
                    ),
                    scraped_at=datetime(2024, 5, 1, tzinfo=timezone.utc),
                )

    def collect_bulk_block_deals(self):
        self.deals_called += 1
        for i in range(self._deals):
            yield RawRecord(
                source=SourceType.BULK_BLOCK,
                entity=f"Client-{i}",
                columns=OrderedDict(
                    [
                        ("Stock", f"DEAL-STOCK-{i}"),
                        ("Deal Type", "BUY"),
                        ("Quantity", "1000"),
                        ("Price", "250.5"),
                        ("Date", "2024-05-02"),
                    ]
                ),
                scraped_at=datetime(2024, 5, 2, tzinfo=timezone.utc),
            )

    def collect_mutual_fund_holdings(self, targets: list[str]):
        for target in targets:
            self.collected_funds.append(target)
            for i in range(self._fund_stocks):
                yield RawRecord(
                    source=SourceType.MUTUAL_FUND,
                    entity=target,
                    columns=OrderedDict(
                        [
                            ("Stock", f"FUND-STOCK-{i}"),
                            ("Holding Change", "1.5"),
                            ("Month", "2024-03"),
                        ]
                    ),
                    scraped_at=datetime(2024, 5, 1, tzinfo=timezone.utc),
                )


def _default_target_provider(source: SourceType):
    """Candidate targets per source for full (non-validation) collection."""
    if source is SourceType.MUTUAL_FUND:
        return list(FUND_TARGETS)
    if source in (
        SourceType.INDIVIDUAL,
        SourceType.INSTITUTIONAL,
        SourceType.FII,
    ):
        return list(SUPERSTAR_TARGETS)
    return []


def _build_app(
    tmp_path,
    *,
    scraper: FakeScraper | None = None,
    config: AppConfig | None = None,
    target_provider=_default_target_provider,
    raise_server_exceptions: bool = True,
):
    """Wire a full orchestrator over a temp DB; return (TestClient, deps)."""
    scraper = scraper or FakeScraper()
    config_manager = ConfigManager(tmp_path / "config.yaml")
    config_manager.update(config or AppConfig())

    store = DataStore(str(tmp_path / "tracker.db"))
    schema_manager = SchemaManager()
    scheduler = CollectionScheduler()
    orchestrator = CollectionOrchestrator(
        scheduler,
        scraper,
        schema_manager,
        store,
        config_manager.config,
        target_provider=target_provider,
    )
    deps = AppDependencies(
        config_manager=config_manager,
        store=store,
        schema_manager=schema_manager,
        scheduler=scheduler,
        scraper=scraper,
        orchestrator=orchestrator,
    )
    app = create_app(dependencies=deps)
    client = TestClient(app, raise_server_exceptions=raise_server_exceptions)
    return client, deps


def _start_run(client: TestClient, source: str, **body) -> str:
    """POST /api/collect and assert the 202 + run_id contract (13.1)."""
    response = client.post("/api/collect", json={"source": source, **body})
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    assert run_id
    return run_id


def _poll_until_complete(client: TestClient, run_id: str, timeout: float = 5.0):
    """Poll the status endpoint until the run reports COMPLETED (13.4)."""
    deadline = time.time() + timeout
    payload = None
    while time.time() < deadline:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200
        payload = response.json()
        if payload["state"] == "COMPLETED":
            return payload
        time.sleep(0.02)
    raise AssertionError(f"run did not complete in time; last status: {payload}")


def _run_to_completion(client: TestClient, source: str, **body):
    """Start a run for ``source`` and return its final COMPLETED status."""
    run_id = _start_run(client, source, **body)
    return run_id, _poll_until_complete(client, run_id)


def _seed_industry_and_prices(store: DataStore) -> None:
    """Attach industry + price history to the shared superstar stocks.

    STK-0 rises +20% over the holding window (a success); STK-1 falls -10%
    (not a success). Both are in the IT industry. This is the only piece the
    fake scraper cannot synthesize (price history comes from enrichment), so it
    is seeded directly to make the analyses over collected holdings concrete.
    """
    prices = {
        "STK-0": [(PUB_DATE, 100.0), (END_DATE, 120.0)],
        "STK-1": [(PUB_DATE, 100.0), (END_DATE, 90.0)],
    }
    with Session(store.engine) as session:
        for stock_id in SHARED_STOCKS:
            # The collection run already created a STOCKS row for each held
            # stock, so merge (upsert) the industry rather than insert anew.
            session.merge(Stock(stock_id=stock_id, industry="IT"))
            session.flush()
            for price_date, close in prices[stock_id]:
                session.add(
                    PriceHistory(
                        stock_id=stock_id,
                        price_date=price_date,
                        close_price=close,
                    )
                )
        session.commit()


# ---------------------------------------------------------------------------
# 13.1 - initiate a Collection_Run for every supported source
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source, expected_source",
    [
        ("individual", SourceType.INDIVIDUAL),
        ("institutional", SourceType.INSTITUTIONAL),
        ("fii", SourceType.FII),
        ("deals", SourceType.BULK_BLOCK),  # bulk/block deals alias
        ("mutual_fund", SourceType.MUTUAL_FUND),
    ],
)
def test_initiate_run_for_each_source_returns_run_id(
    tmp_path, source, expected_source
):
    """Every supported source can start a run and returns a run_id (13.1)."""
    client, _ = _build_app(tmp_path)

    response = client.post("/api/collect", json={"source": source})
    assert response.status_code == 202
    body = response.json()
    assert body["run_id"]
    assert body["source"] == expected_source.value

    # The run is immediately queryable by its id and runs to completion (13.4).
    status = _poll_until_complete(client, body["run_id"])
    assert status["sources"] == [expected_source.value]
    result = status["source_results"][expected_source.value]
    assert result["state"] == "COLLECTED"
    assert result["records_upserted"] > 0


# ---------------------------------------------------------------------------
# 13.2 - list collected records after runs populate the store
# ---------------------------------------------------------------------------


def test_list_records_after_collection_populates_store(tmp_path):
    """After runs, the data endpoints display the collected records (13.2)."""
    client, _ = _build_app(tmp_path)

    # Populate holdings, deals, and funds via real collection runs.
    _run_to_completion(client, "individual")
    _run_to_completion(client, "deals")
    _run_to_completion(client, "mutual_fund")

    # Holdings: 2 superstars x 2 shared stocks = 4 holding rows.
    holdings = client.get("/api/holdings")
    assert holdings.status_code == 200
    holding_rows = holdings.json()
    assert len(holding_rows) == 4
    assert {r["entity"] for r in holding_rows} == set(SUPERSTAR_TARGETS)
    assert {r["stock_id"] for r in holding_rows} == set(SHARED_STOCKS)
    # Flexible source columns are preserved through to the listing (13.2).
    assert all(r["extra_columns"].get("Stock") for r in holding_rows)

    # Deals: 3 deal rows with the normalized deal fields surfaced.
    deals = client.get("/api/deals")
    assert deals.status_code == 200
    deal_rows = deals.json()
    assert len(deal_rows) == 3
    sample = deal_rows[0]
    assert sample["deal_type"] == "BUY"
    assert sample["quantity"] == 1000.0
    assert sample["price"] == 250.5
    assert sample["deal_date"] == "2024-05-02"

    # Funds: 2 funds x 2 stocks = 4 mutual-fund rows.
    funds = client.get("/api/funds")
    assert funds.status_code == 200
    fund_rows = funds.json()
    assert len(fund_rows) == 4
    assert {r["fund_name"] for r in fund_rows} == set(FUND_TARGETS)


# ---------------------------------------------------------------------------
# 13.3 - request the three analyses over collected data
# ---------------------------------------------------------------------------


def test_analyses_over_collected_holdings(tmp_path):
    """Industry-focus, success-rate, and combinations run over real data (13.3)."""
    config = AppConfig(
        analysis=AnalysisConfig(
            holding_window_days=WINDOW_DAYS, positive_return_threshold=0.0
        )
    )
    client, deps = _build_app(tmp_path, config=config)

    # Collect individual superstar holdings, then attach industry + prices.
    _run_to_completion(client, "individual")
    _seed_industry_and_prices(deps.store)

    # Industry focus: 4 holdings, all IT.
    focus = client.get("/api/analysis/industry-focus")
    assert focus.status_code == 200
    focus_body = focus.json()
    assert focus_body["total"] == 4
    assert focus_body["counts"] == [{"industry": "IT", "count": 4}]

    # Success rate for one superstar: STK-0 +20% (success), STK-1 -10% (miss).
    rate = client.get(
        "/api/analysis/success-rate", params={"superstar": "alpha"}
    )
    assert rate.status_code == 200
    rate_body = rate.json()
    assert rate_body["superstar"] == "alpha"
    assert rate_body["evaluable_count"] == 2
    assert rate_body["success_count"] == 1
    assert rate_body["success_rate"] == 50.0
    # Formula parameters used are surfaced alongside the result (10.4, 13.3).
    assert rate_body["formula"]["holding_window_days"] == WINDOW_DAYS

    # Combinations: alpha and beta share both stocks -> one combination.
    combos = client.get(
        "/api/analysis/combinations",
        params={"superstars": ["alpha", "beta"], "min_common_picks": 2},
    )
    assert combos.status_code == 200
    combos_body = combos.json()
    assert len(combos_body["combinations"]) == 1
    entry = combos_body["combinations"][0]
    assert sorted(entry["superstars"]) == ["alpha", "beta"]
    assert entry["common_pick_count"] == 2
    assert entry["success_rate"] == 50.0


# ---------------------------------------------------------------------------
# 13.4 - run status reflects the actual orchestrator state
# ---------------------------------------------------------------------------


def test_status_reflects_actual_orchestrator_state(tmp_path):
    """Polled run status mirrors the orchestrator's real counts/state (13.4)."""
    client, _ = _build_app(tmp_path)

    run_id, status = _run_to_completion(client, "individual")
    assert status["run_id"] == run_id
    assert status["state"] == "COMPLETED"
    assert status["is_running"] is False

    result = status["source_results"][SourceType.INDIVIDUAL.value]
    assert result["state"] == "COLLECTED"
    assert result["targets_processed"] == 2
    assert result["targets_succeeded"] == 2
    assert result["targets_failed"] == 0
    assert result["records_upserted"] == 4
    assert result["completed_at"] is not None

    # The reported totals match what the store actually persisted - i.e. the
    # status reflects the real orchestrator outcome, not a canned value.
    assert status["total_records"] == 4
    assert status["total_errors"] == 0
    listed = client.get("/api/holdings").json()
    assert status["total_records"] == len(listed)


def test_status_reflects_isolated_target_failure(tmp_path):
    """A failed target is reflected in the actual run status (13.4)."""
    scraper = FakeScraper(fail_targets={"beta"})
    client, _ = _build_app(tmp_path, scraper=scraper)

    _, status = _run_to_completion(client, "individual")
    result = status["source_results"][SourceType.INDIVIDUAL.value]
    assert result["targets_processed"] == 2
    assert result["targets_succeeded"] == 1
    assert result["targets_failed"] == 1
    assert status["total_errors"] == 1
    # Only the surviving target's records were persisted (2 shared stocks).
    assert status["total_records"] == 2
    assert result["errors"][0]["target"] == "beta"


# ---------------------------------------------------------------------------
# 14.4 - validation display-failure handling
# ---------------------------------------------------------------------------


def test_validation_run_completes_even_when_display_fails(tmp_path):
    """Validation run completes and a display failure is reported, not fatal (14.4).

    API-level interpretation of Requirement 14.4 ("IF the collected records
    cannot be displayed, THEN the Tracker_System SHALL allow the validation
    Collection_Run to complete and SHALL report the display failure"):

    * "displaying records" == listing them via ``GET /api/holdings``;
    * "records cannot be displayed" == the listing path fails (here the store's
      ``query_holdings`` is monkeypatched to raise, standing in for any error
      that prevents rendering the collected rows).

    We assert that (a) the validation Collection_Run still reaches COMPLETED and
    its records are persisted - the run is decoupled from display - and (b) the
    display failure surfaces as an HTTP error response rather than crashing the
    run or the server (the run status endpoint keeps working afterward).
    """
    config = AppConfig(
        validation=ValidationConfig(enabled=True, superstar_subset=["alpha"])
    )
    # raise_server_exceptions=False so a failing endpoint yields a 500 response
    # (a "reported" failure) instead of propagating into the test, mirroring how
    # a real client would observe the display failure.
    client, deps = _build_app(
        tmp_path, config=config, raise_server_exceptions=False
    )

    # The validation run completes and persists records before any display.
    run_id, status = _run_to_completion(client, "individual", validation=True)
    assert status["state"] == "COMPLETED"
    assert status["validation"] is True
    result = status["source_results"][SourceType.INDIVIDUAL.value]
    assert result["state"] == "COLLECTED"
    assert result["records_upserted"] == 2  # only the "alpha" subset collected

    # Now simulate the records being undisplayable: the listing path fails.
    def _boom(*_args, **_kwargs):
        raise RuntimeError("cannot render collected records")

    deps.store.query_holdings = _boom  # type: ignore[assignment]

    failed_listing = client.get("/api/holdings")
    # The display failure is surfaced as an error response, not a crash (14.4).
    assert failed_listing.status_code == 500

    # The run itself is unaffected: its status still completes and is queryable.
    after = client.get(f"/api/runs/{run_id}")
    assert after.status_code == 200
    assert after.json()["state"] == "COMPLETED"
