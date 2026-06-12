// Typed client for the local API server.
//
// Requirement 13.5: the SPA must communicate ONLY with the local API server.
// The FastAPI process serves this SPA as static assets, so the same origin that
// served the SPA *is* the local API server. We therefore default the base URL
// to the same-origin relative path "/api": every request resolves against the
// page's own origin (the local FastAPI bound to 127.0.0.1), and there is no way
// to address a non-local host. During `vite dev`, requests to "/api" are
// proxied to the local FastAPI server (see vite.config.ts), preserving the same
// guarantee in development.
//
// The base URL is deliberately a relative path (not an absolute http(s) URL).
// A relative "/api" can only ever hit the origin serving the SPA, which is the
// local server. The smoke test (task 15.6) asserts this invariant.

export const API_BASE_URL = "/api";

export class ApiError extends Error {
  readonly status: number;
  readonly body: unknown;

  constructor(status: number, message: string, body: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

type QueryValue = string | number | boolean | undefined | null;
type QueryParams = Record<string, QueryValue | QueryValue[]>;

function buildQuery(params?: QueryParams): string {
  if (!params) {
    return "";
  }
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) {
      continue;
    }
    if (Array.isArray(value)) {
      for (const item of value) {
        if (item !== undefined && item !== null) {
          search.append(key, String(item));
        }
      }
    } else {
      search.append(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

async function request<T>(
  method: string,
  path: string,
  options: { query?: QueryParams; body?: unknown } = {},
): Promise<T> {
  // `path` is always relative to API_BASE_URL ("/api"), so the resulting URL is
  // same-origin and can only reach the local API server (Requirement 13.5).
  const url = `${API_BASE_URL}${path}${buildQuery(options.query)}`;
  const init: RequestInit = {
    method,
    headers: { Accept: "application/json" },
  };
  if (options.body !== undefined) {
    init.headers = { ...init.headers, "Content-Type": "application/json" };
    init.body = JSON.stringify(options.body);
  }

  const response = await fetch(url, init);
  const text = await response.text();
  const data = text ? safeJsonParse(text) : null;

  if (!response.ok) {
    const detail =
      (data && typeof data === "object" && "detail" in data
        ? String((data as { detail: unknown }).detail)
        : response.statusText) || "Request failed";
    throw new ApiError(response.status, detail, data);
  }

  return data as T;
}

function safeJsonParse(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

import type {
  AIAnalysisResult,
  AIAnalyzeRequest,
  AppConfig,
  BulkDeal,
  CollectRequest,
  CollectResponse,
  CombinationFilters,
  CombinationResult,
  DealFilters,
  EnrichRequest,
  EnrichmentSummary,
  FundFilters,
  HealthResult,
  Holding,
  HoldingFilters,
  IndustryFocusResult,
  MutualFundHolding,
  RunStatus,
  SuccessRateResult,
} from "./types";

// --- Collection / run status (Requirements 13.1, 13.4) --------------------

export function collect(req: CollectRequest): Promise<CollectResponse> {
  return request<CollectResponse>("POST", "/collect", {
    body: {
      source: req.source,
      validation: req.validation ?? false,
      force: req.force ?? false,
    },
  });
}

export function getRunStatus(runId: string): Promise<RunStatus> {
  return request<RunStatus>("GET", `/runs/${encodeURIComponent(runId)}`);
}

// --- Data listing (Requirements 13.2, 14.3) -------------------------------

export function listHoldings(filters?: HoldingFilters): Promise<Holding[]> {
  return request<Holding[]>("GET", "/holdings", { query: filters });
}

export function listDeals(filters?: DealFilters): Promise<BulkDeal[]> {
  return request<BulkDeal[]>("GET", "/deals", { query: filters });
}

export function listFunds(filters?: FundFilters): Promise<MutualFundHolding[]> {
  return request<MutualFundHolding[]>("GET", "/funds", { query: filters });
}

// --- Enrichment (Requirement 8.1) -----------------------------------------

export function enrich(req: EnrichRequest = {}): Promise<EnrichmentSummary> {
  return request<EnrichmentSummary>("POST", "/enrich", {
    body: { stock_ids: req.stock_ids ?? [] },
  });
}

// --- Config (Requirements 5.4, 14.1) --------------------------------------

export function getConfig(): Promise<AppConfig> {
  return request<AppConfig>("GET", "/config");
}

export function putConfig(config: AppConfig): Promise<AppConfig> {
  return request<AppConfig>("PUT", "/config", { body: config });
}

// --- Analysis (Requirements 9.1, 10.1, 11.1, 13.3) ------------------------

export function industryFocus(period?: string): Promise<IndustryFocusResult> {
  return request<IndustryFocusResult>("GET", "/analysis/industry-focus", {
    query: { period },
  });
}

export function successRate(superstar: string): Promise<SuccessRateResult> {
  return request<SuccessRateResult>("GET", "/analysis/success-rate", {
    query: { superstar },
  });
}

export function combinations(
  filters: CombinationFilters,
): Promise<CombinationResult> {
  return request<CombinationResult>("GET", "/analysis/combinations", {
    query: {
      superstars: filters.superstars,
      min_common_picks: filters.min_common_picks,
    },
  });
}

// --- AI (Requirements 12.4, 12.5) -----------------------------------------

export function aiAnalyze(req: AIAnalyzeRequest): Promise<AIAnalysisResult> {
  return request<AIAnalysisResult>("POST", "/ai/analyze", {
    body: {
      prompt: req.prompt,
      context: req.context ?? {},
      analysis_type: req.analysis_type ?? null,
    },
  });
}

// --- Health (Requirement 15.3) --------------------------------------------

export function health(): Promise<HealthResult> {
  return request<HealthResult>("GET", "/health");
}

export const apiClient = {
  collect,
  getRunStatus,
  listHoldings,
  listDeals,
  listFunds,
  enrich,
  getConfig,
  putConfig,
  industryFocus,
  successRate,
  combinations,
  aiAnalyze,
  health,
};

export type ApiClient = typeof apiClient;
