# Requirements Document

## Introduction

The Superstar Investor Tracker is a full-stack, local-first application that collects, stores, enriches, and analyzes Indian stock market investment data published by "superstar" investors and institutions. The primary data source is Trendlyne, which publishes holdings for individual investors, institutional investors, and Foreign Institutional Investors (FII), as well as bulk and block deals and mutual fund holdings. The application supplements this data with additional stock information retrieved from Yahoo Finance.

The system enables a non-expert user to answer analytical questions such as which industries are receiving investor focus, what the historical success rate of an investor's stock picks is, and which combinations of investors produce picks with higher success rates. The system runs predominantly on the user's laptop, minimizes redundant data collection by respecting each source's publication cadence, tolerates source tables that add or change columns over time, and exposes an extension point for future pluggable AI analysis providers.

Trendlyne actively blocks anonymous and headless browser access through its web application firewall. To collect reliably, the system uses a persistent, user-authenticated browser session driven through a headed (visible) browser. Collection is organized as a staged, separately-testable data pipeline (filter, reduce, transform/normalize, enrich, load) so that nothing collected is silently dropped and each stage can be validated independently.

This document defines the requirements for the system. Implementation details (specific libraries, schema design, algorithms) are intentionally deferred to the design phase.

### Design Constraints And Caveats

- **Disclosure lag**: Superstar and institutional holdings are published after the reporting period closes. The public can only act on a disclosed position after it becomes visible. Return computations therefore use a disclosure-lag entry date (approximately 45 days after the reporting period-end) rather than the period-end itself, to avoid look-ahead bias.
- **Survivorship bias**: The set of currently-listed superstars over-represents investors who have remained successful and visible. Analytical results derived from this set carry survivorship bias, and the system surfaces this caveat rather than presenting results as bias-free.
- **Politeness**: Even when collecting in parallel, the system remains polite to the source by bounding concurrency and pacing requests.

## Glossary

