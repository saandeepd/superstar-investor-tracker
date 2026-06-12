# Design Document

## Overview

The Superstar Investor Tracker is a local-first, full-stack application that collects Indian-market investment data from Trendlyne (superstar holdings, bulk/block deals, mutual fund holdings), enriches it with Yahoo Finance data, persists it to a local database, and runs analyses (industry focus, investor success rate, investor-combination success rate). It exposes a local web UI backed by a local API server, and provides a pluggable AI adapter for future AI-driven analysis.

### Design Goals

The design is driven by the constraints in the requirements and the key context provided:

1. **Local-first and portable.** The entire system runs on the user's laptop, with no mandatory external services. It must run on both Ubuntu and CentOS. This pushes toward a self-contained runtime (Python) and a zero-configuration, file-based database (SQLite).
2. **Resilient scraping of evolving sources.** Trendlyne is a dynamic, JavaScript-driven site whose tables add and rename columns over time. The scraper uses a browser-automation tool (Playwright) and a *schema-flexible* storage model so new or missing columns never break collection (Requirement 7).
3. **Cadence-aware collection.** Collection is expensive and sources publish on fixed schedules, so the system skips work that would be redundant (Requirement 4).
4. **Explicit, transparent analytics.** The user is a non-expert in statistics and trading, so every formula (success rate, holding window, return criterion, combination ranking) is defined explicitly in this document and surfaced in the UI alongside results.
5. **Graceful degradation.** Enrichment failures, AI failures, retention failures, and display failures must never abort the broader workflow (Requirements 6.4, 8.2, 12.2, 12.3, 14.4).
6. **Pluggable AI.** AI is strictly optional and isolated behind an adapter interface; the system is fully functional without it (Requirement 12).

### Technology Choices

| Concern | Choice | Rationale |
|---|---|---|
| Language / runtime | Python 3.11+ | First-class Playwright and yfinance bindings; portable across Ubuntu/CentOS; strong data-analysis ecosystem. |
| API server | FastAPI + Uvicorn | Async-friendly, lightweight, auto-generated OpenAPI docs, easy to bind to `127.0.0.1` only. |
| Scraping | Playwright (Python) | Handles dynamic JavaScript tables; supports both network-response interception (fast, resilient) and DOM extraction (fallback). |
| Enrichment | yfinance behind a `PriceDataProvider` abstraction | yfinance is the de-facto free Yahoo Finance client but is rate-limit-prone and layout-sensitive, so it is wrapped behind an interface with caching and retry, allowing a fallback provider later without code changes. |
| Data store | SQLite via SQLAlchemy | File-based, zero-config, portable, transactional; ideal for a single-user local-first app. |
| Analysis | Pure Python + pandas | Pure functions over stored records; easy to property-test. |
| Frontend | React + Vite SPA, served as static assets by FastAPI | Single deployable; communicates only with the local API server. |
| Retry | A configurable `RetryHandler` (custom, thin wrapper over a backoff loop) | Centralizes the Retry_Policy so scraping, enrichment, and AI all share one configurable mechanism. |

