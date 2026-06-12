# Implementation Plan: Superstar Investor Tracker

## Overview

This plan builds the local-first, full-stack Superstar Investor Tracker incrementally in Python 3.11+ (FastAPI backend, Playwright scraper, yfinance enrichment, SQLite/SQLAlchemy store) with a React + Vite SPA. Work starts from foundational types and the configurable building blocks (config, retry, store, schema), proceeds to the deterministic logic (scheduler, analysis), then layers on the external-I/O components (scraper, enrichment, AI adapter), wires everything through the orchestrator and API, and finishes with the UI and portability instructions.

Property-based tests (Properties 1-12 from the design) are written with `hypothesis` and placed close to the logic they validate so errors surface early. External-I/O components are covered with integration, example, and smoke tests per the design's Testing Strategy. Test sub-tasks are marked optional with `*`.

## Tasks

- [x] 1. Set up project structure and core types
  - [x] 1.1 Initialize project, dependencies, and test framework
    - Create the backend package layout (`src/tracker/...`) and the `frontend/` placeholder
    - Add dependencies: `fastapi`, `uvicorn`, `playwright`, `yfinance`, `sqlalchemy`, `pyyaml`, `pandas`, `pytest`, `hypothesis`
    - Configure `pytest` and `hypothesis` (min 100 examples) and a project entry point
    - _Requirements: 15.1, 15.2_

  - [x] 1.2 Define core enums, value objects, and result types
    - Create `SourceType` (INDIVIDUAL, INSTITUTIONAL, FII, BULK_BLOCK, MUTUAL_FUND) and `SuperstarCategory`
    - Define `RawRecord`, `NormalizedRecord`, `ReportingPeriod`, `CollectionDecision`, `RetryResult`, `UpsertOutcome`, and analysis result dataclasses
    - _Requirements: 1.4, 2.2, 3.2, 6.2_

- [x] 2. Implement Config Manager
  - [x] 2.1 Implement config dataclasses and YAML loader
    - Implement `RetryPolicy`, `AnalysisConfig`, `ValidationConfig`, `CadenceConfig`, `AIConfig` with documented defaults
    - Load/save a single `config.yaml`; expose typed accessors including validation subset and retry policy
    - _Requirements: 5.4, 14.1, 12.1_

  - [x] 2.2 Write unit tests for config loading
    - Test default values, round-trip load/save, and override of retry policy and validation subset
    - _Requirements: 5.4, 14.1_

- [x] 3. Implement Retry_Handler
  - [x] 3.1 Implement configurable RetryHandler
    - Implement `run(operation, op_name)` honoring `max_attempts`, `wait_seconds`, and `backoff_multiplier`
    - Return `RetryResult.success` / `RetryResult.terminal_failure` (never raise past caller); inject a clock/sleep for testability
    - _Requirements: 5.1, 5.2, 5.3, 5.4_

  - [x] 3.2 Write property test for retry policy
    - **Property 8: Retry honors the configured policy**
    - **Validates: Requirements 5.1, 5.2, 5.3, 5.4**

- [x] 4. Implement Data_Store
  - [x] 4.1 Define SQLAlchemy models and database initialization
    - Define tables: HOLDINGS, BULK_DEALS, MUTUAL_FUND_HOLDINGS, STOCKS, PRICE_HISTORY, SOURCE_COLUMNS, COLLECTION_STATE, COLLECTION_ERRORS
    - Add unique constraints for dedup natural keys; enable SQLite WAL mode; create local DB file on init
    - _Requirements: 6.1, 6.2, 6.3_

  - [x] 4.2 Implement DataStore operations
    - Implement `upsert_record` (insert|update on natural key), `record_completion`, `last_completion`, `query_holdings`/deals/funds, and `attach_enrichment`
    - Surface structured retention/IO errors without aborting callers
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 4.4, 8.1_

  - [x] 4.3 Write property test for deduplication and retention
    - **Property 9: Persistence deduplicates by natural key and retains data**
    - **Validates: Requirements 6.1, 6.2, 6.3**

  - [x] 4.4 Write property test for completion timestamp round-trip
    - **Property 7: Completion timestamp round-trips**
    - **Validates: Requirements 4.4**

  - [x] 4.5 Write unit test for retention failure handling
    - Simulate a DB write/read failure and assert a structured retention-failure report is surfaced while operations continue
    - _Requirements: 6.4_