- **Tracker_System**: The complete full-stack application, comprising the backend services, the data store, and the web user interface.
- **Web_UI**: The local browser-based user interface through which the user triggers collection, views data, and requests analyses.
- **API_Server**: The backend service that exposes operations to the Web_UI and coordinates the other components.
- **Scraper**: The component that navigates source websites and extracts structured investment data.
- **Auth_Session**: The persistent authenticated browser session (cookies and profile state) created when the user logs in once through a headed browser, stored on disk and reused by subsequent Collection_Runs.
- **Browser_Profile**: The on-disk browser profile directory that holds the Auth_Session and is loaded by the headed browser during collection.
- **Investor_Index**: The paginated Trendlyne listing pages, one set per category (Individual, Institutional, FII), from which superstar profile URLs are discovered.
- **Investor_Directory**: The cached set of discovered superstar profile URLs keyed by category, produced by the auto-discovery process.
- **Collection_Scheduler**: The component that determines whether a given data source requires fresh collection based on its publication cadence and the timestamp of previously collected data.
- **Retry_Handler**: The component that re-attempts failed network or scraping operations according to a defined retry policy.
- **Data_Store**: The local persistent database where collected, enriched, and derived data is stored.
- **Data_Pipeline**: The staged processing flow that transforms raw scraped tables into clean, normalized, deduplicated records through the Filter_Stage, Reduce_Stage, Transform_Stage, Enrich_Stage, and Load_Stage.
- **Filter_Stage**: The pipeline stage that drops non-data rows such as header, total, blank, and no-data rows.
- **Reduce_Stage**: The pipeline stage that drops UI-noise columns (such as Expand and History controls) while keeping useful fields.
- **Transform_Stage**: The pipeline stage that normalizes data, including reshaping wide per-quarter columns into long time-series rows, parsing formatted values such as "3,920.1 Cr" into numeric values, and assigning canonical stock keys.
- **Enrich_Stage**: The pipeline stage that adds derived and external data such as the Yahoo symbol mapping, price history, and computed returns.
- **Load_Stage**: The pipeline stage that persists the clean, normalized, deduplicated records into the Data_Store.
- **Schema_Manager**: The component that maps source table columns to the Data_Store and accommodates new or changed columns without data loss.
- **Enrichment_Service**: The component that retrieves supplementary stock information and price history from Yahoo Finance.
- **Yahoo_Symbol**: The Yahoo Finance ticker symbol derived from a Trendlyne ticker, suffixed for the listing exchange (".NS" for NSE, ".BO" for BSE).
- **Price_Cache**: The on-disk cache of retrieved price history used to avoid redundant Yahoo Finance requests.
- **Analysis_Engine**: The component that computes analytical results such as industry focus, investor success rate, investor scorecards, cross-investor consensus, quarterly change tracking, and investor-combination success rate.
- **AI_Adapter**: The pluggable interface through which an external AI provider can be invoked to analyze stocks or produce recommendations.
- **Superstar**: An individual investor, institutional investor, or FII listed on Trendlyne whose portfolio holdings are tracked.
- **Holding_Record**: A single row representing a Superstar's position in a specific stock for a specific reporting period.
- **Holding_Time_Series**: The ordered set of quarterly holding percentages for a single Superstar-stock position across multiple consecutive Reporting_Periods.
- **Position_Status**: The classification of a Superstar-stock position as ACTIVE (held in the latest Reporting_Period) or EXITED (previously held, now zero).
- **Entry_Quarter**: The first Reporting_Period in which a Superstar-stock position became a positive holding.
- **Exit_Quarter**: The Reporting_Period in which a previously held position became zero, applicable to EXITED positions.
- **Position_Change**: The per-quarter classification of a position relative to the prior quarter as NEW, ADD, TRIM, or EXIT.
- **Investable_Return**: A return computed from a disclosure-lag entry price (approximately 45 days after the Entry_Quarter end) to an exit price, avoiding look-ahead bias.
- **CAGR**: The compound annual growth rate (annualized return) of a position over its holding window.
- **Consensus_Picks**: Stocks held simultaneously by multiple Superstars across categories, used to measure conviction across investors.
- **Investor_Scorecard**: The per-Superstar summary of win rate, average return, median return, average CAGR, and best and worst positions.
- **Bulk_Deal_Record**: A single row representing a bulk or block deal reported by NSE or BSE.
- **Mutual_Fund_Record**: A single row representing a mutual fund's holding for a reporting month.
- **Reporting_Period**: The calendar period (quarter or month) to which a Holding_Record or Mutual_Fund_Record applies.
- **Publication_Cadence**: The schedule on which a source publishes updated data (quarterly for Individual, Institutional, and FII superstar holdings; monthly for mutual fund holdings; end-of-day for bulk and block deals).
- **Collection_Priority_Order**: The order in which sources are collected by default: Individual, then Institutional, then FII, then Mutual Funds.
- **Success_Rate**: A measurable percentage representing how often a Superstar's stock picks met a defined positive-return criterion over a defined holding window.
- **Collection_Run**: A single execution of data collection for one or more sources.
- **Retry_Policy**: The configured maximum number of attempts and the wait interval between attempts used by the Retry_Handler.

## Requirements

### Requirement 1: Collect Superstar Holdings From Trendlyne

**User Story:** As an investor-researcher, I want the system to collect holdings of individual, institutional, and FII superstars from Trendlyne, so that I can analyze where star investors are putting their money.

#### Acceptance Criteria

