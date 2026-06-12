# Requirements Document

## Introduction

The Superstar Investor Tracker is a full-stack, local-first application that collects, stores, enriches, and analyzes Indian stock market investment data published by "superstar" investors and institutions. The primary data source is Trendlyne, which publishes holdings for individual investors, institutional investors, and Foreign Institutional Investors (FII), as well as bulk and block deals and mutual fund holdings. The application supplements this data with additional stock information retrieved from Yahoo Finance.

The system enables a non-expert user to answer analytical questions such as which industries are receiving investor focus, what the historical success rate of an investor's stock picks is, and which combinations of investors produce picks with higher success rates. The system runs predominantly on the user's laptop, minimizes redundant data collection by respecting each source's publication cadence, tolerates source tables that add or change columns over time, and exposes an extension point for future pluggable AI analysis providers.

This document defines the requirements for the system. Implementation details (specific libraries, schema design, algorithms) are intentionally deferred to the design phase.

## Glossary

- **Tracker_System**: The complete full-stack application, comprising the backend services, the data store, and the web user interface.
- **Web_UI**: The local browser-based user interface through which the user triggers collection, views data, and requests analyses.
- **API_Server**: The backend service that exposes operations to the Web_UI and coordinates the other components.
- **Scraper**: The component that navigates source websites and extracts structured investment data.
- **Collection_Scheduler**: The component that determines whether a given data source requires fresh collection based on its publication cadence and the timestamp of previously collected data.
- **Retry_Handler**: The component that re-attempts failed network or scraping operations according to a defined retry policy.
- **Data_Store**: The local persistent database where collected, enriched, and derived data is stored.
- **Schema_Manager**: The component that maps source table columns to the Data_Store and accommodates new or changed columns without data loss.
- **Enrichment_Service**: The component that retrieves supplementary stock information from Yahoo Finance.
- **Analysis_Engine**: The component that computes analytical results such as industry focus, investor success rate, and investor-combination success rate.
- **AI_Adapter**: The pluggable interface through which an external AI provider can be invoked to analyze stocks or produce recommendations.
- **Superstar**: An individual investor, institutional investor, or FII listed on Trendlyne whose portfolio holdings are tracked.
- **Holding_Record**: A single row representing a Superstar's position in a specific stock for a specific reporting period.
- **Bulk_Deal_Record**: A single row representing a bulk or block deal reported by NSE or BSE.
- **Mutual_Fund_Record**: A single row representing a mutual fund's holding change for a reporting month.
- **Reporting_Period**: The calendar period (quarter or month) to which a Holding_Record or Mutual_Fund_Record applies.
- **Publication_Cadence**: The schedule on which a source publishes updated data (quarterly plus 11 days for superstar holdings, monthly plus 11 days for mutual fund holdings, end-of-day for bulk and block deals).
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
4. WHEN the Scraper extracts a Holding_Record, THE Scraper SHALL include the Superstar name, the stock identifier, and the Reporting_Period in the Holding_Record.
5. WHERE the user has configured a limited subset of superstars for validation, THE Scraper SHALL collect holdings only for the superstars in that subset.
6. IF a superstar profile page cannot be reached after the Retry_Policy is exhausted, THEN THE Scraper SHALL record a collection error for that superstar and continue with the remaining superstars regardless of the number or type of preceding collection errors.

### Requirement 2: Collect Bulk And Block Deals

**User Story:** As an investor-researcher, I want the system to collect the latest bulk and block deals from NSE and BSE, so that I can observe recent large transactions by tracked entities.

#### Acceptance Criteria

1. WHEN the user initiates a Collection_Run for bulk and block deals, THE Scraper SHALL extract one Bulk_Deal_Record per reported deal from the Trendlyne bulk and block deals source.
2. WHEN the Scraper extracts a Bulk_Deal_Record, THE Scraper SHALL include the stock identifier, the transacting entity name, the deal type, the quantity, the price, and the deal date in the Bulk_Deal_Record.
3. WHERE shareholding-overview data is available on the bulk and block deals source, THE Scraper SHALL associate the shareholding-overview data with the corresponding Bulk_Deal_Record.

### Requirement 3: Collect Mutual Fund Holdings

**User Story:** As an investor-researcher, I want the system to collect mutual fund holding changes across selected fund categories, so that I can track monthly shifts in fund positions.

#### Acceptance Criteria