- [x] 5. Implement Schema_Manager
  - [x] 5.1 Implement core-field normalization
    - Map `RawRecord.columns` to `NormalizedRecord` core fields via per-source ordered candidate column-name aliases (entity, stock_id, reporting_period; deal_type/quantity/price/deal_date; fund/holding-change)
    - _Requirements: 1.4, 2.2, 2.3, 3.2_

  - [x] 5.2 Implement flexible column storage and missing-value markers
    - Store every source column name and raw value in `extra_columns`; preserve original names
    - Implement `register_columns` (seen-columns registry) and `apply_missing_markers` to insert explicit null markers for absent previously-seen columns
    - _Requirements: 7.1, 7.2, 7.3_

  - [x] 5.3 Write property test for core-field normalization
    - **Property 1: Normalization preserves required core fields**
    - **Validates: Requirements 1.4, 2.2, 2.3, 3.2**

  - [x] 5.4 Write property test for flexible column storage
    - **Property 2: Flexible column storage preserves every source column and its name**
    - **Validates: Requirements 7.1, 7.3**

  - [x] 5.5 Write property test for missing-value markers
    - **Property 3: Absent previously-seen columns get a missing-value marker**
    - **Validates: Requirements 7.2**

  - [x] 5.6 Write unit tests for real-world layouts and column rename
    - Use fixtures of real Trendlyne column layouts plus a column-rename across runs
    - _Requirements: 7.1, 7.2, 7.3_

- [x] 6. Implement Collection_Scheduler
  - [x] 6.1 Implement cadence decision logic
    - Implement `needs_collection` for quarterly+11d (superstar holdings), monthly+11d (mutual funds), and EOD (bulk/block deals)
    - Reconcile force vs up-to-date: forced refresh collects only when stored data is not current; otherwise SKIP_UP_TO_DATE
    - _Requirements: 4.1, 4.2, 4.3_

  - [x] 6.2 Write property test for cadence decisions
    - **Property 6: Cadence decision is correct for all currentness/force combinations**
    - **Validates: Requirements 4.1, 4.2, 4.3**

- [x] 7. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 8. Implement Scraper (Playwright hybrid strategy)
  - [x] 8.1 Implement superstar holdings scraper
    - Implement `collect_superstar_holdings(category, targets)` using JSON/XHR interception with DOM fallback, yielding `RawRecord` per stock with preserved source column names
    - Run each target through the Retry_Handler
    - _Requirements: 1.1, 1.2, 1.3, 1.4_

  - [x] 8.2 Implement bulk/block deals scraper
    - Implement `collect_bulk_block_deals()` yielding one `RawRecord` per deal; associate shareholding-overview data when present
    - _Requirements: 2.1, 2.2, 2.3_

  - [x] 8.3 Implement mutual fund holdings scraper
    - Implement `collect_mutual_fund_holdings(targets)` for configured category/plan selection, yielding one `RawRecord` per holding change
    - _Requirements: 3.1, 3.2_

  - [x] 8.4 Write integration tests against saved fixtures
    - Use captured HTML/JSON fixtures for each source; assert one record per row and correct field extraction (offline, deterministic)
    - _Requirements: 1.1, 1.2, 1.3, 2.1, 3.1_

- [x] 9. Implement Enrichment_Service
  - [x] 9.1 Implement PriceDataProvider and yfinance adapter
    - Define `PriceDataProvider` protocol; implement the yfinance-backed provider with NSE `.NS` / BSE `.BO` symbol mapping stored for correction
    - _Requirements: 8.1_

  - [x] 9.2 Implement EnrichmentService
    - Implement `enrich(stock_ids)` using the Retry_Handler; cache results in the Data_Store
    - On terminal per-stock failure record an enrichment error and continue; on no-data mark `enrichment_status = "no_data"`, treat as completed, and continue
    - _Requirements: 8.1, 8.2, 8.3_

  - [x] 9.3 Write unit tests for enrichment branches
    - Mock the provider to test success, no-data, and error-after-retry branches and the resulting summary counts
    - _Requirements: 8.2, 8.3_