1. WHEN the user initiates a Collection_Run for individual superstars, THE Scraper SHALL navigate to each individual superstar profile and extract one Holding_Record per stock held.
2. WHEN the user initiates a Collection_Run for institutional superstars, THE Scraper SHALL navigate to each institutional superstar profile and extract one Holding_Record per stock held.
3. WHEN the user initiates a Collection_Run for FII superstars, THE Scraper SHALL navigate to each FII superstar profile and extract one Holding_Record per stock held.
4. WHEN the Scraper extracts a Holding_Record, THE Scraper SHALL include the Superstar name, the stock identifier, the stock NSE or BSE ticker extracted from the stock link, and the Reporting_Period in the Holding_Record.
5. WHEN the Scraper extracts a Holding_Record, THE Scraper SHALL capture the full quarterly Holding_Time_Series across all available Reporting_Periods, the quantity held, the holding value, and the latest change percentage.
6. WHEN the Scraper has captured a Holding_Time_Series for a position, THE Scraper SHALL set the Position_Status to ACTIVE when the latest Reporting_Period holding is positive and to EXITED when the latest Reporting_Period holding is zero after a prior positive holding.
7. WHEN the Scraper has captured a Holding_Time_Series for a position, THE Scraper SHALL determine the Entry_Quarter as the first Reporting_Period in which the holding became positive.
8. WHERE the user has configured a limited subset of superstars for validation, THE Scraper SHALL collect holdings only for the superstars in that subset.
9. IF a superstar profile page cannot be reached after the Retry_Policy is exhausted, THEN THE Scraper SHALL record a collection error for that superstar and continue with the remaining superstars regardless of the number or type of preceding collection errors.

### Requirement 2: Authenticated Browser Collection

**User Story:** As an investor-researcher, I want the system to collect from Trendlyne using my own logged-in session in a visible browser, so that collection is not blocked by the source's anti-bot protection.

#### Acceptance Criteria

1. THE Scraper SHALL perform Collection_Runs using a headed browser that loads the persisted Browser_Profile and Auth_Session.
2. THE Tracker_System SHALL provide a one-time login operation in which the user logs in through a headed browser and the resulting Auth_Session is persisted to disk.
3. WHEN a Collection_Run begins and a persisted Auth_Session exists, THE Scraper SHALL reuse the persisted Auth_Session rather than prompting the user to log in again.
4. IF a Collection_Run starts and no valid Auth_Session is available, THEN THE Scraper SHALL report that authentication is required and SHALL reference the one-time login operation.
5. IF the source returns an access-denied response during a Collection_Run, THEN THE Scraper SHALL report that the Auth_Session is invalid or expired and SHALL reference the one-time login operation.

### Requirement 3: Auto-Discover Superstar Investors With Pagination

**User Story:** As an investor-researcher, I want the system to discover the full list of superstar investors automatically, so that I do not have to maintain investor URLs by hand.

#### Acceptance Criteria

1. WHEN the user initiates investor discovery for a category, THE Scraper SHALL navigate the paginated Investor_Index for that category by following the client-side "Next" control until no further pages remain.
2. THE Scraper SHALL perform discovery for the Individual, Institutional, and FII categories.
3. WHEN discovery for a category completes, THE Scraper SHALL store the discovered superstar profile URLs in the Investor_Directory keyed by category.
4. WHEN a subsequent Collection_Run requires superstar profiles, THE Scraper SHALL reuse the cached Investor_Directory rather than re-running discovery, unless the user requests rediscovery.
5. IF an Investor_Index page cannot be reached after the Retry_Policy is exhausted, THEN THE Scraper SHALL record a discovery error for that page and retain the profile URLs discovered from the reachable pages.

### Requirement 4: Collect Bulk And Block Deals

**User Story:** As an investor-researcher, I want the system to collect the latest bulk and block deals from NSE and BSE, so that I can observe recent large transactions by tracked entities.

#### Acceptance Criteria

1. WHEN the user initiates a Collection_Run for bulk and block deals, THE Scraper SHALL extract one Bulk_Deal_Record per reported deal from the Trendlyne bulk and block deals source.
2. WHEN the Scraper extracts a Bulk_Deal_Record, THE Scraper SHALL include the stock identifier, the transacting entity name, the deal type, the quantity, the price, and the deal date in the Bulk_Deal_Record.
3. WHERE shareholding-overview data is available on the bulk and block deals source, THE Scraper SHALL associate the shareholding-overview data with the corresponding Bulk_Deal_Record.

### Requirement 5: Collect Mutual Fund Holdings

**User Story:** As an investor-researcher, I want the system to collect mutual fund holdings on the monthly cadence at which they are published, so that I can track monthly shifts in fund positions.

#### Acceptance Criteria