> Research note: Public summaries indicate the official Yahoo Finance API is discontinued and libraries such as `yfinance` rely on a mix of API calls and HTML scraping, which makes them sensitive to Yahoo layout changes and rate limiting ([yfinance reliability discussion](https://medium.com/@trading.dude/why-yfinance-keeps-getting-blocked-and-what-to-use-instead-92d84bb2cc01), [Yahoo API alternatives](https://eodhd.medium.com/exploring-alternatives-to-the-yahoo-finance-api-aa0415085cc5)). For Playwright, the recommended resilient pattern is to intercept the JSON network calls that hydrate a grid where possible and fall back to full headless rendering ([JavaScript tables scraping](https://www.webscrapingapi.com/find-out-how-to-scrape-javascript-tables-with-python), [Playwright scraping guide](https://scrapfly.io/blog/web-scraping-with-playwright/)). Content was rephrased for compliance with licensing restrictions. These findings inform the `PriceDataProvider` abstraction and the hybrid scraper strategy below.

## Architecture

The system is a layered monolith: one Python process serves the API and static UI, drives the scraper subprocess(es), and owns the local database file.

```mermaid
graph TD
    subgraph Browser["Local Browser"]
        UI[Web_UI - React SPA]
    end

    subgraph Process["Local Python Process (127.0.0.1 only)"]
        API[API_Server - FastAPI]
        ORCH[Collection Orchestrator]
        SCHED[Collection_Scheduler]
        RETRY[Retry_Handler]
        SCRAPE[Scraper - Playwright]
        SCHEMA[Schema_Manager]
        ENRICH[Enrichment_Service]
        ANALYZE[Analysis_Engine]
        AI[AI_Adapter Interface]
        CFG[Config Manager]
    end

    subgraph Storage["Local Disk"]
        DB[(SQLite Data_Store)]
        CFGFILE[(config.yaml)]
    end

    subgraph External["External Sources"]
        TL[Trendlyne]
        YF[Yahoo Finance]
        AIP[Optional AI Provider]
    end

    UI -->|HTTP localhost| API
    API --> ORCH
    API --> ANALYZE
    API --> AI
    API --> CFG
    ORCH --> SCHED
    ORCH --> SCRAPE
    ORCH --> ENRICH
    SCHED --> DB
    SCRAPE --> RETRY
    SCRAPE --> SCHEMA
    ENRICH --> RETRY
    AI --> RETRY
    SCHEMA --> DB
    ENRICH --> DB
    ANALYZE --> DB
    CFG --> CFGFILE
    SCRAPE -.scrape.-> TL
    ENRICH -.fetch.-> YF
    AI -.optional.-> AIP
```

### Request / Collection Flow

```mermaid
sequenceDiagram
    participant U as Web_UI
    participant A as API_Server
    participant O as Orchestrator
    participant S as Collection_Scheduler
    participant R as Retry_Handler
    participant P as Scraper
    participant M as Schema_Manager
    participant D as Data_Store

    U->>A: POST /collect {source, validation?, force?}
    A->>O: start run (returns run_id)
    A-->>U: 202 Accepted {run_id}
    loop per target (superstar/fund/deal source)
        O->>S: needsCollection(source, force)?
        alt up to date
            S-->>O: SKIP (report up to date)
        else due
            O->>P: scrape(target) via R (retry policy)
            P->>R: attempt; retry on failure
            alt success
                P-->>M: raw rows (dynamic columns)
                M->>D: upsert normalized + raw columns (dedup)
            else terminal failure
                P-->>O: record collection error, continue
            end
        end
    end
    O->>D: record completion timestamp
    U->>A: GET /runs/{run_id}/status (polling)
    A-->>U: actual status from Data_Store
```

### Process and Concurrency Model

- A single FastAPI process owns the SQLite file. Writes are serialized through a single writer (SQLite in WAL mode) to avoid lock contention.
- A Collection_Run executes as a background task tracked by a `run_id`. The UI polls run status; the API always returns the *actual* status recorded by the orchestrator (Requirement 13.4).
- Playwright runs headless browser contexts. Targets are processed sequentially (or with a small bounded concurrency) to stay polite to the source and keep memory predictable on a laptop.
- The server binds to `127.0.0.1` only; the SPA is configured with a base URL of the local server, satisfying "communicate only with the local API_Server" (Requirement 13.5). This is a single-user local tool with no authentication; because it binds to loopback only, it is not network-exposed. If the user ever needs LAN access, authentication must be added first — this is called out in the run instructions.

## Components and Interfaces

### Config Manager

Owns a single `config.yaml` and exposes typed configuration. All tunables live here so behavior is reproducible across machines.

```python
@dataclass
class RetryPolicy:
    max_attempts: int = 3          # Requirement 5.4
    wait_seconds: float = 5.0      # Requirement 5.4 (interval between attempts)
    backoff_multiplier: float = 1.0  # 1.0 = fixed interval; >1.0 = exponential

@dataclass
class AnalysisConfig:
    holding_window_days: int = 365         # Requirement 10 holding window
    positive_return_threshold: float = 0.0 # fraction; e.g. 0.10 = +10% (Requirement 10)

@dataclass
class ValidationConfig:
    enabled: bool = False
    superstar_subset: list[str] = field(default_factory=list)   # Requirement 14.1
    mutual_fund_subset: list[str] = field(default_factory=list)

@dataclass
class CadenceConfig:
    # offsets expressed as the publication lag after period end
    superstar_holdings_lag_days: int = 11   # quarterly + 11 days
    mutual_fund_lag_days: int = 11          # monthly + 11 days
    # bulk/block deals are end-of-day

@dataclass
class AIConfig:
    provider: str | None = None      # None => AI disabled (Requirement 12.2)
    options: dict = field(default_factory=dict)
```

### Collection_Scheduler

Decides whether a source needs collection. Pure function over (source, last completion timestamp, now, cadence config, force flag).

```python
class CollectionScheduler:
    def needs_collection(
        self,
        source: SourceType,
        last_completed_at: datetime | None,
        now: datetime,
        cadence: CadenceConfig,
        force: bool,
    ) -> CollectionDecision: ...
```

`CollectionDecision` is one of `COLLECT` or `SKIP_UP_TO_DATE`, plus an explanatory reason.

**Cadence rules (Requirement 4):**
- **Superstar holdings (quarterly + 11 days):** The expected-available data for the most recent quarter becomes available 11 days after quarter end. Data is "current" if `last_completed_at` is at or after the publication date of the most recently published reporting period.
- **Mutual fund holdings (monthly + 11 days):** same logic with month-end + 11 days.
- **Bulk/block deals (end-of-day):** data is "current" if `last_completed_at` is at or after today's market close (EOD); otherwise collection is due.
- **Forced refresh (Requirement 4.2 vs 4.3):** A forced refresh collects *only* when the stored data is **not** current relative to cadence. If the data is already current, the scheduler reports "up to date" and skips, even under force. (This is the explicit reconciliation of 4.2 and 4.3: force does not override a genuinely up-to-date source.)

### Retry_Handler

Centralized, configurable retry used by Scraper, Enrichment_Service, and AI_Adapter.

```python
class RetryHandler:
    def __init__(self, policy: RetryPolicy): ...

    def run(self, operation: Callable[[], T], *, op_name: str) -> RetryResult[T]:
        """Attempt operation up to policy.max_attempts, waiting
        policy.wait_seconds * backoff before each re-attempt.
        Returns RetryResult.success(value) or RetryResult.terminal_failure(error)."""
```

- Waits the configured interval before each re-attempt while attempts remain below the maximum (Requirement 5.2).
- After the maximum attempts, returns a terminal failure (Requirement 5.3) rather than raising past the caller, so callers can record-and-continue.

### Scraper

Wraps Playwright. For each source it implements a **hybrid extraction strategy**: prefer intercepting the JSON/XHR responses that hydrate Trendlyne grids; fall back to DOM table extraction when the payload is not directly usable. Every extracted row is returned as an ordered mapping of *source column name -> raw value*, preserving original column names for the Schema_Manager.

```python
class Scraper(Protocol):
    def collect_superstar_holdings(self, category: SuperstarCategory,
                                   targets: list[str]) -> Iterator[RawRecord]: ...
    def collect_bulk_block_deals(self) -> Iterator[RawRecord]: ...
    def collect_mutual_fund_holdings(self, targets: list[str]) -> Iterator[RawRecord]: ...

@dataclass
class RawRecord:
    source: SourceType
    entity: str            # superstar name / fund name / transacting entity
    columns: "OrderedDict[str, str | None]"  # source-column-name -> raw value
    scraped_at: datetime
```

Per-target failures are isolated: if a target exhausts the Retry_Policy, the scraper records a collection error for that target and continues with remaining targets (Requirements 1.6, 8.2-style isolation). The orchestrator never aborts a run because one target failed.

### Schema_Manager

Maps `RawRecord.columns` into the Data_Store while tolerating unknown and missing columns (Requirement 7). It uses a **hybrid normalized + flexible model**:

- A small set of **core normalized fields** that the analytics depend on (source, entity, stock identifier, reporting period, and for deals: deal type/qty/price/date). These are extracted from raw columns via a per-source, ordered list of candidate column-name aliases.
- A **flexible column map** (`extra_columns`) storing every source column name and its raw value as JSON, so new columns are never discarded (Requirement 7.1) and original names are preserved (Requirement 7.3).
- A registry of **seen columns per source**. When a previously seen column is missing from a new record, the record is persisted with an explicit `null` missing-value marker for that column (Requirement 7.2).

```python
class SchemaManager:
    def normalize(self, raw: RawRecord) -> NormalizedRecord: ...
    def register_columns(self, source: SourceType, names: Iterable[str]) -> None: ...
    def apply_missing_markers(self, source: SourceType,
                              columns: dict[str, str | None]) -> dict[str, str | None]:
        """Ensure every previously-seen column for `source` is present;
        absent columns get a None marker."""
```

### Data_Store

SQLite (WAL mode) accessed via SQLAlchemy. Responsibilities:
- Persist Holding/BulkDeal/MutualFund records locally (Requirement 6.1).
- Deduplicate via upsert on the natural key (Requirement 6.2).
- Retain records across runs (Requirement 6.3).
- Record per-source completion timestamps (Requirement 4.4).
- On retention/IO failure, surface a structured error to the caller but allow operations to continue where possible (Requirement 6.4).

```python
class DataStore:
    def upsert_record(self, rec: NormalizedRecord) -> UpsertOutcome: ...   # inserted|updated
    def record_completion(self, source: SourceType, period_key: str, ts: datetime) -> None: ...
    def last_completion(self, source: SourceType) -> datetime | None: ...
    def query_holdings(self, filters: HoldingFilters) -> list[HoldingRecord]: ...
    def attach_enrichment(self, stock_id: str, data: EnrichmentData) -> None: ...
```

**Natural key for deduplication:** `(source, entity, stock_id, reporting_period)` for holdings and mutual funds; `(source, entity, stock_id, deal_date, deal_type, quantity, price)` for bulk/block deals (deals are point-in-time events, so quantity/price/date are part of identity).

### Enrichment_Service

Retrieves supplementary stock data from Yahoo Finance via a `PriceDataProvider` interface (default: yfinance). Caches results in the Data_Store and uses the Retry_Handler.

```python
class PriceDataProvider(Protocol):
    def get_stock_info(self, symbol: str) -> StockInfo | None: ...
    def get_price_history(self, symbol: str, start: date, end: date) -> list[PricePoint]: ...

class EnrichmentService:
    def enrich(self, stock_ids: list[str]) -> EnrichmentSummary: ...
```

- On per-stock failure after retries: record an enrichment error and continue (Requirement 8.2).
- On "no data" for a symbol: mark the stock as "no enrichment data available", treat enrichment as completed (not failed), and continue (Requirement 8.3).
- Trendlyne stock identifiers are mapped to Yahoo symbols (NSE tickers map to a `.NS` suffix; BSE to `.BO`). The mapping is stored so it can be corrected.

### Analysis_Engine

Pure functions over stored records. All formulas are defined explicitly (see Data Models -> Analytical Definitions).

```python
class AnalysisEngine:
    def industry_focus(self, period: ReportingPeriod | None) -> IndustryFocusResult: ...
    def investor_success_rate(self, superstar: str,
                              cfg: AnalysisConfig) -> SuccessRateResult: ...
    def combination_success_rate(self, superstars: list[str], cfg: AnalysisConfig,
                                 min_common_picks: int | None) -> CombinationResult: ...
```

### AI_Adapter

```python
class AIAdapter(Protocol):
    def analyze(self, payload: AIAnalysisRequest) -> AIAnalysisResult: ...

class NullAIAdapter:        # used when no provider configured
    """Reports 'AI not configured'; never raises into core flows."""
```

The API constructs a concrete adapter only when `AIConfig.provider` is set. All AI calls go through the Retry_Handler; a terminal AI failure is reported to the user and leaves stored data unchanged (Requirement 12.5). Non-AI endpoints never depend on the adapter (Requirements 12.2, 12.3).

### API_Server (selected endpoints)

| Method | Path | Purpose | Requirements |
|---|---|---|---|
| POST | `/api/collect` | Start a Collection_Run (`source`, `validation`, `force`) | 1,2,3,4,13.1,14.2 |
| GET | `/api/runs/{run_id}` | Actual run status | 13.4 |
| GET | `/api/holdings`, `/api/deals`, `/api/funds` | List stored records | 13.2, 14.3 |
| POST | `/api/enrich` | Enrich stocks | 8 |
| GET | `/api/analysis/industry-focus` | Industry focus | 9, 13.3 |
| GET | `/api/analysis/success-rate` | Investor success rate | 10, 13.3 |
| GET | `/api/analysis/combinations` | Combination analysis | 11, 13.3 |
| POST | `/api/ai/analyze` | AI analysis (if configured) | 12 |
| GET | `/api/config`, `PUT /api/config` | Read/update config incl. validation subset & retry policy | 5.4, 14.1 |
| GET | `/api/health` | Reports missing local tooling | 15.3 |

### Web_UI

React SPA with views: Collection (trigger runs per source, validation toggle, force toggle, live status), Data (tables for holdings/deals/funds), Analysis (industry focus, success rate, combinations, each showing the formula and parameters used), and Settings (retry policy, validation subset, analysis parameters, AI provider). It communicates only with the local API server.

## Data Models

### Core Stored Entities

```python
@dataclass
class NormalizedRecord:
    source: SourceType          # INDIVIDUAL | INSTITUTIONAL | FII | BULK_BLOCK | MUTUAL_FUND
    entity: str                 # superstar/fund/transacting-entity name
    stock_id: str
    reporting_period: str | None  # e.g. "2024-Q1" or "2024-03"; None for deals
    # deal-only fields
    deal_type: str | None = None
    quantity: float | None = None
    price: float | None = None
    deal_date: date | None = None
    # flexible storage
    extra_columns: dict[str, str | None] = field(default_factory=dict)  # source-name -> raw value
    scraped_at: datetime | None = None
```

### Database Tables (conceptual)

```mermaid
erDiagram
    HOLDINGS {
        int id PK
        string source
        string entity
        string stock_id
        string reporting_period
        json extra_columns
        datetime scraped_at
    }
    BULK_DEALS {
        int id PK
        string source
        string entity
        string stock_id
        string deal_type
        float quantity
        float price
        date deal_date
        json extra_columns
        json shareholding_overview
    }
    MUTUAL_FUND_HOLDINGS {
        int id PK
        string fund_name
        string stock_id
        float holding_change
        string reporting_period
        json extra_columns
    }
    STOCKS {
        string stock_id PK
        string yahoo_symbol
        string industry
        json enrichment_data
        string enrichment_status
    }
    PRICE_HISTORY {
        string stock_id FK
        date price_date
        float close_price
    }
    SOURCE_COLUMNS {
        string source
        string column_name
        datetime first_seen
    }
    COLLECTION_STATE {
        string source PK
        string period_key
        datetime completed_at
    }
    COLLECTION_ERRORS {
        int id PK
        string run_id
        string source
        string target
        string message
        datetime occurred_at
    }
    HOLDINGS ||--o| STOCKS : references
    MUTUAL_FUND_HOLDINGS ||--o| STOCKS : references
    BULK_DEALS ||--o| STOCKS : references
    STOCKS ||--o{ PRICE_HISTORY : has
```

Unique constraints implement deduplication:
- `HOLDINGS`: unique `(source, entity, stock_id, reporting_period)`.
- `MUTUAL_FUND_HOLDINGS`: unique `(fund_name, stock_id, reporting_period)`.
- `BULK_DEALS`: unique `(source, entity, stock_id, deal_date, deal_type, quantity, price)`.

### Analytical Definitions (explicit math for the non-expert user)

These definitions are the single source of truth for the analytics and are displayed in the UI alongside results.

**1. Industry Focus (Requirement 9).** Given a set of Holding_Records H (optionally filtered to a reporting period), for each industry i, the focus count is:

```
focus(i) = | { h in H : industry(stock(h)) == i } |
```

The result is the list of `(industry, count)` pairs. Stocks with unknown industry are grouped under `"Unknown"`. If `H` is empty after filtering, the result is empty with an explanatory message (Requirement 9.3).

**2. Pick Return.** For a Holding_Record with reporting period start price `P_start` (the close price on/after the period's publication date) and a price `P_end` at `P_start_date + holding_window_days`:

```
return(pick) = (P_end - P_start) / P_start
```

A pick is a **success** when `return(pick) >= positive_return_threshold` (both `holding_window_days` and `positive_return_threshold` come from `AnalysisConfig`).

**3. Investor Success Rate (Requirement 10).** For a Superstar s, let `Picks(s)` be the s holdings for which both `P_start` and `P_end` are available (evaluable picks). Picks missing required price data are **excluded** and counted separately (Requirement 10.3):

```
evaluable(s)  = { p in Picks(s) : price data available for p }
successes(s)  = { p in evaluable(s) : return(p) >= positive_return_threshold }
success_rate(s) = 100 * |successes(s)| / |evaluable(s)|      if |evaluable(s)| > 0
                = undefined (reported as "no evaluable picks") otherwise
```

The result always reports `success_rate`, `evaluable_count`, `excluded_count`, and the `positive_return_threshold` and `holding_window_days` used (Requirement 10.4).

**4. Combination Success Rate (Requirement 11).** For a combination C of Superstars (size >= 2), the **common picks** are stocks held by *every* member of C:

```
common(C) = intersection over s in C of { stock_id : s holds stock_id }
```

The combination's success rate treats each common pick once and applies the same success criterion using the earliest available `P_start` among members:

```
evaluable_common(C) = { stock in common(C) : price data available }
combo_success_rate(C) = 100 * |{ stock in evaluable_common(C) : return(stock) >= threshold }|
                              / |evaluable_common(C)|        if |evaluable_common(C)| > 0
```

Combinations with `|common(C)| < min_common_picks` are excluded when the user specifies a minimum (Requirement 11.3). Results are ranked by `combo_success_rate` descending (Requirement 11.2).

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

The properties below cover the deterministic, input-sensitive logic of the system: the Collection_Scheduler, Schema_Manager, Data_Store deduplication, Retry_Handler, and the Analysis_Engine. Scraping, Yahoo Finance I/O, AI provider calls, and UI rendering are validated with example/integration tests instead (see Testing Strategy), because their behavior depends on external services rather than on input variation.

### Property 1: Normalization preserves required core fields

*For any* raw record of a given source type whose source columns include the fields required for that type, the normalized record preserves those core fields: holdings carry entity, stock_id, and reporting_period; bulk/block deals carry stock_id, entity, deal_type, quantity, price, and deal_date; mutual fund records carry fund name, stock_id, holding-change, and reporting_period.

**Validates: Requirements 1.4, 2.2, 2.3, 3.2**

### Property 2: Flexible column storage preserves every source column and its name

*For any* raw record with an arbitrary set of source columns, the stored record's flexible column map contains an entry for every source column, keyed by the original source column name, with no column discarded.

**Validates: Requirements 7.1, 7.3**

### Property 3: Absent previously-seen columns get a missing-value marker

*For any* set of previously-seen columns for a source and *any* subsequently extracted record, every previously-seen column is present in the stored record, with an explicit missing-value marker for each column absent from the new record, regardless of which column is absent.

**Validates: Requirements 7.2**

### Property 4: Collection respects the validation subset

*For any* configured validation subset and *any* universe of candidate targets, a validation-mode Collection_Run collects data only for targets contained in the configured subset (the set of collected targets is a subset of the configured subset).

**Validates: Requirements 1.5, 3.3, 14.2**

### Property 5: Failures are isolated and every target is processed

*For any* sequence of per-target outcomes (success, terminal failure after retry exhaustion, or no-data), every target is processed, each failure is recorded as an error, and no failure prevents processing of subsequent targets; the number of recorded errors equals the number of terminal failures.

**Validates: Requirements 1.6, 8.2, 8.3**

### Property 6: Cadence decision is correct for all currentness/force combinations

*For any* last-completion timestamp, current time, cadence configuration, and force flag, the scheduler decides SKIP-up-to-date when the stored data is current relative to the source's Publication_Cadence (including when a forced refresh is requested), and decides COLLECT when the stored data is not current.

**Validates: Requirements 4.1, 4.2, 4.3**

### Property 7: Completion timestamp round-trips

*For any* source and completion timestamp, recording the completion and then reading the most recent completion for that source returns the recorded timestamp.

**Validates: Requirements 4.4**

### Property 8: Retry honors the configured policy

*For any* retry policy and *any* operation that fails a chosen number of times before succeeding or always fails, the Retry_Handler attempts the operation at most `max_attempts` times, waits the configured interval before each re-attempt (number of waits equals attempts minus one), returns success on the first successful attempt, and reports a terminal failure if and only if all `max_attempts` attempts fail.

**Validates: Requirements 5.1, 5.2, 5.3, 5.4**

### Property 9: Persistence deduplicates by natural key and retains data

*For any* sequence of records persisted across one or more runs, the Data_Store contains exactly one row per distinct natural key, a re-persisted key updates the existing row to the latest values rather than creating a duplicate, every persisted key remains queryable afterward, and querying a persisted record returns the stored values.

**Validates: Requirements 6.1, 6.2, 6.3**

### Property 10: Industry-focus aggregation conserves counts and respects the period filter

*For any* set of Holding_Records and *any* optional reporting-period filter, the industry-focus result reports, per industry, exactly the number of (filtered) holdings in that industry; the sum of all per-industry counts equals the number of holdings passing the filter; every counted holding belongs to the filtered period; and when no holdings pass the filter the result is empty with an explanatory message.

**Validates: Requirements 9.1, 9.2, 9.3**

### Property 11: Success-rate computation matches its definition

*For any* set of a Superstar's picks with synthetic price data, the success rate equals 100 times the count of evaluable picks whose return meets the positive-return threshold divided by the count of evaluable picks; picks lacking required price data are excluded and reported in the excluded count; the rate lies in the range [0, 100] whenever there is at least one evaluable pick; and the result reports the threshold and holding window used.

**Validates: Requirements 10.1, 10.2, 10.3, 10.4**

### Property 12: Combination analysis uses set intersection, filters by minimum, and ranks descending

*For any* set of Superstar portfolios and *any* minimum-common-picks value, the common picks of each evaluated combination equal the set intersection of its members' held stocks, every returned combination has a common-pick count at least the configured minimum, and the returned combinations are ordered by success rate in non-increasing order.

**Validates: Requirements 11.1, 11.2, 11.3**

## Error Handling

The system favors **record-and-continue** over **abort** for any failure that affects a single target, and surfaces structured errors to the user without crashing the run.

| Failure | Detection | Handling | Requirement |
|---|---|---|---|
| Superstar/fund profile unreachable | Retry_Handler returns terminal failure | Record a `COLLECTION_ERRORS` row for that target; continue with remaining targets | 1.6 |
| Network/scrape transient error | Operation raises | Retry up to `max_attempts` with configured wait before reporting terminal failure | 5.1-5.3 |
| Yahoo enrichment fails after retries | Provider raises terminally | Record enrichment error for that stock; continue with remaining stocks | 8.2 |
| Yahoo returns no data | Provider returns `None` | Mark stock `enrichment_status = "no_data"`; treat as completed; continue | 8.3 |
| Missing price data for a pick | Price lookup returns nothing | Exclude pick from success-rate; increment `excluded_count`; report it | 10.3 |
| Data retention/IO failure | DB write/read raises | Surface a structured retention-failure report; allow collection/analysis to continue where possible | 6.4 |
| Analysis filters match nothing | Empty result set | Return empty result with explanatory message | 9.3 |
| AI provider not configured | `AIConfig.provider is None` | Use `NullAIAdapter`; all non-AI features unaffected | 12.2 |
| AI provider failing | Adapter call fails / times out | Non-AI features remain available; AI call retried then reported | 12.3, 12.5 |
| AI failure after retries | Retry_Handler terminal failure | Report failure; leave stored data unchanged (no mutation) | 12.5 |
| Validation results can't be displayed | UI/serialization error | Run still completes; report display failure to user | 14.4 |
| Required local tool missing | Health check probes for Playwright + browser | Report the missing tool and reference its setup instruction | 15.3 |

All errors recorded during a Collection_Run are associated with the `run_id` and exposed via the run-status endpoint so the UI reflects the actual outcome (Requirement 13.4).

## Testing Strategy

The system uses a **dual approach**: property-based tests for the deterministic, input-sensitive logic, and example/integration/smoke tests for external I/O, UI, and configuration.

### Property-Based Tests

- **Library:** `hypothesis` (Python).
- **Iterations:** each property test runs a minimum of 100 generated examples.
- **Tagging:** each property test is tagged with a comment in the format `Feature: superstar-investor-tracker, Property {number}: {property_text}` and references the design property it implements.
- **Scope:** Properties 1-12 above. Generators produce: raw records with random/aliased/missing/extra source columns (Properties 1-3); random target universes and validation subsets (Property 4); random sequences of per-target success/failure/no-data outcomes (Property 5); random timestamps, cadence configs, and force flags (Property 6); random source/timestamp pairs (Property 7); random retry policies and fail-counts with an injected fake clock to record waits (Property 8); random record sets with duplicate natural keys across simulated runs (Property 9); random holdings with industries and periods (Property 10); random picks with synthetic price series (Property 11); random portfolios and minimum-common-picks values (Property 12).
- External dependencies (Playwright, yfinance, AI provider, DB IO) are replaced with in-memory fakes/mocks in property tests so the logic is tested in isolation and 100+ iterations stay fast and free of network cost.

### Example / Unit Tests

- Schema_Manager: concrete fixtures of real-world Trendlyne column layouts (and a column-rename across runs).
- Enrichment no-data and error branches with a mocked provider.
- Data retention failure (6.4), AI not-configured (12.2), AI failing (12.3), AI pass-through (12.4), AI no-mutation on failure (12.5) with injected adapters/stores.
- Validation display failure (14.4) and missing-tool health report (15.3).
- API endpoint tests for initiating runs per source (13.1), listing records (13.2), requesting analyses (13.3), and status reflecting orchestrator state (13.4).

### Integration Tests

- Scraper against **saved HTML/JSON fixtures** captured from each Trendlyne source (1.1-1.3, 2.1, 3.1): assert one record per row and correct field extraction. These use the hybrid network-interception/DOM strategy against recorded payloads, so they run offline and deterministically.
- End-to-end enrichment (8.1) against a recorded Yahoo response.
- A full collect-then-analyze flow over a tiny fixture dataset (validation-mode happy path, 14.3).

### Smoke Tests

- SPA base URL is localhost and the server binds `127.0.0.1` only (13.5).
- Presence of Ubuntu and CentOS setup/run instructions and local-tooling install instructions (15.1, 15.2).

### Why PBT does not cover everything

Scraping (1.1-1.3, 2.1, 3.1), Yahoo enrichment I/O (8.1), AI provider behavior (Requirement 12), UI rendering (13.2, 13.3), and documentation/configuration checks (Requirement 15, 13.5) depend on external services, rendering, or one-time setup rather than on input variation. Running these 100+ times would not surface more bugs than a few representative examples, so they are validated with integration, example, and smoke tests instead.
