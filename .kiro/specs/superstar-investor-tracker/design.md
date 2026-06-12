# Design Document

## Overview

The Superstar Investor Tracker is a local-first, full-stack application that collects Indian-market investment data from Trendlyne (superstar holdings, bulk/block deals, mutual fund holdings), enriches it with Yahoo Finance price data, runs it through an explicit, separately-testable staged pipeline, persists it to a local database, and runs analyses (industry focus, investor success rate and scorecards, cross-investor consensus, investor-combination success rate, and quarterly position-change tracking). It exposes a local web UI backed by a local API server, and provides a pluggable AI adapter for future AI-driven analysis.

The dominant architectural fact is that **Trendlyne actively blocks anonymous and headless browser access** (verified: a headless Playwright browser receives HTTP 403 from the WAF/CDN, even after a valid session exists). The collection design is built around that constraint: the user authenticates once in a visible browser, the session is persisted on disk in a browser profile directory, and all collection runs reuse that profile in **headed** mode.

A second defining fact is that the holdings data is a **time series**, not a single snapshot. Each superstar-stock position carries a full quarterly holding-% series, from which the system derives entry quarter, position status (ACTIVE/EXITED), and — combined with Yahoo prices — realistic **investable returns** that account for disclosure lag.

### Design Goals

The design is driven by the constraints in the requirements and the key context provided:

1. **Local-first and portable.** The entire system runs on the user's laptop, with no mandatory external services. It must run on both Ubuntu and CentOS. This pushes toward a self-contained runtime (Python) and a zero-configuration, file-based database (SQLite), plus small on-disk JSON caches (investor directory, price cache) under the user's home directory.
2. **Authenticated, headed scraping past the WAF.** Because Trendlyne blocks headless browsers, the scraper uses a **persistent authenticated browser context** (Playwright `launch_persistent_context` over a `user_data_dir` profile). The user logs in once via a headed browser (`python -m tracker login`); the session persists and is reused. Collection runs must also run **headed** — a valid session alone is not sufficient; headless is blocked regardless (Requirement 2).
3. **Resilient to evolving sources.** Trendlyne is a dynamic, JavaScript-driven site whose tables add and rename columns over time. The scraper drives Playwright and a *schema-flexible* storage model so new or missing columns never break collection (Requirement 9).
4. **Staged, separately-testable pipeline.** Collected raw rows flow through explicit stages (filter → reduce → transform/normalize → enrich → load), each of which exposes its output so it can be tested in isolation and nothing collected is silently dropped (Requirement 10).
5. **Cadence-aware collection.** Collection is expensive and sources publish on fixed schedules, so the system skips work that would be redundant: Individual/Institutional/FII holdings are quarterly, mutual funds monthly, bulk/block deals end-of-day (Requirement 6).
6. **Realistic, transparent analytics.** The user is a non-expert in statistics and trading, so every formula is defined explicitly and surfaced in the UI. Returns are computed from a **disclosure-lag entry date** (~45 days after quarter-end) to avoid look-ahead bias, and the **survivorship-bias** caveat is surfaced rather than hidden (Requirements 12, 14).
7. **Graceful degradation.** Enrichment failures, price-fetch failures, AI failures, retention failures, and display failures must never abort the broader workflow. Unpriced positions are kept and flagged rather than discarded (Requirements 8, 10.7, 11.4, 12.5, 17.2, 17.3, 19.4).
8. **Pluggable AI.** AI is strictly optional and isolated behind an adapter interface; the system is fully functional without it (Requirement 17).

### Technology Choices

| Concern | Choice | Rationale |
|---|---|---|
| Language / runtime | Python 3.11+ | First-class Playwright and yfinance bindings; portable across Ubuntu/CentOS; strong data-analysis ecosystem. |
| API server | FastAPI + Uvicorn | Async-friendly, lightweight, auto-generated OpenAPI docs, easy to bind to `127.0.0.1` only. |
| Scraping | Playwright (Python) `launch_persistent_context` (headed) | A persistent profile directory carries the user's authenticated session past the WAF; headed mode is mandatory because Trendlyne returns 403 to headless browsers even with a valid session. The browser also intercepts JSON/XHR responses and falls back to DOM extraction. |
| Auth / session | One-time headed login persisted to a `user_data_dir` profile (`~/.tracker-browser-profile`) | Avoids storing or replaying credentials; Playwright persists cookies/localStorage to disk and reuses them on every run. |
| Enrichment / prices | yfinance behind a `PriceProvider` protocol, fronted by an on-disk `PriceCache` | yfinance is the de-facto free Yahoo client but is rate-limit-prone and layout-sensitive, so it is wrapped behind a protocol with persistent JSON caching and record-and-continue error handling. Past `(ticker, date)` closes are immutable and cached forever; the current price is cached per calendar day. |
| Data store | SQLite via SQLAlchemy | File-based, zero-config, portable, transactional; ideal for a single-user local-first app. |
| Pipeline | Pure Python staged functions (`tracker/pipeline/stages.py`) | Each stage is a small pure function with an explicit input/output dataclass, trivially unit- and property-testable. |
| Analysis | Pure Python (`statistics`, `itertools`) over stored records | Pure functions over stored records and time series; easy to property-test. |
| Frontend | React + Vite SPA, served as static assets by FastAPI | Single deployable; communicates only with the local API server. |
| Retry | A configurable `RetryHandler` (custom, thin wrapper over a backoff loop) | Centralizes the Retry_Policy so scraping, enrichment, and AI all share one configurable mechanism. |
| CLI | `python -m tracker {login,discover,serve}` (argparse) | Login and discovery require a visible browser and are run once/occasionally from the terminal; `serve` starts the local API + UI. |