1. WHEN the user initiates a Collection_Run for mutual funds, THE Scraper SHALL navigate to each mutual fund in the configured category and plan selection and extract one Mutual_Fund_Record per holding change.
2. WHEN the Scraper extracts a Mutual_Fund_Record, THE Scraper SHALL include the fund name, the stock identifier, the holding-change value, and the Reporting_Period in the Mutual_Fund_Record.
3. WHERE the user has configured a limited subset of mutual funds for validation, THE Scraper SHALL collect holdings only for the mutual funds in that subset.

### Requirement 4: Respect Publication Cadence To Avoid Redundant Collection

**User Story:** As a user with limited bandwidth and time, I want the system to skip re-collecting data that has not been updated at the source, so that collection runs are efficient.

#### Acceptance Criteria

1. WHEN a Collection_Run is initiated for a source, THE Collection_Scheduler SHALL compare the timestamp of the most recently stored data for that source against the source Publication_Cadence.
2. IF the most recently stored data for a source is current relative to its Publication_Cadence, THEN THE Collection_Scheduler SHALL skip collection for that source and report that the data is up to date, including when a forced refresh has been requested.
3. WHERE the user requests a forced refresh AND the stored data for a source is not current relative to its Publication_Cadence, THE Collection_Scheduler SHALL collect that source.
4. WHEN a Collection_Run completes for a source, THE Data_Store SHALL record the completion timestamp for that source.

### Requirement 5: Retry Failed Operations

**User Story:** As a user collecting data over an unreliable network, I want failed network and scraping operations to be retried automatically, so that transient failures do not abort the collection.

#### Acceptance Criteria

1. IF a network or scraping operation fails, THEN THE Retry_Handler SHALL re-attempt the operation according to the configured Retry_Policy.
2. WHILE the number of attempts for an operation is below the Retry_Policy maximum, THE Retry_Handler SHALL wait the configured interval before each re-attempt.
3. IF an operation fails after the Retry_Policy maximum attempts is reached, THEN THE Retry_Handler SHALL report a terminal failure for that operation.
4. THE Retry_Handler SHALL allow the maximum attempt count and the wait interval to be configured by the user.

### Requirement 6: Persist Data Locally With Deduplication

**User Story:** As a local-first user, I want collected data stored on my own machine without duplicate records, so that I retain my data and avoid redundant storage.

#### Acceptance Criteria

1. WHEN the Scraper produces a Holding_Record, a Bulk_Deal_Record, or a Mutual_Fund_Record, THE Data_Store SHALL persist the record on the local machine.
2. IF a record being persisted matches an existing record on its source, entity, stock identifier, and Reporting_Period, THEN THE Data_Store SHALL update the existing record rather than create a duplicate.
3. THE Data_Store SHALL retain previously collected records across Collection_Runs.
4. IF historical data retention cannot be guaranteed, THEN THE Tracker_System SHALL allow collection and analysis operations to continue and SHALL report the retention failure to the user.

### Requirement 7: Accommodate Dynamic Source Columns

**User Story:** As a user whose data sources evolve, I want the system to handle new or changed columns from source tables, so that collection does not break when a source adds a column.

#### Acceptance Criteria

1. WHEN the Scraper extracts a record containing a column not previously seen for that source, THE Schema_Manager SHALL store the new column value without discarding it.
2. IF a previously seen column is absent from a newly extracted record, THEN THE Schema_Manager SHALL persist the record with a missing-value marker for the absent column, regardless of which column is absent.
3. THE Schema_Manager SHALL preserve the source column name associated with each stored column value.

### Requirement 8: Enrich Stocks With Yahoo Finance Data

**User Story:** As an investor-researcher, I want supplementary stock information from Yahoo Finance, so that I have additional context beyond Trendlyne data for analysis.

#### Acceptance Criteria

1. WHEN the user requests enrichment for a stock, THE Enrichment_Service SHALL retrieve supplementary stock information for that stock from Yahoo Finance and associate it with the stock in the Data_Store.
2. IF a Yahoo Finance request fails after the Retry_Policy is exhausted, THEN THE Enrichment_Service SHALL record an enrichment error for that stock and continue with the remaining stocks.
3. WHERE Yahoo Finance returns no data for a stock identifier, THE Enrichment_Service SHALL record that the stock has no available enrichment data, treat the enrichment as completed, and continue processing the remaining stocks.

### Requirement 9: Analyze Industry Focus

**User Story:** As an investor-researcher, I want to see which industries tracked investors are focusing on, so that I can identify sector trends.

#### Acceptance Criteria

1. WHEN the user requests an industry-focus analysis, THE Analysis_Engine SHALL aggregate Holding_Records by industry and return the count of holdings per industry.
2. WHERE the user specifies a Reporting_Period filter, THE Analysis_Engine SHALL restrict the industry-focus analysis to records within that Reporting_Period.
3. IF no Holding_Records satisfy the requested analysis filters, THEN THE Analysis_Engine SHALL return an empty result with an explanatory message.

