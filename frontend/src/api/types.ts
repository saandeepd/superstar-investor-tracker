// Type definitions mirroring the local API server's JSON payloads
// (see src/tracker/api/schemas.py). These are the shapes the Web_UI exchanges
// with the local API server only (Requirement 13.5).

export type SourceName =
  | "INDIVIDUAL"
  | "INSTITUTIONAL"
  | "FII"
  | "BULK_BLOCK"
  | "MUTUAL_FUND"
  // The API also accepts human-friendly aliases (e.g. "individual", "funds").
  | string;

// --- Collection / run status ---------------------------------------------

export interface CollectRequest {
  source: SourceName;
  validation?: boolean;
  force?: boolean;
}

export interface CollectResponse {
  run_id: string;
  source: string;
  validation: boolean;
  force: boolean;
}

export interface TargetError {
  target: string;
  message: string;
}

export interface SourceResult {
  source: string;
  state: string;
  reason: string | null;
  targets_processed: number;
  targets_succeeded: number;
  targets_failed: number;
  records_upserted: number;
  errors: TargetError[];
  completed_at: string | null;
}

export interface RunStatus {
  run_id: string;
  state: string;
  is_running: boolean;
  validation: boolean;
  force: boolean;
  sources: string[];
  started_at: string | null;
  finished_at: string | null;
  total_records: number;
  total_errors: number;
  source_results: Record<string, SourceResult>;
}

// --- Data listing ----------------------------------------------------------

export interface Holding {
  id: number;
  source: string;
  entity: string;
  stock_id: string;
  reporting_period: string | null;
  extra_columns: Record<string, string | null>;
  scraped_at: string | null;
}

export interface BulkDeal {
  id: number;
  source: string;
  entity: string;
  stock_id: string;
  deal_type: string | null;
  quantity: number | null;
  price: number | null;
  deal_date: string | null;
  extra_columns: Record<string, string | null>;
  shareholding_overview: Record<string, unknown> | null;
}

export interface MutualFundHolding {
  id: number;
  fund_name: string;
  stock_id: string;
  holding_change: number | null;
  reporting_period: string | null;
  extra_columns: Record<string, string | null>;
}

export interface HoldingFilters {
  [key: string]: string | undefined;
  source?: string;
  entity?: string;
  stock_id?: string;
  reporting_period?: string;
}

export interface DealFilters {
  [key: string]: string | undefined;
  source?: string;
  entity?: string;
  stock_id?: string;
  deal_type?: string;
  deal_date?: string;
}

export interface FundFilters {
  [key: string]: string | undefined;
  fund_name?: string;
  stock_id?: string;
  reporting_period?: string;
}

// --- Enrichment ------------------------------------------------------------

export interface EnrichRequest {
  stock_ids?: string[];
}

export interface EnrichmentItemResult {
  stock_id: string;
  yahoo_symbol: string | null;
  status: string;
  message: string | null;
}

export interface EnrichmentSummary {
  total: number;
  enriched: number;
  no_data: number;
  errors: number;
  completed: number;
  details: EnrichmentItemResult[];
}

// --- Config ----------------------------------------------------------------

// The config document is intentionally open-ended (mirrors AppConfig.to_dict);
// the Settings view edits known sections (retry policy, validation subset,
// analysis parameters, AI provider).
export type AppConfig = Record<string, unknown>;

// --- Analysis --------------------------------------------------------------

export interface IndustryCount {
  industry: string;
  count: number;
}

export interface IndustryFocusResult {
  counts: IndustryCount[];
  total: number;
  reporting_period: string | null;
  message: string | null;
}

export interface SuccessRateResult {
  superstar: string;
  success_rate: number | null;
  evaluable_count: number;
  excluded_count: number;
  success_count: number;
  formula: {
    positive_return_threshold: number;
    holding_window_days: number;
  };
  message: string | null;
}

export interface CombinationEntry {
  superstars: string[];
  common_pick_count: number;
  evaluable_count: number;
  success_count: number;
  success_rate: number | null;
}

export interface CombinationResult {
  combinations: CombinationEntry[];
  formula: {
    min_common_picks: number | null;
    positive_return_threshold: number;
    holding_window_days: number;
  };
  message: string | null;
}

export interface CombinationFilters {
  superstars: string[];
  min_common_picks?: number;
}

// --- AI --------------------------------------------------------------------

export interface AIAnalyzeRequest {
  prompt: string;
  context?: Record<string, unknown>;
  analysis_type?: string;
}

export interface AIAnalysisResult {
  ok: boolean;
  content: string;
  message: string | null;
}

// --- Health ----------------------------------------------------------------

export interface ToolCheck {
  name: string;
  available: boolean;
  message: string;
  setup_reference: string | null;
}

export interface HealthResult {
  status: string;
  checks: ToolCheck[];
  missing_tools: string[];
  setup_references: string[];
}
