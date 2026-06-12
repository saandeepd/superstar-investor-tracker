import { useCallback, useEffect, useState } from "react";

import { apiClient, ApiError } from "../api/client";
import type { BulkDeal, Holding, MutualFundHolding } from "../api/types";

// The Data view displays the stored Holding_Records, Bulk_Deal_Records, and
// Mutual_Fund_Records in tables (Requirements 13.2, 14.3). The user switches
// between the three record types with tabs, and each table surfaces the key
// columns plus any extra source columns (Requirement 7 flexible columns).

type RecordTab = "holdings" | "deals" | "funds";

interface TabOption {
  key: RecordTab;
  label: string;
}

const TAB_OPTIONS: TabOption[] = [
  { key: "holdings", label: "Holdings" },
  { key: "deals", label: "Bulk / block deals" },
  { key: "funds", label: "Mutual funds" },
];

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return `${err.message} (HTTP ${err.status})`;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return String(err);
}

// Render a value that may be null/undefined as an em dash so empty cells read
// clearly. Numbers are shown as-is; null reporting periods etc. become "—".
function cell(value: unknown): string {
  if (value === null || value === undefined || value === "") {
    return "—";
  }
  return String(value);
}

// Flatten an extra_columns map into a compact, readable summary string. Returns
// "—" when there are no extra columns so the column reads consistently.
function extraColumnsSummary(extra: Record<string, string | null>): string {
  const entries = Object.entries(extra ?? {});
  if (entries.length === 0) {
    return "—";
  }
  return entries
    .map(([key, value]) => `${key}: ${value === null ? "—" : value}`)
    .join(" · ");
}

export function DataView() {
  const [tab, setTab] = useState<RecordTab>("holdings");

  const [holdings, setHoldings] = useState<Holding[]>([]);
  const [deals, setDeals] = useState<BulkDeal[]>([]);
  const [funds, setFunds] = useState<MutualFundHolding[]>([]);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Fetch the records for the active tab. We refetch when the tab changes and
  // whenever the user triggers a refresh, always reflecting the data stored by
  // the local API server (Requirements 13.2, 14.3).
  const load = useCallback(async (which: RecordTab) => {
    setLoading(true);
    setError(null);
    try {
      if (which === "holdings") {
        setHoldings(await apiClient.listHoldings());
      } else if (which === "deals") {
        setDeals(await apiClient.listDeals());
      } else {
        setFunds(await apiClient.listFunds());
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(tab);
  }, [tab, load]);

  return (
    <section aria-labelledby="data-heading" className="view">
      <h2 id="data-heading">Data</h2>
      <p>
        Browse the stored holdings, bulk/block deals, and mutual fund records
        collected by the local API server.
      </p>

      <div className="data-toolbar">
        <div
          className="data-tabs"
          role="tablist"
          aria-label="Record type"
        >
          {TAB_OPTIONS.map((option) => (
            <button
              key={option.key}
              type="button"
              role="tab"
              aria-selected={option.key === tab}
              className={option.key === tab ? "data-tab active" : "data-tab"}
              onClick={() => setTab(option.key)}
            >
              {option.label}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="refresh-button"
          onClick={() => void load(tab)}
          disabled={loading}
        >
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>

      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      {loading ? (
        <p className="data-status">Loading…</p>
      ) : tab === "holdings" ? (
        <HoldingsTable rows={holdings} />
      ) : tab === "deals" ? (
        <DealsTable rows={deals} />
      ) : (
        <FundsTable rows={funds} />
      )}
    </section>
  );
}

function EmptyState({ label }: { label: string }) {
  return <p className="data-status">No {label} stored yet.</p>;
}

function HoldingsTable({ rows }: { rows: Holding[] }) {
  if (rows.length === 0) {
    return <EmptyState label="holdings" />;
  }
  return (
    <table className="data-table">
      <thead>
        <tr>
          <th scope="col">Source</th>
          <th scope="col">Entity</th>
          <th scope="col">Stock</th>
          <th scope="col">Reporting period</th>
          <th scope="col">Other columns</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.id}>
            <td>{cell(row.source)}</td>
            <td>{cell(row.entity)}</td>
            <td>{cell(row.stock_id)}</td>
            <td>{cell(row.reporting_period)}</td>
            <td className="extra-columns">{extraColumnsSummary(row.extra_columns)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function DealsTable({ rows }: { rows: BulkDeal[] }) {
  if (rows.length === 0) {
    return <EmptyState label="deals" />;
  }
  return (
    <table className="data-table">
      <thead>
        <tr>
          <th scope="col">Entity</th>
          <th scope="col">Stock</th>
          <th scope="col">Deal type</th>
          <th scope="col">Quantity</th>
          <th scope="col">Price</th>
          <th scope="col">Deal date</th>
          <th scope="col">Other columns</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.id}>
            <td>{cell(row.entity)}</td>
            <td>{cell(row.stock_id)}</td>
            <td>{cell(row.deal_type)}</td>
            <td>{cell(row.quantity)}</td>
            <td>{cell(row.price)}</td>
            <td>{cell(row.deal_date)}</td>
            <td className="extra-columns">{extraColumnsSummary(row.extra_columns)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function FundsTable({ rows }: { rows: MutualFundHolding[] }) {
  if (rows.length === 0) {
    return <EmptyState label="mutual fund records" />;
  }
  return (
    <table className="data-table">
      <thead>
        <tr>
          <th scope="col">Fund name</th>
          <th scope="col">Stock</th>
          <th scope="col">Holding change</th>
          <th scope="col">Reporting period</th>
          <th scope="col">Other columns</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.id}>
            <td>{cell(row.fund_name)}</td>
            <td>{cell(row.stock_id)}</td>
            <td>{cell(row.holding_change)}</td>
            <td>{cell(row.reporting_period)}</td>
            <td className="extra-columns">{extraColumnsSummary(row.extra_columns)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