1. THE Scraper SHALL treat mutual fund holdings as monthly data published on a monthly Publication_Cadence.
2. WHEN the user initiates a Collection_Run for mutual funds, THE Scraper SHALL collect mutual fund holdings from the stock-centric monthly mutual fund holding view at the path "/equity/monthly-mutual-fund-share-holding/{id}/{TICKER}/".
3. WHEN the Scraper extracts a Mutual_Fund_Record from the monthly view, THE Scraper SHALL include the fund name, the stock identifier, the monthly holding value, the assets under management value, the shares held, the month change percentage, and the Reporting_Period.
4. THE Scraper SHALL treat the stock-centric monthly mutual fund holding view as the preferred mutual fund source.
5. WHERE the user has configured a limited subset of mutual funds for validation, THE Scraper SHALL collect holdings only for the mutual funds in that subset.

### Requirement 6: Respect Publication Cadence To Avoid Redundant Collection

**User Story:** As a user with limited bandwidth and time, I want the system to skip re-collecting data that has not been updated at the source, so that collection runs are efficient.

#### Acceptance Criteria

1. WHEN a Collection_Run is initiated for a source, THE Collection_Scheduler SHALL compare the timestamp of the most recently stored data for that source against the source Publication_Cadence.
2. IF the most recently stored data for a source is current relative to its Publication_Cadence, THEN THE Collection_Scheduler SHALL skip collection for that source and report that the data is up to date, including when a forced refresh has been requested.
3. WHERE the user requests a forced refresh AND the stored data for a source is not current relative to its Publication_Cadence, THE Collection_Scheduler SHALL collect that source.
4. WHEN a Collection_Run completes for a source, THE Data_Store SHALL record the completion timestamp for that source.
5. THE Collection_Scheduler SHALL apply a quarterly Publication_Cadence to Individual, Institutional, and FII superstar holdings, a monthly Publication_Cadence to mutual fund holdings, and an end-of-day Publication_Cadence to bulk and block deals.
6. WHEN a Collection_Run is initiated for multiple sources without an explicit per-source order, THE Collection_Scheduler SHALL collect sources in the Collection_Priority_Order of Individual, then Institutional, then FII, then Mutual Funds.

### Requirement 7: Retry Failed Operations

**User Story:** As a user collecting data over an unreliable network, I want failed network and scraping operations to be retried automatically, so that transient failures do not abort the collection.

#### Acceptance Criteria

1. IF a network or scraping operation fails, THEN THE Retry_Handler SHALL re-attempt the operation according to the configured Retry_Policy.
2. WHILE the number of attempts for an operation is below the Retry_Policy maximum, THE Retry_Handler SHALL wait the configured interval before each re-attempt.
3. IF an operation fails after the Retry_Policy maximum attempts is reached, THEN THE Retry_Handler SHALL report a terminal failure for that operation.
4. THE Retry_Handler SHALL allow the maximum attempt count and the wait interval to be configured by the user.

### Requirement 8: Persist Data Locally With Deduplication

**User Story:** As a local-first user, I want collected data stored on my own machine without duplicate records, so that I retain my data and avoid redundant storage.

#### Acceptance Criteria

1. WHEN the Scraper produces a Holding_Record, a Bulk_Deal_Record, or a Mutual_Fund_Record, THE Data_Store SHALL persist the record on the local machine.
2. IF a record being persisted matches an existing record on its source, entity, stock identifier, and Reporting_Period, THEN THE Data_Store SHALL update the existing record rather than create a duplicate.
3. THE Data_Store SHALL retain previously collected records across Collection_Runs.
4. IF historical data retention cannot be guaranteed, THEN THE Tracker_System SHALL allow collection and analysis operations to continue and SHALL report the retention failure to the user.

### Requirement 9: Accommodate Dynamic Source Columns

**User Story:** As a user whose data sources evolve, I want the system to handle new or changed columns from source tables, so that collection does not break when a source adds a column.

#### Acceptance Criteria