### Requirement 10: Analyze Investor Success Rate

**User Story:** As a non-expert investor-researcher, I want the system to compute an investor's stock-pick success rate, so that I can judge an investor's track record without doing the math myself.

#### Acceptance Criteria

1. THE Analysis_Engine SHALL define Success_Rate as the percentage of a Superstar's picks that met the configured positive-return criterion over the configured holding window.
2. WHEN the user requests a success-rate analysis for a Superstar, THE Analysis_Engine SHALL compute the Success_Rate using the Superstar Holding_Records and the enriched stock price information.
3. IF the enriched price information required to evaluate a pick is unavailable, THEN THE Analysis_Engine SHALL exclude that pick from the Success_Rate computation and report the count of excluded picks.
4. THE Analysis_Engine SHALL present the configured positive-return criterion and holding window alongside each Success_Rate result.

### Requirement 11: Analyze Investor Combinations

**User Story:** As an investor-researcher, I want to find combinations of investors whose shared picks have a higher success rate, so that I can identify high-conviction overlaps.

#### Acceptance Criteria

1. WHEN the user requests a combination analysis, THE Analysis_Engine SHALL identify stocks held in common by each evaluated combination of Superstars and compute the Success_Rate of those common picks.
2. WHEN the combination analysis completes, THE Analysis_Engine SHALL rank the evaluated combinations by Success_Rate in descending order.
3. WHERE the user specifies a minimum number of common picks, THE Analysis_Engine SHALL exclude combinations whose count of common picks is below that minimum.

### Requirement 12: Support Pluggable AI Analysis

**User Story:** As a user with limited AI API access today, I want the system to support pluggable AI providers, so that I can add AI-driven stock analysis and recommendations in the future without redesigning the system.

#### Acceptance Criteria

1. THE Tracker_System SHALL expose an AI_Adapter interface through which an external AI provider can receive stock data and return analysis or recommendations.
2. WHERE no AI provider is configured, THE Tracker_System SHALL provide all non-AI functionality without error.
3. WHERE a configured AI provider is failing, THE Tracker_System SHALL keep all non-AI functionality available.
4. WHEN an AI provider is configured and the user requests an AI analysis, THE AI_Adapter SHALL pass the relevant stock data to the configured provider and return the provider result to the user.
5. IF a configured AI provider request fails after the Retry_Policy is exhausted, THEN THE AI_Adapter SHALL report the failure and leave existing stored data unchanged.

### Requirement 13: Provide A Full-Stack Local Interface

**User Story:** As a user, I want a local web interface to control collection and view analyses, so that I can operate the system without using the command line for routine tasks.

#### Acceptance Criteria

1. THE Web_UI SHALL allow the user to initiate a Collection_Run for any supported source.
2. THE Web_UI SHALL display collected Holding_Records, Bulk_Deal_Records, and Mutual_Fund_Records.
3. THE Web_UI SHALL allow the user to request industry-focus, success-rate, and combination analyses and SHALL display the results.
4. WHILE a Collection_Run is in progress, THE Web_UI SHALL display the actual collection run status reported by the API_Server.
5. WHEN the API_Server is running on the local machine, THE Web_UI SHALL communicate only with the local API_Server.

### Requirement 14: Validate With A Limited Investor Subset

**User Story:** As a cautious user, I want to validate the system against a few investors first, so that I can confirm correctness before collecting at full scale.

#### Acceptance Criteria

1. THE Tracker_System SHALL allow the user to configure a validation subset of superstars and mutual funds.
2. WHEN a Collection_Run is initiated in validation mode, THE Scraper SHALL collect data only for the configured validation subset.
3. WHEN a validation Collection_Run completes, THE Web_UI SHALL display the collected records so the user can confirm correctness.
4. IF the collected records cannot be displayed, THEN THE Tracker_System SHALL allow the validation Collection_Run to complete and SHALL report the display failure to the user.

### Requirement 15: Portability And Run Instructions

**User Story:** As a user who runs the system on different machines, I want the system to be portable with clear setup instructions, so that I can run it on Ubuntu and CentOS.

#### Acceptance Criteria

1. THE Tracker_System SHALL provide written setup and run instructions for Ubuntu and for CentOS.
2. THE Tracker_System SHALL provide written instructions for installing the local tooling required for advanced data collection.
3. WHERE a required local tool is not installed, THE Tracker_System SHALL report the missing tool and reference the corresponding setup instruction.