- [x] 10. Implement Analysis_Engine
  - [x] 10.1 Implement industry-focus analysis
    - Aggregate holdings by industry with optional reporting-period filter; group unknown industry under "Unknown"; return empty result with explanatory message when nothing matches
    - _Requirements: 9.1, 9.2, 9.3_

  - [x] 10.2 Write property test for industry focus
    - **Property 10: Industry-focus aggregation conserves counts and respects the period filter**
    - **Validates: Requirements 9.1, 9.2, 9.3**

  - [x] 10.3 Implement pick return and investor success rate
    - Implement `return(pick)` and success criterion; compute success rate over evaluable picks, exclude and count picks lacking price data, and report threshold and holding window
    - _Requirements: 10.1, 10.2, 10.3, 10.4_

  - [x] 10.4 Write property test for success rate
    - **Property 11: Success-rate computation matches its definition**
    - **Validates: Requirements 10.1, 10.2, 10.3, 10.4**

  - [x] 10.5 Implement combination analysis
    - Compute common picks as set intersection of members' held stocks, compute combo success rate, filter by minimum common picks, and rank descending
    - _Requirements: 11.1, 11.2, 11.3_

  - [x] 10.6 Write property test for combination analysis
    - **Property 12: Combination analysis uses set intersection, filters by minimum, and ranks descending**
    - **Validates: Requirements 11.1, 11.2, 11.3**

- [x] 11. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 12. Implement AI_Adapter
  - [x] 12.1 Implement AIAdapter interface, NullAIAdapter, and factory
    - Define `AIAdapter` protocol and `AIAnalysisRequest`/`AIAnalysisResult`; implement `NullAIAdapter` that reports "AI not configured" and never raises into core flows
    - Construct a concrete adapter only when `AIConfig.provider` is set; route calls through the Retry_Handler
    - _Requirements: 12.1, 12.2, 12.4_

  - [x] 12.2 Write unit tests for AI adapter scenarios
    - Test not-configured (NullAIAdapter), provider failing/non-AI unaffected, pass-through of result, and terminal failure leaving stored data unchanged
    - _Requirements: 12.2, 12.3, 12.4, 12.5_

- [x] 13. Implement Collection Orchestrator
  - [x] 13.1 Implement orchestrator with run tracking, validation filtering, and failure isolation
    - Run a Collection_Run as a background task with a `run_id`; consult the scheduler per source; restrict targets to the validation subset in validation mode
    - Isolate per-target failures (record COLLECTION_ERRORS, continue); record per-source completion timestamps; expose actual run status
    - _Requirements: 4.1, 4.4, 1.5, 1.6, 3.3, 8.2, 13.4, 14.2_

  - [x] 13.2 Write property test for validation subset
    - **Property 4: Collection respects the validation subset**
    - **Validates: Requirements 1.5, 3.3, 14.2**

  - [x] 13.3 Write property test for failure isolation
    - **Property 5: Failures are isolated and every target is processed**
    - **Validates: Requirements 1.6, 8.2, 8.3**