1. WHEN the Scraper extracts a record containing a column not previously seen for that source, THE Schema_Manager SHALL store the new column value without discarding it.
2. IF a previously seen column is absent from a newly extracted record, THEN THE Schema_Manager SHALL persist the record with a missing-value marker for the absent column, regardless of which column is absent.
3. THE Schema_Manager SHALL preserve the source column name associated with each stored column value.

### Requirement 10: Process Scraped Data Through A Staged Pipeline

**User Story:** As a data-quality-conscious user, I want collected data to flow through explicit, separately-testable stages, so that I can trust the cleaned data and verify each transformation independently.

#### Acceptance Criteria

1. THE Data_Pipeline SHALL process scraped data through the ordered stages Filter_Stage, Reduce_Stage, Transform_Stage, Enrich_Stage, and Load_Stage.
2. WHEN raw scraped rows enter the Filter_Stage, THE Filter_Stage SHALL drop header rows, total rows, blank rows, and no-data rows.
3. WHEN rows enter the Reduce_Stage, THE Reduce_Stage SHALL drop user-interface-noise columns such as Expand and History controls and SHALL retain the useful fields.
4. WHEN rows enter the Transform_Stage, THE Transform_Stage SHALL reshape wide per-quarter columns into long time-series rows, parse formatted values such as "3,920.1 Cr" into numeric values, and assign canonical stock keys.
5. WHEN rows enter the Enrich_Stage, THE Enrich_Stage SHALL add the Yahoo_Symbol mapping, price history, and computed returns.
6. WHEN rows enter the Load_Stage, THE Load_Stage SHALL persist clean, normalized, deduplicated records to the Data_Store.
7. THE Data_Pipeline SHALL retain every collected position, and IF a position lacks required price data, THEN THE Data_Pipeline SHALL retain that position and flag it as unpriced rather than discarding it.
8. THE Data_Pipeline SHALL expose the output of each stage so that each stage can be tested independently.

### Requirement 11: Enrich Stocks With Yahoo Finance Data

**User Story:** As an investor-researcher, I want supplementary stock information and price history from Yahoo Finance, so that I can compute returns and have additional context beyond Trendlyne data.

#### Acceptance Criteria

1. WHEN the user requests enrichment for a stock, THE Enrichment_Service SHALL map the Trendlyne ticker to a Yahoo_Symbol using the ".NS" suffix for NSE-listed stocks and the ".BO" suffix for BSE-listed stocks.
2. WHEN the Enrichment_Service has resolved a Yahoo_Symbol, THE Enrichment_Service SHALL retrieve price history for that stock from Yahoo Finance and associate it with the stock in the Data_Store.
3. THE Enrichment_Service SHALL store retrieved price history in the Price_Cache and SHALL reuse cached price history rather than re-requesting it when the cached data covers the requested range.
4. IF a Yahoo Finance request fails after the Retry_Policy is exhausted, THEN THE Enrichment_Service SHALL record an enrichment error for that stock and continue with the remaining stocks.
5. WHERE Yahoo Finance returns no data for a Yahoo_Symbol, THE Enrichment_Service SHALL record that the stock has no available enrichment data, treat the enrichment as completed, and continue processing the remaining stocks.

### Requirement 12: Compute Investable Returns Without Look-Ahead Bias

**User Story:** As an investor-researcher, I want returns computed from the date the public could actually have acted on a disclosed position, so that the reported performance is realistic rather than inflated by look-ahead bias.

#### Acceptance Criteria

1. WHEN the Analysis_Engine computes the return for a position, THE Analysis_Engine SHALL take the entry price as the price approximately 45 days after the Entry_Quarter end, representing the disclosure-lag date on which the public could act.
2. WHERE a position has Position_Status ACTIVE, THE Analysis_Engine SHALL take the exit price as the current price.
3. WHERE a position has Position_Status EXITED, THE Analysis_Engine SHALL take the exit price as the price approximately 45 days after the Exit_Quarter end.
4. WHEN the Analysis_Engine has determined the entry and exit prices, THE Analysis_Engine SHALL compute the Investable_Return and the CAGR for the position.
5. IF a position lacks the price data required to compute the Investable_Return, THEN THE Analysis_Engine SHALL exclude that position from return statistics and SHALL count it separately as unpriced.