> Research note: Public summaries indicate the official Yahoo Finance API is discontinued and libraries such as `yfinance` rely on a mix of API calls and HTML scraping, which makes them sensitive to Yahoo layout changes and rate limiting ([yfinance reliability discussion](https://medium.com/@trading.dude/why-yfinance-keeps-getting-blocked-and-what-to-use-instead-92d84bb2cc01), [Yahoo API alternatives](https://eodhd.medium.com/exploring-alternatives-to-the-yahoo-finance-api-aa0415085cc5)). For Playwright, the recommended resilient pattern is to intercept the JSON network calls that hydrate a grid where possible and fall back to full rendering ([JavaScript tables scraping](https://www.webscrapingapi.com/find-out-how-to-scrape-javascript-tables-with-python), [Playwright scraping guide](https://scrapfly.io/blog/web-scraping-with-playwright/)). Content was rephrased for compliance with licensing restrictions. These findings inform the `PriceProvider`/`PriceCache` abstraction and the persistent-context scraper strategy below. The headless-block / persistent-profile workaround and the headed-collection requirement were confirmed empirically against the live site, not from public documentation.

## Architecture

The system is a layered monolith: one Python process serves the API and static UI, drives the Playwright browser (which reuses an on-disk authenticated profile), runs the staged pipeline, and owns the local database file.

```mermaid
graph TD
    subgraph Browser["Local Browser (UI)"]
        UI[Web_UI - React SPA]
    end

    subgraph CLI["CLI (python -m tracker)"]
        LOGIN[login - headed]
        DISCOVER[discover - headed]
        SERVE[serve]
    end

    subgraph Process["Local Python Process (127.0.0.1 only)"]
        API[API_Server - FastAPI]
        ORCH[Collection Orchestrator]
        SCHED[Collection_Scheduler]
        RETRY[Retry_Handler]
        BR[Browser/Auth - persistent context, headed]
        DISC[Discovery - paginated index]
        SS[Superstar extractor - ticker + quarterly series]
        PAR[Parallel fetcher - multi-tab]
        SCHEMA[Schema_Manager]
        PIPE[Pipeline - filter/reduce/transform/enrich/load]
        ENRICH[Enrichment / PriceCache]
        ANALYZE[Analysis_Engine + returns]
        AI[AI_Adapter Interface]
        CFG[Config Manager]
    end

    subgraph Storage["Local Disk"]
        DB[(SQLite Data_Store)]
        PROFILE[(~/.tracker-browser-profile)]
        INVCACHE[(~/.tracker-investor-cache.json)]
        PRICECACHE[(~/.tracker-price-cache.json)]
        CFGFILE[(config.yaml)]
    end

    subgraph External["External Sources"]
        TL[Trendlyne - WAF blocks headless]
        YF[Yahoo Finance / yfinance]
        AIP[Optional AI Provider]
    end

    UI -->|HTTP localhost| API
    LOGIN --> BR
    DISCOVER --> DISC
    SERVE --> API
    API --> ORCH
    API --> ANALYZE
    API --> AI
    API --> CFG
    ORCH --> SCHED
    ORCH --> DISC
    ORCH --> PAR
    ORCH --> PIPE
    PAR --> BR
    BR --> SS
    PIPE --> ENRICH
    PIPE --> SCHEMA
    ENRICH --> PRICECACHE
    ENRICH -.fetch.-> YF
    SCHEMA --> DB
    PIPE --> DB
    ANALYZE --> DB
    DISC --> INVCACHE
    BR --> PROFILE
    CFG --> CFGFILE
    BR -.headed scrape.-> TL
    DISC -.headed scrape.-> TL
    AI -.optional.-> AIP
```

### Login and Discovery Flow (one-time / occasional, headed)

```mermaid
sequenceDiagram
    participant U as User
    participant CLI as CLI
    participant BR as Browser (headed, persistent)
    participant P as ~/.tracker-browser-profile
    participant TL as Trendlyne

    U->>CLI: python -m tracker login
    CLI->>BR: launch_persistent_context(user_data_dir=P, headless=False)
    BR->>TL: open homepage/login
    U->>BR: log in manually, close window
    BR->>P: persist cookies / localStorage

    U->>CLI: python -m tracker discover
    CLI->>BR: launch_persistent_context(P, headless=False)
    loop per category (Individual, Institutional, FII)
        BR->>TL: open /portfolio/superstar-shareholders/index/{cat}/
        loop client-side "Next" pagination
            BR->>TL: click Next, read investor links
        end
    end
    BR->>INVCACHE: save Investor_Directory (~/.tracker-investor-cache.json)
```

### Collection Flow (headed, reuses session)

```mermaid
sequenceDiagram
    participant U as Web_UI
    participant A as API_Server
    participant O as Orchestrator
    participant S as Collection_Scheduler
    participant PAR as Parallel fetcher
    participant SS as Superstar extractor
    participant PIPE as Pipeline
    participant D as Data_Store

    U->>A: POST /collect {source, validation?, force?}
    A->>O: start run (returns run_id)
    A-->>U: 202 Accepted {run_id}
    O->>S: needsCollection(source, force)?
    alt up to date
        S-->>O: SKIP (report up to date)
    else due
        O->>PAR: fetch_batch(profile URLs from Investor_Directory)
        Note over PAR: one persistent context, bounded tabs, polite pacing
        PAR-->>SS: page per target
        SS-->>PIPE: HoldingSeries[] (ticker + quarterly series)
        PIPE->>PIPE: filter -> reduce -> transform -> enrich
        PIPE->>D: load EnrichedPosition + TimeseriesRow (dedup by natural key)
        alt a target fails after retries
            PAR-->>O: record collection error, continue remaining
        end
    end
    O->>D: record completion timestamp
    U->>A: GET /runs/{run_id}/status (polling)
    A-->>U: actual status from Data_Store
```

### Process and Concurrency Model

- A single FastAPI process owns the SQLite file. Writes are serialized through a single writer (SQLite in WAL mode) to avoid lock contention.
- A Collection_Run executes as a background task tracked by a `run_id`. The UI polls run status; the API always returns the *actual* status recorded by the orchestrator (Requirement 18.5).
- Playwright runs in **headed** mode using `launch_persistent_context` over the on-disk profile, so the user's authenticated session is sent with every request. This is mandatory: a headless browser is blocked (403) by Trendlyne even with a valid session.
- **Parallel collection** opens **one** persistent context and fetches multiple targets across multiple **tabs**, processed in batches bounded by a configurable concurrency limit (default 3) with polite pacing between page loads (Requirement 21). See the note in the Parallel fetcher component on the current limitation of synchronous Playwright tabs.
- The server binds to `127.0.0.1` only; the SPA is configured with a base URL of the local server, satisfying "communicate only with the local API_Server" (Requirement 18.6). This is a single-user local tool with no authentication; because it binds to loopback only, it is not network-exposed. If the user ever needs LAN access, authentication must be added first — this is called out in the run instructions.

## Components and Interfaces

### Config Manager

Owns a single `config.yaml` and exposes typed configuration. All tunables live here so behavior is reproducible across machines.

```python
@dataclass
class RetryPolicy:
    max_attempts: int = 3          # Requirement 7.4
    wait_seconds: float = 5.0      # Requirement 7.4 (interval between attempts)
    backoff_multiplier: float = 1.0  # 1.0 = fixed interval; >1.0 = exponential

@dataclass
class AnalysisConfig:
    holding_window_days: int = 365         # Requirement 14 holding window
    positive_return_threshold: float = 0.0 # fraction; e.g. 0.10 = +10% (Requirement 14)

@dataclass
class ValidationConfig:
    enabled: bool = False
    superstar_subset: list[str] = field(default_factory=list)   # Requirement 19.1
    mutual_fund_subset: list[str] = field(default_factory=list)

@dataclass
class CadenceConfig:
    # offsets expressed as the publication lag after period end
    superstar_holdings_lag_days: int = 11   # quarterly + 11 days
    mutual_fund_lag_days: int = 11          # monthly + 11 days
    # bulk/block deals are end-of-day

@dataclass
class AIConfig:
    provider: str | None = None      # None => AI disabled (Requirement 17.2)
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

**Cadence rules (Requirement 6):**
- **Superstar holdings (quarterly):** Individual, Institutional, and FII holdings publish quarterly; the most recent quarter's data becomes available `superstar_holdings_lag_days` (default 11) after quarter end. Data is "current" if `last_completed_at` is at or after that publication date.
- **Mutual fund holdings (monthly):** same logic with month-end + `mutual_fund_lag_days` (default 11).
- **Bulk/block deals (end-of-day):** data is "current" if `last_completed_at` is at or after today's market close (EOD); otherwise collection is due.
- **Forced refresh (Requirement 6.2 vs 6.3):** A forced refresh collects *only* when the stored data is **not** current relative to cadence. If the data is already current, the scheduler reports "up to date" and skips, even under force.
- **Collection priority order (Requirement 6.6):** when multiple sources are collected without an explicit per-source order, they are collected in the order Individual → Institutional → FII → Mutual Funds.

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

- Waits the configured interval before each re-attempt while attempts remain below the maximum (Requirement 7.2).
- After the maximum attempts, returns a terminal failure (Requirement 7.3) rather than raising past the caller, so callers can record-and-continue.

### Browser / Auth Session (`scraper/browser.py`)

The foundation of all collection. Wraps Playwright's persistent context so the user's authenticated session survives across runs and bypasses the WAF.

```python
DEFAULT_PROFILE_DIR = Path.home() / ".tracker-browser-profile"
PROFILE_ENV_VAR = "TRACKER_BROWSER_PROFILE"   # override profile location

def get_profile_dir() -> Path: ...
def profile_exists() -> bool: ...             # has the profile been initialized?

def login_interactive(url: str = LOGIN_URL, *, profile_dir: Path | None = None,
                      timeout_ms: int = 0) -> None:
    """Open a HEADED Chromium with launch_persistent_context(user_data_dir=profile)
    so the user can log in once; cookies/localStorage persist to disk."""

def fetch_with_persistent_context(url: str, *, profile_dir: Path | None = None,
                                  nav_timeout_ms: int = 30_000,
                                  headless: bool = False) -> tuple[list[Any], str]:
    """Navigate using the persisted profile and return (json_payloads, html).
    Intercepts JSON/XHR responses (hybrid strategy) AND returns rendered HTML.
    headless defaults to False because Trendlyne blocks headless even with a
    valid session."""
```

Design decisions:
- **Persistent context, not credential replay.** `launch_persistent_context(user_data_dir=...)` stores cookies and localStorage on disk under `~/.tracker-browser-profile` (overridable via `TRACKER_BROWSER_PROFILE`). The system never stores or types the user's password itself; the one-time login is fully manual in a visible browser (Requirements 2.1, 2.2).
- **Session reuse.** When a profile exists, runs reuse it rather than prompting for login (Requirement 2.3). `profile_exists()` lets the orchestrator detect the "no valid session" case and report that the one-time login is required (Requirement 2.4).
- **Headed by default.** `fetch_with_persistent_context` and the login/discovery helpers all launch with `headless=False`. The browser uses a realistic viewport and `--disable-blink-features=AutomationControlled` to avoid being flagged.
- **Hybrid extraction.** A `page.on("response", ...)` hook captures JSON payloads whose URL matches data hints (`holding`, `portfolio`, `fund`, `deal`, ...); the rendered HTML is also returned so a DOM extractor can run when no usable JSON is present.

### Discovery (`scraper/discovery.py`)

Auto-discovers the full set of superstar profile URLs so the user does not maintain URLs by hand (Requirement 3).

```python
INDEX_URLS = {
    INDIVIDUAL:    ".../portfolio/superstar-shareholders/index/",
    INSTITUTIONAL: ".../portfolio/superstar-shareholders/index/institutional/",
    FII:           ".../portfolio/superstar-shareholders/index/fii/",
}
DEFAULT_CACHE_PATH = Path.home() / ".tracker-investor-cache.json"

@dataclass
class InvestorProfile: name: str; url: str; category: str

@dataclass
class DiscoveryCache:                  # the Investor_Directory
    individual / institutional / fii: list[InvestorProfile]
    discovered_at: str | None
    def targets_for(self, source: SourceType) -> list[str]: ...
    def save(...); @classmethod load(...) -> DiscoveryCache | None

def discover_all_investors(*, profile_dir=None, categories=None) -> DiscoveryCache: ...
def get_target_provider(cache_path=DEFAULT_CACHE_PATH) -> Callable[[SourceType], list[str]]: ...
```

- Each category index is **client-side paginated**: clicking the "Next" control swaps the table content without changing the URL. Discovery navigates by repeatedly clicking "Next", accumulating investor links from `table tbody tr a[href*="/latest/"]`, and stops when a page yields no new links (or a safety cap of 20 pages) (Requirement 3.1).
- The discovered directory is cached to `~/.tracker-investor-cache.json` keyed by category and reused by subsequent runs via `get_target_provider`, avoiding re-discovery unless the user re-runs `discover` (Requirements 3.3, 3.4).
- Partial-failure tolerance: links discovered from reachable pages are retained even if a later page fails (Requirement 3.5).

### Superstar Extractor (`scraper/superstar.py`)

Turns a navigated profile page into structured, **time-series** holdings. The generic table parser only captures cell text; superstar analysis needs the NSE/BSE **ticker** (embedded in each stock's link) and the full **quarterly holding-% series** (one column per quarter).

```python
def extract_holdings_from_page(page) -> list[HoldingSeries]: ...
```

- A single `page.evaluate(...)` pulls the holdings grid (the table with the most body rows): headers, and per row, each cell's text plus the stock link `href`.
- The **ticker** is parsed from the stock link `/equity/share-holding/{id}/{TICKER}/...` (4th path segment), defaulting the exchange hint to `NS` (Trendlyne uses NSE symbols predominantly) (Requirement 1.4).
- **Quarter columns** are detected by month+year headers (e.g. "Mar 2026 Holding %"), excluding the quarter-over-quarter "Change %" delta column (captured separately as `latest_change_pct`). Each quarter header maps to a `quarter_key` ("2026-03") and a `quarter_end` date used for price lookups (Requirement 1.5).
- Numeric cells tolerate `%`, commas, `₹`, `Cr`, and dash/blank placeholders.

The returned `HoldingSeries` (see Data Models) derives `latest_holding_pct`, `is_active`, and `entry_quarter`, which the pipeline and returns analytics consume (Requirements 1.6, 1.7).

### Parallel Fetcher (`scraper/parallel.py`)

Speeds up multi-target collection by overlapping network waits (Requirement 21).

```python
@dataclass
class PageResult: url: str; json_payloads: list; html: str; error: str | None = None

def fetch_batch(urls: list[str], *, profile_dir=None, concurrency: int = 3,
                nav_timeout_ms: int = 30_000) -> list[PageResult]: ...
```

- Opens **one** persistent context (sharing the auth profile) and processes URLs in **batches of `concurrency`** (default 3) using separate **tabs**, returning results in input order. Each tab installs its own JSON-capture hook.
- Per-target failures are captured in `PageResult.error` so one failed target never aborts the batch (Requirement 21.4).
- **Design consideration / current limitation:** with the synchronous Playwright API, navigations in a batch are kicked off and then awaited in sequence, so tab parallelism overlaps *load/render waits* rather than achieving full concurrency. True parallelism would require separate contexts (or the async API) sharing the storage state; this is noted as a future improvement. Concurrency is deliberately bounded and paced (`wait_for_timeout` between loads) to stay polite (Requirements 21.2, 21.3).

### Scraper (collection facade)

The orchestrator-facing collection surface composes the components above. For each source it reuses the persistent context, extracts structured rows, and yields them into the pipeline. Every extracted row preserves its original source column names for the Schema_Manager.

```python
class Scraper(Protocol):
    def collect_superstar_holdings(self, category: SuperstarCategory,
                                   targets: list[str]) -> Iterator[RawRecord]: ...
    def collect_bulk_block_deals(self) -> Iterator[RawRecord]: ...
    def collect_mutual_fund_holdings(self, targets: list[str]) -> Iterator[RawRecord]: ...
```

Per-target failures are isolated: if a target exhausts the Retry_Policy, the scraper records a collection error for that target and continues with the remaining targets (Requirements 1.9, 21.4). The orchestrator never aborts a run because one target failed.

**Mutual fund source (stock-centric monthly view).** Mutual fund holdings are collected from the **stock-centric monthly** view at `/equity/monthly-mutual-fund-share-holding/{id}/{TICKER}/latest/{slug}/`, which renders a clean table — `MF | <month> | AUM (Cr) | AUM % | Shares Held | Month Change | Month Change %` — at a monthly cadence (Requirements 5.2, 5.3). This is the **preferred** MF source: the fund-centric NAV page renders holdings as charts that are hard to scrape (Requirement 5.4). The natural grain of this view is **(stock, fund, month)**.

### Schema_Manager

Maps `RawRecord.columns` into the Data_Store while tolerating unknown and missing columns (Requirement 9). It uses a **hybrid normalized + flexible model**:

- A small set of **core normalized fields** that the analytics depend on (source, entity, stock identifier, reporting period, and for deals: deal type/qty/price/date). These are extracted from raw columns via a per-source, ordered list of candidate column-name aliases.
- A **flexible column map** (`extra_columns`) storing every source column name and its raw value as JSON, so new columns are never discarded (Requirement 9.1) and original names are preserved (Requirement 9.3).
- A registry of **seen columns per source**. When a previously seen column is missing from a new record, the record is persisted with an explicit `null` missing-value marker for that column (Requirement 9.2).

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
- Persist Holding/BulkDeal/MutualFund records locally (Requirement 8.1).
- Deduplicate via upsert on the natural key (Requirement 8.2).
- Retain records across runs (Requirement 8.3).
- Record per-source completion timestamps (Requirement 6.4).
- On retention/IO failure, surface a structured error to the caller but allow operations to continue where possible (Requirement 8.4).

```python
class DataStore:
    def upsert_record(self, rec: NormalizedRecord) -> UpsertOutcome: ...   # inserted|updated
    def record_completion(self, source: SourceType, period_key: str, ts: datetime) -> None: ...
    def last_completion(self, source: SourceType) -> datetime | None: ...
    def query_holdings(self, filters: HoldingFilters) -> list[HoldingRecord]: ...
    def attach_enrichment(self, stock_id: str, data: EnrichmentData) -> None: ...
```

**Natural key for deduplication:** `(source, entity, stock_id, reporting_period)` for holdings and mutual funds; `(source, entity, stock_id, deal_date, deal_type, quantity, price)` for bulk/block deals (deals are point-in-time events, so quantity/price/date are part of identity).

### Staged Pipeline (`tracker/pipeline/stages.py`)

The collected `HoldingSeries` flow through five explicit, separately-testable stages (Requirement 10). Each stage is a pure function with its own input/output dataclass, and `run_pipeline` emits a one-line `stage_log` entry per stage so each transformation is observable.

```python
# 1. FILTER — drop non-data rows
@dataclass
class FilterStats:
    input_count: int; kept_count: int; dropped_count: int
    drop_reasons: dict[str, int]              # e.g. {"blank_name":1,"junk_row":2,"no_series":1}

def filter_holdings(holdings: list[HoldingSeries]) -> tuple[list[HoldingSeries], FilterStats]:
    """Drop rows with blank stock_name ("blank_name"), header/total rows such as
    "Total"/"Grand Total" ("junk_row"), and rows with no quarter series ("no_series")."""

# 2. REDUCE — keep only useful fields, compute yahoo_symbol
@dataclass
class CleanHolding:
    stock_name; ticker; yahoo_symbol; holding_value_cr; qty_held; latest_change_pct
    latest_holding_pct; is_active; entry_quarter_key
    series: list[tuple[str, float | None]]    # (quarter_key, holding_pct)

def reduce_fields(holding: HoldingSeries) -> CleanHolding:
    """Project onto a curated set of fields, dropping the UI-only "Expand"/"History"
    noise columns (already excluded by the structured extractor) and computing
    yahoo_symbol = "{ticker}.{exchange_hint or 'NS'}"."""

# 3. TRANSFORM — wide quarters -> LONG rows
@dataclass
class TimeseriesRow:
    investor; category; stock_name; ticker; quarter_key
    holding_pct: float; qty: float | None; value_cr: float | None

def to_timeseries_rows(investor, category, clean: CleanHolding) -> list[TimeseriesRow]:
    """One row per quarter with a non-None holding %; qty/value reflect the latest
    snapshot (the grid reports a single qty/value per stock, not per quarter)."""

# 4. ENRICH — attach returns + conviction; keep unpriced positions
@dataclass
class EnrichedPosition:
    investor; category; stock_name; ticker; yahoo_symbol; status; entry_quarter_key
    entry_price; exit_price; total_return_pct; cagr_pct; holding_days
    latest_holding_pct; holding_value_cr; conviction_count: int; evaluable: bool

def enrich_positions(investor, category, holdings: list[HoldingSeries],
                     price_provider: PriceProvider,
                     conviction_counts: dict[str, int] | None = None) -> list[EnrichedPosition]:
    """Compute each position's return via compute_position_return. Positions that
    cannot be priced are STILL emitted with evaluable=False and None price/return
    fields (never dropped). conviction_count = how many investors hold the stock."""

# 5. NORMALIZE helper for cross-investor joins / dedup
def canonical_stock_key(stock_name: str) -> str:
    """Lowercase, strip, collapse internal whitespace, so cosmetically different
    spellings join cleanly."""

@dataclass
class PipelineResult:
    filter_stats: FilterStats
    timeseries_rows: list[TimeseriesRow]
    positions: list[EnrichedPosition]
    stage_log: list[str]

def run_pipeline(investor, category, holdings, price_provider,
                 conviction_counts=None) -> PipelineResult: ...
```

Design notes:
- **Nothing is silently dropped.** FILTER records *why* each row fell out (`drop_reasons`); ENRICH keeps unpriced positions flagged `evaluable=False` (Requirements 10.7, 12.5).
- **Signature choice in ENRICH.** `enrich_positions` operates on the original `HoldingSeries` (not `CleanHolding`) because `compute_position_return` needs each quarter's `quarter_end` date (for the +45-day investable-lag lookups) and the `exchange_hint`, which REDUCE intentionally drops. `yahoo_symbol` is recomputed with the same rule REDUCE uses, keeping the two consistent.
- **Load stage (to be added).** A `Load_Stage` will persist `EnrichedPosition` and `TimeseriesRow` into the normalized `positions` and `holdings_timeseries` tables (see Data Models), deduplicating by natural key (Requirement 10.6). The pure transform/enrich stages above are complete; load is the remaining wiring into the Data_Store.

### Returns Analytics (`tracker/analysis/returns.py`)

Turns a `HoldingSeries` into a realized/unrealized **investable return** and aggregates per-position returns into an `InvestorScorecard` (Requirements 12, 14.3, 14.4).

```python
INVESTABLE_LAG_DAYS = 45                     # disclosure lag (see methodology)
DEFAULT_CACHE_PATH = Path.home() / ".tracker-price-cache.json"

class PriceProvider(Protocol):
    def get_price_on_or_after(self, ticker_ns: str, target: date) -> float | None: ...
    def get_current_price(self, ticker_ns: str) -> float | None: ...

class PriceCache:                            # yfinance-backed, on-disk JSON cache
    """Historical (ticker, date) closes cached FOREVER (a past close is immutable);
    current price cached per calendar day (short TTL). yfinance errors -> None and
    are NOT cached (record-and-continue, degrades gracefully offline). Yahoo symbol
    is "{TICKER}.NS" (NSE) / ".BO" (BSE)."""

@dataclass
class PositionReturn:
    stock_name; ticker; status; entry_quarter_key; entry_date
    entry_price; exit_price; total_return_pct; cagr_pct; holding_days; latest_holding_pct

@dataclass
class InvestorScorecard:
    investor; category; total_positions; evaluable_positions; excluded_positions
    win_count; win_rate_pct; avg_return_pct; median_return_pct; avg_cagr_pct
    best_position; worst_position

def compute_position_return(holding, price_provider) -> PositionReturn | None: ...
def score_investor(investor, category, holdings, price_provider) -> InvestorScorecard: ...
```

**Returns methodology (the core of Requirement 12).** Two return concepts exist; the system makes the *investable* one primary:

- *Theoretical (quarter-end) return* would anchor entry at the quarter-end date. This is **look-ahead biased**: the public could not have acted at quarter-end because the holding was not disclosed yet.
- *Investable return* (primary) anchors entry at `entry_quarter.quarter_end + INVESTABLE_LAG_DAYS (45 days)` — the earliest date the public could realistically act, since superstar holdings are disclosed roughly 45 days after quarter-end. This avoids look-ahead bias and is the only return the system reports.

Concretely:
- `P_entry` = first available close on/after `entry_quarter_end + 45d` (Requirement 12.1).
- For **ACTIVE** positions, `P_exit` = current price (Requirement 12.2).
- For **EXITED** positions, `P_exit` = first close on/after `exit_quarter_end + 45d`, falling back to the current price when the exit quarter or its price cannot be determined (Requirement 12.3).
- `total_return_pct = (P_exit - P_entry) / P_entry * 100`; `cagr_pct` is annualized (`(P_exit/P_entry)^(365.25/holding_days) - 1`) only when `holding_days >= 30`, otherwise the raw return is reported (Requirement 12.4).
- A position is **evaluable** only when both prices exist and `P_entry != 0`; otherwise it returns `None` and is **excluded / counted as unpriced** (Requirement 12.5).

**Scorecard (Requirement 14.3, 14.4).** `score_investor` computes `win_rate_pct`, `avg_return_pct`, **`median_return_pct`**, `avg_cagr_pct`, and best/worst positions over the evaluable set. The median is reported alongside the average **specifically to reveal the power-law skew** of stock returns — a handful of large winners pull the mean far above the median, and showing both lets the non-expert user see that skew (Requirement 14.4).

### Enrichment_Service

Retrieves supplementary stock data and price history from Yahoo Finance via the `PriceProvider` protocol; the default implementation is the on-disk `PriceCache` above. Uses the Retry_Handler for any non-cached fetch.

```python
class PriceProvider(Protocol):
    def get_price_on_or_after(self, ticker_ns: str, target: date) -> float | None: ...
    def get_current_price(self, ticker_ns: str) -> float | None: ...

class EnrichmentService:
    def enrich(self, stock_ids: list[str]) -> EnrichmentSummary: ...
```

- **Symbol mapping.** Trendlyne tickers map to Yahoo symbols with a `.NS` suffix (NSE, the default) or `.BO` (BSE) (Requirement 11.1).
- **Caching.** Price history is cached on disk in `~/.tracker-price-cache.json`; cached ranges are reused rather than re-requested (Requirement 11.3). Past `(ticker, date)` closes are cached forever; the current price is cached per calendar day.
- **Error handling.** On per-stock failure after retries: record an enrichment error and continue (Requirement 11.4). On "no data" for a symbol: mark the stock "no enrichment data available", treat enrichment as completed (not failed), and continue (Requirement 11.5). Inside `PriceCache`, any yfinance exception is swallowed to `None` and *not* cached, so a transient/offline error does not poison the cache.

### Analysis_Engine

Pure functions over stored records and time series. All formulas are defined explicitly (see Data Models -> Analytical Definitions). The engine accepts a SQLAlchemy `Engine` or open `Session` and is read-only.

```python
class AnalysisEngine:
    # implemented
    def industry_focus(self, period: ReportingPeriod | None) -> IndustryFocusResult: ...
    def investor_success_rate(self, superstar: str,
                              cfg: AnalysisConfig) -> SuccessRateResult: ...
    def combination_success_rate(self, superstars: list[str], cfg: AnalysisConfig,
                                 min_common_picks: int | None) -> CombinationResult: ...

    # additional analytics (Requirements 14-16)
    def investor_scorecard(self, superstar: str) -> InvestorScorecard: ...       # via score_investor
    def consensus_picks(self) -> list[ConsensusPick]: ...                        # conviction_count per stock
    def portfolio_overlap(self, a: str, b: str) -> OverlapResult: ...            # intersection + Jaccard
    def consensus_backtest(self, cfg: AnalysisConfig) -> ConsensusBacktestResult:...# multi vs single
    def quarterly_changes(self, superstar: str) -> list[PositionChange]: ...     # NEW/ADD/TRIM/EXIT
```

New analytics and how they are computed:
- **Cross-investor consensus (Requirement 15.4).** For each stock, count how many superstars hold it across the Individual, Institutional, FII, and Mutual Fund categories — the `conviction_count` already attached per position by the ENRICH stage. Reported as the `Consensus_Picks` measure.
- **Portfolio overlap / combination (Requirements 15.1-15.3, 15.5).** Combinations use the **set intersection** of members' held `stock_id` sets, ranked by success rate descending and filtered by `min_common_picks`. Pairwise overlap additionally reports **Jaccard similarity** `|A∩B| / |A∪B|`.
- **Consensus backtest (Requirement 15.6).** Compares the mean `Investable_Return` of multi-investor consensus picks (`conviction_count >= 2`) against single-investor picks and reports whether consensus outperformed.
- **Quarterly change tracking (Requirement 16).** Classifies each position across consecutive quarters as `NEW` (absent/zero → positive), `ADD` (holding % increased), `TRIM` (decreased but still positive), or `EXIT` (positive → zero), using the quarterly series.
- **Survivorship-bias caveat (Requirement 14.7).** Any result derived from the set of currently-listed superstars is returned alongside an explicit survivorship-bias caveat (see Caveats section).

Success-rate / combination start-date convention: `P_start` is the earliest available close on/after `period_end + PUBLICATION_LAG_DAYS` (11 days, mirroring the Collection_Scheduler default), `P_end` the earliest close on/after `P_start_date + holding_window_days`; picks lacking either price are excluded and counted (Requirement 14.5). Note this 11-day publication lag for success-rate windows is distinct from the 45-day **investable** lag used by `returns.py` for entry/exit pricing.

### AI_Adapter

```python
class AIAdapter(Protocol):
    def analyze(self, payload: AIAnalysisRequest) -> AIAnalysisResult: ...

class NullAIAdapter:        # used when no provider configured
    """Reports 'AI not configured'; never raises into core flows."""
```

The API constructs a concrete adapter only when `AIConfig.provider` is set. All AI calls go through the Retry_Handler; a terminal AI failure is reported to the user and leaves stored data unchanged (Requirement 17.5). Non-AI endpoints never depend on the adapter (Requirements 17.2, 17.3).

### API_Server (selected endpoints)

| Method | Path | Purpose | Requirements |
|---|---|---|---|
| POST | `/api/collect` | Start a Collection_Run (`source`, `validation`, `force`) | 1,4,5,6,18.1,19.2 |
| POST | `/api/login` (or CLI `tracker login`) | One-time headed login persisting the Auth_Session | 2.2, 18.2 |
| POST | `/api/discover` | Auto-discover the Investor_Directory | 3 |
| GET | `/api/runs/{run_id}` | Actual run status | 18.5 |
| GET | `/api/holdings`, `/api/deals`, `/api/funds` | List stored records | 18.3, 19.3 |
| POST | `/api/enrich` | Enrich stocks (prices) | 11 |
| GET | `/api/analysis/industry-focus` | Industry focus | 13, 18.4 |
| GET | `/api/analysis/success-rate`, `/api/analysis/scorecard` | Investor success rate + scorecard | 14, 18.4 |
| GET | `/api/analysis/consensus`, `/api/analysis/overlap`, `/api/analysis/combinations` | Consensus, overlap, combination analysis | 15, 18.4 |
| GET | `/api/analysis/quarterly-changes` | NEW/ADD/TRIM/EXIT per quarter | 16, 18.4 |
| POST | `/api/ai/analyze` | AI analysis (if configured) | 17 |
| GET | `/api/config`, `PUT /api/config` | Read/update config incl. validation subset & retry policy | 7.4, 19.1 |
| GET | `/api/health` | Reports missing local tooling | 20.3 |

### Web_UI

React SPA with views: Collection (trigger runs per source, validation toggle, force toggle, live status), Data (tables for holdings/deals/funds), Analysis (industry focus, success rate, scorecard, consensus, quarterly changes, and combinations — each showing the formula and parameters used, plus the survivorship-bias caveat), and Settings (retry policy, validation subset, analysis parameters, AI provider). It communicates only with the local API server (Requirement 18).

### CLI (`python -m tracker`)

The terminal entry point exposes the operations that must run outside the browser UI (login and discovery need a visible browser window):

| Command | Purpose | Requirements |
|---|---|---|
| `python -m tracker login` | Open a **headed** browser for the one-time Trendlyne login; persist the session to the profile dir. | 2.2, 18.2 |
| `python -m tracker discover` | Open a headed browser, paginate the category indexes, and write the Investor_Directory cache. | 3.1-3.3 |
| `python -m tracker serve` | Start the local FastAPI server + static UI bound to `127.0.0.1`. | 18 |

`serve` is also the default when no subcommand is given (legacy compatibility). Missing local tooling (Playwright/Chromium, uvicorn) is reported with the corresponding install instruction (Requirement 20.3).

## Data Models

### Scraped Time-Series Model (`scraper/superstar.py`)

The scraper's structured output is a time series, not a flat row. This is the source object every downstream stage consumes.

```python
@dataclass
class QuarterHolding:
    quarter_key: str        # canonical "2026-03"
    quarter_end: date       # 2026-03-31 (used for +45d investable price lookups)
    holding_pct: float | None   # None when the cell was blank/dash

@dataclass
class HoldingSeries:
    stock_name: str
    ticker: str | None          # NSE/BSE symbol parsed from the stock link
    exchange_hint: str | None   # "NS" (default) or "BO"
    holding_value_cr: float | None
    qty_held: float | None
    latest_change_pct: float | None
    series: list[QuarterHolding]   # ordered NEWEST-first

    # derived properties
    latest_holding_pct -> float | None   # most recent non-None holding %
    is_active          -> bool           # latest quarter holding > 0  => ACTIVE else EXITED
    entry_quarter      -> QuarterHolding | None  # earliest quarter the holding first went positive
```

`Position_Status` is `ACTIVE` when `is_active` else `EXITED`; `Entry_Quarter` is `entry_quarter.quarter_key` (Requirements 1.6, 1.7).

### Pipeline Dataclasses (`pipeline/stages.py`)

`FilterStats`, `CleanHolding`, `TimeseriesRow`, `EnrichedPosition`, and `PipelineResult` are defined in Components above. `TimeseriesRow` is the LONG-format observation (one row per investor/stock/quarter); `EnrichedPosition` is the per-position record carrying returns, `conviction_count`, and the `evaluable` flag.

### Returns Dataclasses (`analysis/returns.py`)

`PositionReturn` (per-position investable return) and `InvestorScorecard` (win rate, avg/median return, avg CAGR, best/worst) are defined in Components above.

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

### Normalized Analytical Tables (target schema)

Alongside the schema-flexible `HOLDINGS` table (which preserves raw scraped columns), the system targets a set of **normalized analytical tables** that the Load_Stage writes and the analytics read. These hold the cleaned, derived data in shapes optimized for cross-investor joins and return computation.

- **`stocks`** — one row per stock: `stock_id, ticker, yahoo_symbol, industry, current_price, ...` (the existing `STOCKS` table, extended with `ticker` and `current_price`).
- **`holdings_timeseries`** — **LONG** format, one row per observation: `investor, category, stock_id, ticker, quarter, holding_pct, qty, value_cr`. Natural key `(investor, category, stock_id, quarter)`. This is the persisted form of `TimeseriesRow`.
- **`positions`** — one row per investor-stock position: `investor, category, stock_id, ticker, status, entry_quarter, entry_price, exit_price, total_return_pct, cagr_pct, conviction_count, evaluable`. Natural key `(investor, category, stock_id)`. This is the persisted form of `EnrichedPosition`; `evaluable=False` rows are unpriced positions that are kept and flagged, never dropped.
- **`mutual_fund_monthly`** — the stock-centric monthly MF view at grain **(stock, fund, month)**: `stock_id, ticker, fund_name, month, aum_cr, aum_pct, shares_held, month_change, month_change_pct`.

The Load_Stage deduplicates by the natural keys above (Requirements 8.2, 10.6).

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
    MUTUAL_FUND_MONTHLY {
        int id PK
        string fund_name
        string stock_id
        string ticker
        string month
        float aum_cr
        float aum_pct
        float shares_held
        float month_change_pct
    }
    HOLDINGS_TIMESERIES {
        string investor
        string category
        string stock_id
        string ticker
        string quarter
        float holding_pct
        float qty
        float value_cr
    }
    POSITIONS {
        string investor
        string category
        string stock_id
        string ticker
        string status
        string entry_quarter
        float entry_price
        float exit_price
        float total_return_pct
        float cagr_pct
        int conviction_count
        bool evaluable
    }
    STOCKS {
        string stock_id PK
        string ticker
        string yahoo_symbol
        string industry
        float current_price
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
    MUTUAL_FUND_MONTHLY ||--o| STOCKS : references
    BULK_DEALS ||--o| STOCKS : references
    HOLDINGS_TIMESERIES ||--o| STOCKS : references
    POSITIONS ||--o| STOCKS : references
    STOCKS ||--o{ PRICE_HISTORY : has
```

Unique constraints implement deduplication:
- `HOLDINGS`: unique `(source, entity, stock_id, reporting_period)`.
- `HOLDINGS_TIMESERIES`: unique `(investor, category, stock_id, quarter)`.
- `POSITIONS`: unique `(investor, category, stock_id)`.
- `MUTUAL_FUND_MONTHLY`: unique `(fund_name, stock_id, month)` (the (stock, fund, month) grain).
- `BULK_DEALS`: unique `(source, entity, stock_id, deal_date, deal_type, quantity, price)`.

> Implementation status: `HOLDINGS`, `BULK_DEALS`, `STOCKS`, `PRICE_HISTORY`, `SOURCE_COLUMNS`, `COLLECTION_STATE`, and `COLLECTION_ERRORS` exist today (see `store/tables.py`). The normalized analytical tables `HOLDINGS_TIMESERIES`, `POSITIONS`, and the stock-centric `MUTUAL_FUND_MONTHLY` are the target schema the Load_Stage will populate from `TimeseriesRow` / `EnrichedPosition` and the monthly MF view; the legacy `MUTUAL_FUND_HOLDINGS` table is superseded by `MUTUAL_FUND_MONTHLY`.

### Analytical Definitions (explicit math for the non-expert user)

These definitions are the single source of truth for the analytics and are displayed in the UI alongside results.

**1. Industry Focus (Requirement 13).** Given a set of Holding_Records H (optionally filtered to a reporting period), for each industry i, the focus count is:

```
focus(i) = | { h in H : industry(stock(h)) == i } |
```

The result is the list of `(industry, count)` pairs. Stocks with unknown industry are grouped under `"Unknown"`. If `H` is empty after filtering, the result is empty with an explanatory message (Requirement 13.3).

**2. Pick Return (success-rate window).** For a Holding_Record with reporting period start price `P_start` (the close price on/after the period's publication date, derived as `period_end + 11 days`) and a price `P_end` at `P_start_date + holding_window_days`:

```
return(pick) = (P_end - P_start) / P_start
```

A pick is a **success** when `return(pick) >= positive_return_threshold` (both `holding_window_days` and `positive_return_threshold` come from `AnalysisConfig`). Note: this 11-day publication lag anchors the *success-rate* window in `engine.py`; the *investable return* in `returns.py` uses the stricter 45-day disclosure lag for entry/exit pricing.

**3. Investor Success Rate (Requirement 14).** For a Superstar s, let `Picks(s)` be the s holdings for which both `P_start` and `P_end` are available (evaluable picks). Picks missing required price data are **excluded** and counted separately (Requirement 14.5):

```
evaluable(s)  = { p in Picks(s) : price data available for p }
successes(s)  = { p in evaluable(s) : return(p) >= positive_return_threshold }
success_rate(s) = 100 * |successes(s)| / |evaluable(s)|      if |evaluable(s)| > 0
                = undefined (reported as "no evaluable picks") otherwise
```

The result always reports `success_rate`, `evaluable_count`, `excluded_count`, and the `positive_return_threshold` and `holding_window_days` used (Requirement 14.6).

**4. Combination Success Rate (Requirement 15).** For a combination C of Superstars (size >= 2), the **common picks** are stocks held by *every* member of C:

```
common(C) = intersection over s in C of { stock_id : s holds stock_id }
```

The combination's success rate treats each common pick once and applies the same success criterion using the earliest available `P_start` among members:

```
evaluable_common(C) = { stock in common(C) : price data available }
combo_success_rate(C) = 100 * |{ stock in evaluable_common(C) : return(stock) >= threshold }|
                              / |evaluable_common(C)|        if |evaluable_common(C)| > 0
```

Combinations with `|common(C)| < min_common_picks` are excluded when the user specifies a minimum (Requirement 15.3). Results are ranked by `combo_success_rate` descending (Requirement 15.2).

**5. Investable Return (Requirement 12).** For a position with entry quarter end `Q_entry` and (for EXITED positions) exit quarter end `Q_exit`, using disclosure lag `L = 45` days:

```
entry_date    = Q_entry + L
P_entry       = first close on/after entry_date
P_exit        = current price                       (ACTIVE)
              = first close on/after (Q_exit + L)    (EXITED; fallback to current price)
total_return  = (P_exit - P_entry) / P_entry * 100
holding_days  = exit_date - entry_date
CAGR          = ((P_exit / P_entry) ^ (365.25 / holding_days) - 1) * 100   if holding_days >= 30
              = total_return                                                otherwise
```

A position is **evaluable** only if `P_entry` and `P_exit` exist and `P_entry != 0`; otherwise it is **unpriced** and excluded from statistics (Requirement 12.5). The 45-day investable lag is what distinguishes the reported return from a look-ahead-biased quarter-end return.

**6. Investor Scorecard (Requirement 14.3, 14.4).** Over a superstar's evaluable positions `E`:

```
win_rate   = 100 * |{ p in E : total_return(p) > 0 }| / |E|
avg_return = mean(total_return(p) for p in E)
median_return = median(total_return(p) for p in E)
avg_cagr   = mean(CAGR(p) for p in E)
best / worst = argmax / argmin total_return over E
```

The **median is reported next to the mean to expose return skew**: stock returns follow a power law where a few outsized winners inflate the mean, so `median << mean` signals that the average is driven by a handful of picks (Requirement 14.4).

**7. Consensus / Conviction (Requirement 15.4).** For each stock, `conviction_count` = the number of distinct superstars holding it across Individual/Institutional/FII/MF. Consensus picks are those with `conviction_count >= 2`.

**8. Portfolio Overlap and Jaccard (Requirement 15.5).** For superstars `A` and `B` with held-stock sets `S_A`, `S_B`:

```
intersection = S_A ∩ S_B
jaccard      = |S_A ∩ S_B| / |S_A ∪ S_B|     (0 when both portfolios are empty)
```

**9. Consensus Backtest (Requirement 15.6).** Compare `mean(investable_return)` of consensus picks (`conviction_count >= 2`) against single-investor picks; report whether consensus outperformed.

**10. Quarterly Position Change (Requirement 16).** For consecutive quarters `(q_prev, q_curr)` with holdings `h_prev`, `h_curr`:

```
NEW   if (h_prev is None or h_prev == 0) and h_curr > 0
ADD   if h_curr > h_prev > 0  (or h_curr > h_prev with both positive)
TRIM  if 0 < h_curr < h_prev
EXIT  if h_prev > 0 and h_curr == 0
```

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

The properties below cover the deterministic, input-sensitive logic of the system: the Collection_Scheduler, Schema_Manager, Data_Store deduplication, Retry_Handler, the staged Pipeline, the investable-returns analytics, and the Analysis_Engine. Scraping (headed Playwright/persistent context), Yahoo Finance I/O, AI provider calls, and UI rendering are validated with example/integration tests instead (see Testing Strategy), because their behavior depends on external services rather than on input variation.

### Property 1: Normalization preserves required core fields

*For any* raw record of a given source type whose source columns include the fields required for that type, the normalized record preserves those core fields: holdings carry entity, stock_id, ticker, and reporting_period; bulk/block deals carry stock_id, entity, deal_type, quantity, price, and deal_date; mutual fund records carry fund name, stock_id, the monthly AUM/holding value, shares held, month-change %, and reporting month.

**Validates: Requirements 1.4, 4.2, 5.3**

### Property 2: Flexible column storage preserves every source column and its name

*For any* raw record with an arbitrary set of source columns, the stored record's flexible column map contains an entry for every source column, keyed by the original source column name, with no column discarded.

**Validates: Requirements 9.1, 9.3**

### Property 3: Absent previously-seen columns get a missing-value marker

*For any* set of previously-seen columns for a source and *any* subsequently extracted record, every previously-seen column is present in the stored record, with an explicit missing-value marker for each column absent from the new record, regardless of which column is absent.

**Validates: Requirements 9.2**

### Property 4: Collection respects the validation subset

*For any* configured validation subset and *any* universe of candidate targets, a validation-mode Collection_Run collects data only for targets contained in the configured subset (the set of collected targets is a subset of the configured subset).

**Validates: Requirements 1.8, 5.5, 19.2**

### Property 5: Failures are isolated and every target is processed

*For any* sequence of per-target outcomes (success, terminal failure after retry exhaustion, or no-data), every target is processed, each failure is recorded as an error, and no failure prevents processing of subsequent targets; the number of recorded errors equals the number of terminal failures.

**Validates: Requirements 1.9, 11.4, 11.5, 21.4**

### Property 6: Cadence decision is correct for all currentness/force combinations

*For any* last-completion timestamp, current time, cadence configuration, and force flag, the scheduler decides SKIP-up-to-date when the stored data is current relative to the source's Publication_Cadence (including when a forced refresh is requested), and decides COLLECT when the stored data is not current.

**Validates: Requirements 6.1, 6.2, 6.3**

### Property 7: Completion timestamp round-trips

*For any* source and completion timestamp, recording the completion and then reading the most recent completion for that source returns the recorded timestamp.

**Validates: Requirements 6.4**

### Property 8: Retry honors the configured policy

*For any* retry policy and *any* operation that fails a chosen number of times before succeeding or always fails, the Retry_Handler attempts the operation at most `max_attempts` times, waits the configured interval before each re-attempt (number of waits equals attempts minus one), returns success on the first successful attempt, and reports a terminal failure if and only if all `max_attempts` attempts fail.

**Validates: Requirements 7.1, 7.2, 7.3, 7.4**

### Property 9: Persistence deduplicates by natural key and retains data

*For any* sequence of records persisted across one or more runs, the Data_Store contains exactly one row per distinct natural key, a re-persisted key updates the existing row to the latest values rather than creating a duplicate, every persisted key remains queryable afterward, and querying a persisted record returns the stored values.

**Validates: Requirements 8.1, 8.2, 8.3**

### Property 10: Industry-focus aggregation conserves counts and respects the period filter

*For any* set of Holding_Records and *any* optional reporting-period filter, the industry-focus result reports, per industry, exactly the number of (filtered) holdings in that industry; the sum of all per-industry counts equals the number of holdings passing the filter; every counted holding belongs to the filtered period; and when no holdings pass the filter the result is empty with an explanatory message.

**Validates: Requirements 13.1, 13.2, 13.3**

### Property 11: Success-rate computation matches its definition

*For any* set of a Superstar's picks with synthetic price data, the success rate equals 100 times the count of evaluable picks whose return meets the positive-return threshold divided by the count of evaluable picks; picks lacking required price data are excluded and reported in the excluded count; the rate lies in the range [0, 100] whenever there is at least one evaluable pick; and the result reports the threshold and holding window used.

**Validates: Requirements 14.1, 14.2, 14.5, 14.6**

### Property 12: Combination analysis uses set intersection, filters by minimum, and ranks descending

*For any* set of Superstar portfolios and *any* minimum-common-picks value, the common picks of each evaluated combination equal the set intersection of its members' held stocks, every returned combination has a common-pick count at least the configured minimum, and the returned combinations are ordered by success rate in non-increasing order.

**Validates: Requirements 15.1, 15.2, 15.3**

### Property 13: Filter stage keeps only real holdings and reconciles its counts

*For any* list of scraped `HoldingSeries`, the Filter_Stage keeps exactly the rows that have a non-blank stock name, are not header/total rows ("Total"/"Grand Total", case-insensitive), and have a non-empty quarter series; every other row is dropped under a recorded reason; and `kept_count + dropped_count` equals the input count while `dropped_count` equals the sum of the per-reason drop counts.

**Validates: Requirements 10.2**

### Property 14: Reduce stage projects useful fields and derives the Yahoo symbol

*For any* scraped `HoldingSeries`, the Reduce_Stage produces a `CleanHolding` whose `yahoo_symbol` is `"{ticker}.{exchange_hint or 'NS'}"` when a ticker is present and `None` otherwise, preserves the curated fields unchanged, and reduces the series to `(quarter_key, holding_pct)` pairs of the same length and order as the source series.

**Validates: Requirements 10.3**

### Property 15: Transform stage reshapes wide quarters into long rows

*For any* `CleanHolding`, the Transform_Stage emits exactly one `TimeseriesRow` per quarter whose holding percentage is non-null, skips quarters with a null holding, and tags every emitted row with the given investor and category and the source quarter's key and holding percentage.

**Validates: Requirements 10.4**

### Property 16: Enrich stage retains every position and flags unpriced ones

*For any* list of kept `HoldingSeries` and *any* price provider (including one that returns no prices), the Enrich_Stage emits exactly one `EnrichedPosition` per input holding; a position whose return cannot be computed is still emitted with `evaluable = False` and null price/return fields rather than being dropped; and the count of evaluable plus unpriced positions equals the input count.

**Validates: Requirements 10.7, 12.5**

### Property 17: Canonical stock key is idempotent and normalizes cosmetically

*For any* stock name, applying `canonical_stock_key` is idempotent (`key(key(x)) == key(x)`), and any two names that differ only by letter case and surrounding/internal whitespace map to the same canonical key.

**Validates: Requirements 10.4**

### Property 18: Investable return uses the 45-day disclosure lag and the defined formula

*For any* position with a deterministic synthetic price provider, the entry price is taken at the first available close on or after `entry_quarter_end + 45 days`; the exit price is the current price for ACTIVE positions and the close on or after `exit_quarter_end + 45 days` for EXITED positions (falling back to the current price); `total_return_pct` equals `(P_exit - P_entry) / P_entry * 100`; and the CAGR is annualized exactly when the holding period is at least 30 days and equals the total return otherwise.

**Validates: Requirements 12.1, 12.2, 12.3, 12.4**

### Property 19: Investor scorecard matches its aggregate definitions over evaluable positions

*For any* set of a Superstar's positions with synthetic prices, the scorecard partitions positions into evaluable and excluded (unpriced) sets whose sizes sum to the total; and over the evaluable set the win rate equals 100 times the share of positive returns, the average and median returns equal the mean and statistical median of the position returns, the average CAGR equals the mean of the position CAGRs, and the best and worst positions are those with the maximum and minimum total return.

**Validates: Requirements 12.5, 14.3, 14.4**

### Property 20: Consensus conviction count equals the number of holders

*For any* set of Superstar portfolios across categories, the consensus conviction count for a stock equals the number of distinct Superstars whose portfolio contains that stock.

**Validates: Requirements 15.4**

### Property 21: Portfolio overlap is set intersection and Jaccard similarity

*For any* two Superstar portfolios, the reported overlap equals the set intersection of their held stocks and the reported similarity equals the Jaccard similarity `|A ∩ B| / |A ∪ B|`, which lies in the range [0, 1] (defined as 0 when both portfolios are empty).

**Validates: Requirements 15.5**

### Property 22: Quarterly change classification follows the NEW/ADD/TRIM/EXIT rules

*For any* pair of consecutive-quarter holdings, the position change is classified as exactly one of NEW (was absent or zero, now positive), ADD (still positive and increased), TRIM (still positive and decreased), or EXIT (was positive, now zero), matching the defined rule for every combination of prior and current holding values.

**Validates: Requirements 16.1, 16.2, 16.3, 16.4, 16.5**

## Error Handling

The system favors **record-and-continue** over **abort** for any failure that affects a single target, and surfaces structured errors to the user without crashing the run.

| Failure | Detection | Handling | Requirement |
|---|---|---|---|
| No valid Auth_Session at run start | `profile_exists()` is false / profile empty | Report that authentication is required; reference `python -m tracker login` | 2.4 |
| Access-denied (403/WAF) during a run | Response status / blocked navigation | Report the session is invalid or expired; reference the one-time login | 2.5 |
| Superstar/fund profile unreachable | Retry_Handler returns terminal failure | Record a `COLLECTION_ERRORS` row for that target; continue with remaining targets | 1.9 |
| Discovery index page unreachable | Retry_Handler terminal failure | Record a discovery error; retain profiles found on reachable pages | 3.5 |
| One concurrent (tabbed) target fails | `PageResult.error` set | Record a collection error for that target; continue the rest of the batch | 21.4 |
| Network/scrape transient error | Operation raises | Retry up to `max_attempts` with configured wait before reporting terminal failure | 7.1-7.3 |
| Yahoo price fetch fails (yfinance error) | `PriceCache` catches the exception | Return `None` (do NOT cache); record-and-continue, analytics degrade gracefully | 11.4 |
| Yahoo enrichment fails after retries | Provider raises terminally | Record enrichment error for that stock; continue with remaining stocks | 11.4 |
| Yahoo returns no data | Provider returns `None` (cached as definitive null) | Mark stock `enrichment_status = "no_data"`; treat as completed; continue | 11.5 |
| Position lacks price data | `compute_position_return` returns `None` | Keep the position, flag `evaluable = False` (unpriced); exclude from stats and count it | 10.7, 12.5 |
| Data retention/IO failure | DB write/read raises | Surface a structured retention-failure report; allow collection/analysis to continue where possible | 8.4 |
| Analysis filters match nothing | Empty result set | Return empty result with explanatory message | 13.3 |
| Results from currently-listed superstars | Always (analytics over the live set) | Attach the survivorship-bias caveat to the result | 14.7 |
| AI provider not configured | `AIConfig.provider is None` | Use `NullAIAdapter`; all non-AI features unaffected | 17.2 |
| AI provider failing | Adapter call fails / times out | Non-AI features remain available; AI call retried then reported | 17.3, 17.5 |
| AI failure after retries | Retry_Handler terminal failure | Report failure; leave stored data unchanged (no mutation) | 17.5 |
| Validation results can't be displayed | UI/serialization error | Run still completes; report display failure to user | 19.4 |
| Required local tool missing | Health check probes for Playwright + Chromium / uvicorn | Report the missing tool and reference its setup instruction | 20.3 |

All errors recorded during a Collection_Run are associated with the `run_id` and exposed via the run-status endpoint so the UI reflects the actual outcome (Requirement 18.5).

## Caveats

Two methodological caveats are intrinsic to this data and are surfaced to the user rather than hidden:

- **Disclosure lag (handled).** Superstar and institutional holdings are published only after the reporting period closes; the public can act only once a position is disclosed. The system therefore computes returns from a **disclosure-lag entry date** (`quarter_end + 45 days`, `INVESTABLE_LAG_DAYS`) rather than the period end, eliminating look-ahead bias. This is implemented in `returns.py` and is the primary return reported everywhere (Requirement 12).
- **Survivorship bias (surfaced).** The set of currently-listed superstars over-represents investors who stayed successful and visible. Performance statistics derived from this set carry an **upward bias**. The system does not attempt to correct for it (the delisted/forgotten investors are not in the data) but **surfaces the caveat** alongside any success-rate, scorecard, or combination result so the user interprets the numbers accordingly (Requirement 14.7).

## Testing Strategy

The system uses a **dual approach**: property-based tests for the deterministic, input-sensitive logic, and example/integration/smoke tests for external I/O, UI, and configuration.

### Property-Based Tests

- **Library:** `hypothesis` (Python). A `.hypothesis` example database already exists in the repo, confirming PBT is in active use.
- **Iterations:** each property test runs a minimum of 100 generated examples.
- **Tagging:** each property test is tagged with a comment in the format `Feature: superstar-investor-tracker, Property {number}: {property_text}` and references the design property it implements.
- **Scope:** Properties 1-22 above. Generators produce: raw records with random/aliased/missing/extra source columns (Properties 1-3); random target universes and validation subsets (Property 4); random sequences of per-target success/failure/no-data outcomes (Property 5); random timestamps, cadence configs, and force flags (Property 6); random source/timestamp pairs (Property 7); random retry policies and fail-counts with an injected fake clock to record waits (Property 8); random record sets with duplicate natural keys across simulated runs (Property 9); random holdings with industries and periods (Property 10); random picks with synthetic price series (Property 11); random portfolios and minimum-common-picks values (Property 12); random `HoldingSeries` lists mixing valid/blank/junk/empty-series rows (Property 13); random holdings with varied ticker/exchange (Property 14); random clean holdings with null gaps in the series (Property 15); random holdings plus a price provider that sometimes returns `None` (Property 16); random strings with varied case/whitespace (Property 17); random holdings plus a deterministic synthetic `PriceProvider` covering ACTIVE/EXITED and short/long holding windows (Properties 18, 19); random multi-investor portfolios across categories (Properties 20, 21); random consecutive-quarter holding pairs (Property 22).
- External dependencies (Playwright, yfinance, AI provider, DB IO) are replaced with in-memory fakes/stubs in property tests so the logic is tested in isolation and 100+ iterations stay fast and free of network cost. In particular, `compute_position_return`, `score_investor`, and the pipeline stages all accept a `PriceProvider` stub.

### Example / Unit Tests

- Schema_Manager: concrete fixtures of real-world Trendlyne column layouts (and a column-rename across runs).
- Superstar extractor: a saved profile-page HTML fixture asserting ticker parsing from the stock link and correct quarter-column detection.
- Pipeline `stage_log`: a fixture run asserting one log line per stage and that `PipelineResult` exposes each stage's output (Requirement 10.8).
- `PriceCache`: a stubbed-fetch test verifying a historical `(ticker, date)` key is reused (cached forever), the current price is cached per day, and a fetch error yields `None` and is not cached.
- Enrichment no-data and error branches with a stubbed provider.
- Data retention failure (8.4), AI not-configured (17.2), AI failing (17.3), AI pass-through (17.4), AI no-mutation on failure (17.5) with injected adapters/stores.
- Validation display failure (19.4) and missing-tool health report (20.3).
- API endpoint tests for initiating runs per source (18.1), listing records (18.3), requesting analyses (18.4), and status reflecting orchestrator state (18.5).

### Integration Tests

- Scraper against **saved HTML/JSON fixtures** captured from each Trendlyne source (Requirements 1.1-1.3, 2.x, 3.1, 5.2): assert one record per row and correct field extraction, running offline and deterministically.
- A smoke check that collection uses a **headed** persistent context (not headless), reflecting the WAF constraint.
- Discovery pagination against a saved multi-page index fixture (3.1).
- End-to-end enrichment (11.2) against a recorded Yahoo response.
- A full collect-then-pipeline-then-analyze flow over a tiny fixture dataset (validation-mode happy path, 19.3).

### Smoke Tests

- SPA base URL is localhost and the server binds `127.0.0.1` only (18.6).
- `python -m tracker login` / `discover` / `serve` subcommands are wired and report missing tooling gracefully (20.3).
- Presence of Ubuntu and CentOS setup/run instructions and local-tooling install instructions (20.1, 20.2).

### Why PBT does not cover everything

Scraping (Requirements 1.1-1.3, 2.x, 3.1, 5.2), Yahoo enrichment I/O (11.2), AI provider behavior (Requirement 17), UI rendering (18.3, 18.4), parallel-collection timing/politeness (21.2, 21.3), and documentation/configuration checks (Requirement 20, 18.6) depend on external services, browser rendering, network timing, or one-time setup rather than on input variation. Running these 100+ times would not surface more bugs than a few representative examples, so they are validated with integration, example, and smoke tests instead.