- [x] 14. Implement API_Server
  - [x] 14.1 Implement FastAPI app with collection and run-status endpoints
    - Bind to `127.0.0.1` only; implement `POST /api/collect` (source, validation, force) returning a run_id and `GET /api/runs/{run_id}` returning actual orchestrator status
    - _Requirements: 13.1, 13.4, 14.2_

  - [x] 14.2 Implement data-listing, enrichment, and config endpoints
    - Implement `GET /api/holdings`, `/api/deals`, `/api/funds`; `POST /api/enrich`; `GET`/`PUT /api/config`
    - _Requirements: 13.2, 14.3, 8.1, 5.4, 14.1_

  - [x] 14.3 Implement analysis endpoints
    - Implement `GET /api/analysis/industry-focus`, `/api/analysis/success-rate`, `/api/analysis/combinations`, returning results plus the formula parameters used
    - _Requirements: 9.1, 10.1, 11.1, 13.3_

  - [x] 14.4 Implement AI and health endpoints
    - Implement `POST /api/ai/analyze` (guarded by configured provider) and `GET /api/health` reporting missing local tooling (Playwright + browser) with setup references
    - _Requirements: 12.4, 12.5, 15.3_

  - [x] 14.5 Write API endpoint tests
    - Test initiating runs per source (13.1), listing records (13.2), requesting analyses (13.3), and status reflecting orchestrator state (13.4); include validation display-failure handling (14.4)
    - _Requirements: 13.1, 13.2, 13.3, 13.4, 14.4_

  - [x] 14.6 Write smoke test for loopback binding
    - Assert the server binds `127.0.0.1` only
    - _Requirements: 13.5_

- [x] 15. Implement Web_UI
  - [x] 15.1 Scaffold SPA and local API client
    - Set up React + Vite SPA served as static assets by FastAPI; configure an API client whose base URL is the local API server
    - _Requirements: 13.5_

  - [x] 15.2 Implement Collection view with live status
    - Trigger runs per source with validation and force toggles; poll and display the actual run status reported by the API_Server
    - _Requirements: 13.1, 13.4, 14.2, 14.3_

  - [x] 15.3 Implement Data view
    - Display Holding_Records, Bulk_Deal_Records, and Mutual_Fund_Records in tables
    - _Requirements: 13.2, 14.3_

  - [x] 15.4 Implement Analysis view
    - Request industry-focus, success-rate, and combination analyses; display results with the formula and parameters used
    - _Requirements: 13.3, 10.4_

  - [x] 15.5 Implement Settings view
    - Edit retry policy, validation subset, analysis parameters, and AI provider via the config endpoints
    - _Requirements: 5.4, 14.1, 12.1_

  - [x] 15.6 Write smoke test for SPA base URL
    - Assert the SPA base URL targets localhost and communicates only with the local API server
    - _Requirements: 13.5_

- [x] 16. Portability and run instructions
  - [x] 16.1 Write setup/run instructions and wire health tooling check
    - Provide Ubuntu and CentOS setup/run instructions and instructions for installing local tooling (Playwright + browser) required for advanced collection; wire the health probe to reference these
    - _Requirements: 15.1, 15.2, 15.3_

  - [x] 16.2 Write smoke test for documentation presence
    - Assert Ubuntu/CentOS setup-run instructions and local-tooling install instructions exist
    - _Requirements: 15.1, 15.2_

- [x] 17. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional test sub-tasks and can be skipped for a faster MVP.
- Each task references specific requirements (granular sub-requirements) for traceability.
- Property tests (`hypothesis`, min 100 examples) validate the deterministic logic; scraping, Yahoo I/O, AI, UI, and docs are validated with integration/example/smoke tests per the design's Testing Strategy.
- Checkpoints ensure incremental validation at natural boundaries.
- The system favors record-and-continue over abort so single-target failures never crash a run.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2"] },
    { "id": 2, "tasks": ["2.1", "3.1", "4.1", "5.1", "6.1", "9.1", "10.1", "12.1"] },
    { "id": 3, "tasks": ["2.2", "3.2", "4.2", "5.2", "6.2", "8.1", "9.2", "10.2", "10.3", "12.2"] },
    { "id": 4, "tasks": ["4.3", "4.4", "4.5", "5.3", "5.4", "5.5", "5.6", "8.2", "9.3", "10.4", "10.5", "13.1"] },
    { "id": 5, "tasks": ["8.3", "10.6", "13.2", "13.3", "14.1"] },
    { "id": 6, "tasks": ["8.4", "14.2"] },
    { "id": 7, "tasks": ["14.3"] },
    { "id": 8, "tasks": ["14.4"] },
    { "id": 9, "tasks": ["14.5", "14.6", "15.1", "16.1"] },
    { "id": 10, "tasks": ["15.2", "15.3", "15.4", "15.5"] },
    { "id": 11, "tasks": ["15.6", "16.2"] }
  ]
}
```