### Requirement 13: Analyze Industry Focus

**User Story:** As an investor-researcher, I want to see which industries tracked investors are focusing on, so that I can identify sector trends.

#### Acceptance Criteria

1. WHEN the user requests an industry-focus analysis, THE Analysis_Engine SHALL aggregate Holding_Records by industry and return the count of holdings per industry.
2. WHERE the user specifies a Reporting_Period filter, THE Analysis_Engine SHALL restrict the industry-focus analysis to records within that Reporting_Period.
3. IF no Holding_Records satisfy the requested analysis filters, THEN THE Analysis_Engine SHALL return an empty result with an explanatory message.

### Requirement 14: Analyze Investor Success Rate And Scorecard

**User Story:** As a non-expert investor-researcher, I want the system to compute an investor's stock-pick success rate and a summary scorecard, so that I can judge an investor's track record without doing the math myself.

#### Acceptance Criteria

1. THE Analysis_Engine SHALL define Success_Rate as the percentage of a Superstar's picks that met the configured positive-return criterion over the configured holding window.
2. WHEN the user requests a success-rate analysis for a Superstar, THE Analysis_Engine SHALL compute the Success_Rate using the Superstar Holding_Records and the enriched stock price information.
3. WHEN the user requests an Investor_Scorecard for a Superstar, THE Analysis_Engine SHALL report the win rate, the average return, the median return, the average CAGR, the best position, and the worst position.
4. THE Analysis_Engine SHALL report the median return alongside the average return so that the user can see the effect of return skew.
5. IF the enriched price information required to evaluate a pick is unavailable, THEN THE Analysis_Engine SHALL exclude that pick from the Success_Rate computation and report the count of excluded picks.
6. THE Analysis_Engine SHALL present the configured positive-return criterion and holding window alongside each Success_Rate result.
7. WHEN the Analysis_Engine presents results derived from the set of currently-listed Superstars, THE Analysis_Engine SHALL surface the survivorship-bias caveat alongside the result.

### Requirement 15: Analyze Investor Combinations And Cross-Investor Consensus

**User Story:** As an investor-researcher, I want to find combinations of investors whose shared picks have a higher success rate and to see how many superstars hold each stock, so that I can identify high-conviction overlaps.

#### Acceptance Criteria

1. WHEN the user requests a combination analysis, THE Analysis_Engine SHALL identify stocks held in common by each evaluated combination of Superstars and compute the Success_Rate of those common picks.
2. WHEN the combination analysis completes, THE Analysis_Engine SHALL rank the evaluated combinations by Success_Rate in descending order.
3. WHERE the user specifies a minimum number of common picks, THE Analysis_Engine SHALL exclude combinations whose count of common picks is below that minimum.
4. WHEN the user requests a consensus analysis, THE Analysis_Engine SHALL report, for each stock, the count of Superstars holding the stock across the Individual, Institutional, FII, and Mutual Fund categories as the Consensus_Picks measure.
5. WHEN the user requests an overlap analysis between Superstars, THE Analysis_Engine SHALL compute the set intersection of their portfolios and the Jaccard similarity of their portfolios.
6. WHEN the user requests a consensus backtest, THE Analysis_Engine SHALL compare the Investable_Return of multi-investor Consensus_Picks against the Investable_Return of single-investor picks and report whether consensus picks outperformed.

### Requirement 16: Track Quarterly Position Changes

**User Story:** As an investor-researcher, I want to see who is buying and selling each quarter, so that I can follow changes in conviction over time.

#### Acceptance Criteria

1. WHEN the user requests quarterly change tracking, THE Analysis_Engine SHALL classify each position across consecutive Reporting_Periods as a Position_Change of NEW, ADD, TRIM, or EXIT.
2. THE Analysis_Engine SHALL classify a position as NEW when the holding became positive in the later Reporting_Period after being absent or zero in the earlier Reporting_Period.
3. THE Analysis_Engine SHALL classify a position as ADD when the holding percentage increased between consecutive Reporting_Periods.
4. THE Analysis_Engine SHALL classify a position as TRIM when the holding percentage decreased between consecutive Reporting_Periods while remaining positive.
5. THE Analysis_Engine SHALL classify a position as EXIT when the holding became zero in the later Reporting_Period after being positive in the earlier Reporting_Period.

