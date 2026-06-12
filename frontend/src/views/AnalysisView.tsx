import { useCallback, useState } from "react";

import { apiClient, ApiError } from "../api/client";
import type {
  CombinationResult,
  IndustryFocusResult,
  SuccessRateResult,
} from "../api/types";

// The Analysis view runs the three analyses exposed by the local API server and
// displays each result alongside the formula/definition and the parameters used
// (Requirements 13.3, 10.4). The design's "explicit, transparent analytics"
// goal requires every formula to be surfaced in the UI next to its results, so
// each analysis block renders a short definition plus the parameter values the
// server reported back.

type AnalysisTab = "industry" | "success" | "combinations";

interface TabOption {
  key: AnalysisTab;
  label: string;
}

const TAB_OPTIONS: TabOption[] = [
  { key: "industry", label: "Industry focus" },
  { key: "success", label: "Success rate" },
  { key: "combinations", label: "Combinations" },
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

// Render a number that may be null (e.g. an undefined success rate) clearly.
function rate(value: number | null): string {
  return value === null ? "—" : `${value.toFixed(1)}%`;
}

export function AnalysisView() {
  const [tab, setTab] = useState<AnalysisTab>("industry");

  return (
    <section aria-labelledby="analysis-heading" className="view">
      <h2 id="analysis-heading">Analysis</h2>
      <p>
        Run industry-focus, success-rate, and combination analyses. Each result
        is shown together with the formula and the parameters used.
      </p>

      <div
        className="data-tabs"
        role="tablist"
        aria-label="Analysis type"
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

      <div className="analysis-body">
        {tab === "industry" ? (
          <IndustryFocusPanel />
        ) : tab === "success" ? (
          <SuccessRatePanel />
        ) : (
          <CombinationsPanel />
        )}
      </div>
    </section>
  );
}

// Reusable block that explains a formula/definition. Surfacing the definition
// alongside results satisfies Requirement 13.3 (and 10.4 for success rate).
function FormulaNote({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="formula-note">
      <h4>{title}</h4>
      {children}
    </div>
  );
}

// Compact key/value list used to show the parameters a result was computed with.
function ParamList({ params }: { params: Array<[string, string]> }) {
  return (
    <dl className="param-list">
      {params.map(([key, value]) => (
        <div key={key}>
          <dt>{key}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

// --- Industry focus -------------------------------------------------------

function IndustryFocusPanel() {
  const [period, setPeriod] = useState("");
  const [result, setResult] = useState<IndustryFocusResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const trimmed = period.trim();
      setResult(await apiClient.industryFocus(trimmed || undefined));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [period]);

  return (
    <div className="analysis-panel">
      <FormulaNote title="Industry focus">
        <p>
          Counts the stored holdings per industry. Holdings with an unknown
          industry are grouped under <code>Unknown</code>. The per-industry
          counts always sum to the total number of holdings that pass the
          optional reporting-period filter.
        </p>
      </FormulaNote>

      <form
        className="analysis-form"
        onSubmit={(event) => {
          event.preventDefault();
          void run();
        }}
      >
        <label className="field">
          <span>Reporting period (optional)</span>
          <input
            type="text"
            value={period}
            placeholder="e.g. Mar 2024"
            onChange={(event) => setPeriod(event.target.value)}
            disabled={loading}
          />
        </label>
        <button type="submit" disabled={loading}>
          {loading ? "Running…" : "Run industry focus"}
        </button>
      </form>

      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      {result && (
        <div className="analysis-result">
          <ParamList
            params={[
              [
                "reporting_period",
                result.reporting_period ?? "(all periods)",
              ],
              ["total", String(result.total)],
            ]}
          />
          {result.counts.length === 0 ? (
            <p className="data-status">
              {result.message ?? "No holdings match the selected filter."}
            </p>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Industry</th>
                  <th scope="col">Count</th>
                </tr>
              </thead>
              <tbody>
                {result.counts.map((entry) => (
                  <tr key={entry.industry}>
                    <td>{entry.industry}</td>
                    <td>{entry.count}</td>
                  </tr>
                ))}
                <tr className="total-row">
                  <td>Total</td>
                  <td>{result.total}</td>
                </tr>
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}

// --- Success rate ---------------------------------------------------------

function SuccessRatePanel() {
  const [superstar, setSuperstar] = useState("");
  const [result, setResult] = useState<SuccessRateResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = useCallback(async () => {
    const name = superstar.trim();
    if (!name) {
      setError("Enter a superstar name to evaluate.");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      setResult(await apiClient.successRate(name));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [superstar]);

  return (
    <div className="analysis-panel">
      <FormulaNote title="Investor success rate">
        <p>
          A pick succeeds when its return over the holding window meets the
          positive-return threshold. The success rate is:
        </p>
        <pre className="formula">
          success_rate = 100 × successes / evaluable
        </pre>
        <p>
          Picks missing the required price data are excluded and counted
          separately. The rate is undefined when there are no evaluable picks.
        </p>
      </FormulaNote>

      <form
        className="analysis-form"
        onSubmit={(event) => {
          event.preventDefault();
          void run();
        }}
      >
        <label className="field">
          <span>Superstar name</span>
          <input
            type="text"
            value={superstar}
            placeholder="e.g. Rakesh Jhunjhunwala"
            onChange={(event) => setSuperstar(event.target.value)}
            disabled={loading}
          />
        </label>
        <button type="submit" disabled={loading}>
          {loading ? "Running…" : "Run success rate"}
        </button>
      </form>

      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      {result && (
        <div className="analysis-result">
          <dl className="run-totals">
            <div>
              <dt>Success rate</dt>
              <dd>{rate(result.success_rate)}</dd>
            </div>
            <div>
              <dt>Evaluable picks</dt>
              <dd>{result.evaluable_count}</dd>
            </div>
            <div>
              <dt>Successes</dt>
              <dd>{result.success_count}</dd>
            </div>
            <div>
              <dt>Excluded (no price data)</dt>
              <dd>{result.excluded_count}</dd>
            </div>
          </dl>

          {result.message && <p className="data-status">{result.message}</p>}

          <h5 className="params-heading">Parameters used</h5>
          <ParamList
            params={[
              ["superstar", result.superstar],
              [
                "positive_return_threshold",
                String(result.formula.positive_return_threshold),
              ],
              [
                "holding_window_days",
                String(result.formula.holding_window_days),
              ],
            ]}
          />
        </div>
      )}
    </div>
  );
}

// --- Combinations ---------------------------------------------------------

function CombinationsPanel() {
  const [names, setNames] = useState("");
  const [minCommon, setMinCommon] = useState("");
  const [result, setResult] = useState<CombinationResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = useCallback(async () => {
    // Accept newline- or comma-separated superstar names.
    const superstars = names
      .split(/[\n,]/)
      .map((value) => value.trim())
      .filter((value) => value.length > 0);

    if (superstars.length < 2) {
      setError("Enter at least two superstar names (one per line or comma-separated).");
      return;
    }

    let parsedMin: number | undefined;
    const trimmedMin = minCommon.trim();
    if (trimmedMin) {
      const value = Number(trimmedMin);
      if (!Number.isInteger(value) || value < 0) {
        setError("Minimum common picks must be a non-negative whole number.");
        return;
      }
      parsedMin = value;
    }

    setLoading(true);
    setError(null);
    try {
      setResult(
        await apiClient.combinations({
          superstars,
          min_common_picks: parsedMin,
        }),
      );
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [names, minCommon]);

  return (
    <div className="analysis-panel">
      <FormulaNote title="Combination success rate">
        <p>
          The common picks of a combination are the stocks held by every member
          (set intersection of their portfolios). Each common pick is evaluated
          once with the same success criterion as the success-rate analysis, and
          combinations are ranked by success rate, highest first. Combinations
          with fewer common picks than the minimum are excluded.
        </p>
      </FormulaNote>

      <form
        className="analysis-form"
        onSubmit={(event) => {
          event.preventDefault();
          void run();
        }}
      >
        <label className="field">
          <span>Superstars (one per line or comma-separated)</span>
          <textarea
            value={names}
            rows={3}
            placeholder={"Rakesh Jhunjhunwala\nRadhakishan Damani"}
            onChange={(event) => setNames(event.target.value)}
            disabled={loading}
          />
        </label>
        <label className="field">
          <span>Minimum common picks (optional)</span>
          <input
            type="number"
            min={0}
            step={1}
            value={minCommon}
            placeholder="e.g. 2"
            onChange={(event) => setMinCommon(event.target.value)}
            disabled={loading}
          />
        </label>
        <button type="submit" disabled={loading}>
          {loading ? "Running…" : "Run combinations"}
        </button>
      </form>

      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      {result && (
        <div className="analysis-result">
          <h5 className="params-heading">Parameters used</h5>
          <ParamList
            params={[
              [
                "min_common_picks",
                result.formula.min_common_picks === null
                  ? "(none)"
                  : String(result.formula.min_common_picks),
              ],
              [
                "positive_return_threshold",
                String(result.formula.positive_return_threshold),
              ],
              [
                "holding_window_days",
                String(result.formula.holding_window_days),
              ],
            ]}
          />

          {result.combinations.length === 0 ? (
            <p className="data-status">
              {result.message ?? "No combinations match the selected filter."}
            </p>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">#</th>
                  <th scope="col">Superstars</th>
                  <th scope="col">Common picks</th>
                  <th scope="col">Evaluable</th>
                  <th scope="col">Successes</th>
                  <th scope="col">Success rate</th>
                </tr>
              </thead>
              <tbody>
                {result.combinations.map((entry, index) => (
                  <tr key={entry.superstars.join("|")}>
                    <td>{index + 1}</td>
                    <td>{entry.superstars.join(", ")}</td>
                    <td>{entry.common_pick_count}</td>
                    <td>{entry.evaluable_count}</td>
                    <td>{entry.success_count}</td>
                    <td>{rate(entry.success_rate)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}