### Requirement 17: Support Pluggable AI Analysis

**User Story:** As a user with limited AI API access today, I want the system to support pluggable AI providers, so that I can add AI-driven stock analysis and recommendations in the future without redesigning the system.

#### Acceptance Criteria

1. THE Tracker_System SHALL expose an AI_Adapter interface through which an external AI provider can receive stock data and return analysis or recommendations.
2. WHERE no AI provider is configured, THE Tracker_System SHALL provide all non-AI functionality without error.
3. WHERE a configured AI provider is failing, THE Tracker_System SHALL keep all non-AI functionality available.
4. WHEN an AI provider is configured and the user requests an AI analysis, THE AI_Adapter SHALL pass the relevant stock data to the configured provider and return the provider result to the user.
5. IF a configured AI provider request fails after the Retry_Policy is exhausted, THEN THE AI_Adapter SHALL report the failure and leave existing stored data unchanged.

### Requirement 18: Provide A Full-Stack Local Interface

**User Story:** As a user, I want a local web interface to control collection and view analyses, so that I can operate the system without using the command line for routine tasks.

#### Acceptance Criteria

1. THE Web_UI SHALL allow the user to initiate a Collection_Run for any supported source.
2. THE Web_UI SHALL allow the user to perform the one-time login operation that persists the Auth_Session.
3. THE Web_UI SHALL display collected Holding_Records, Bulk_Deal_Records, and Mutual_Fund_Records.
4. THE Web_UI SHALL allow the user to request industry-focus, success-rate, scorecard, consensus, quarterly-change, and combination analyses and SHALL display the results.
5. WHILE a Collection_Run is in progress, THE Web_UI SHALL display the actual collection run status reported by the API_Server.
6. WHEN the API_Server is running on the local machine, THE Web_UI SHALL communicate only with the local API_Server.

### Requirement 19: Validate With A Limited Investor Subset

**User Story:** As a cautious user, I want to validate the system against a few investors first, so that I can confirm correctness before collecting at full scale.

#### Acceptance Criteria

1. THE Tracker_System SHALL allow the user to configure a validation subset of superstars and mutual funds.
2. WHEN a Collection_Run is initiated in validation mode, THE Scraper SHALL collect data only for the configured validation subset.
3. WHEN a validation Collection_Run completes, THE Web_UI SHALL display the collected records so the user can confirm correctness.
4. IF the collected records cannot be displayed, THEN THE Tracker_System SHALL allow the validation Collection_Run to complete and SHALL report the display failure to the user.

### Requirement 20: Portability And Run Instructions

**User Story:** As a user who runs the system on different machines, I want the system to be portable with clear setup instructions, so that I can run it on Ubuntu and CentOS.

#### Acceptance Criteria

1. THE Tracker_System SHALL provide written setup and run instructions for Ubuntu and for CentOS.
2. THE Tracker_System SHALL provide written instructions for installing the local tooling required for advanced data collection.
3. WHERE a required local tool is not installed, THE Tracker_System SHALL report the missing tool and reference the corresponding setup instruction.

### Requirement 21: Collect Multiple Targets In Parallel

**User Story:** As a user collecting from many investor profiles, I want the system to collect several targets at once, so that a full collection run finishes in less time.

#### Acceptance Criteria

1. WHEN a Collection_Run includes multiple targets, THE Scraper SHALL collect multiple targets concurrently using multiple browser tabs or contexts that share the persisted Auth_Session.
2. THE Scraper SHALL bound the number of concurrent targets to a configurable concurrency limit so that the source is not overloaded.
3. WHILE collecting targets concurrently, THE Scraper SHALL pace requests to remain polite to the source.
4. IF the collection of one concurrent target fails after the Retry_Policy is exhausted, THEN THE Scraper SHALL record a collection error for that target and continue collecting the remaining concurrent targets.
