import { useCallback, useEffect, useState } from "react";

import { apiClient, ApiError } from "../api/client";
import type { CollectResponse, RunStatus, SourceResult } from "../api/types";

// The selectable sources. The values are the human-friendly aliases the API
// accepts (see parse_source / _SOURCE_ALIASES in the API server); each maps to
// a canonical SourceType server-side. Requirement 13.1 requires the user to be
// able to initiate a Collection_Run for any supported source.
interface SourceOption {
  value: string;
  label: string;
}

const SOURCE_OPTIONS: SourceOption[] = [
  { value: "individual", label: "Individual superstars" },
  { value: "institutional", label: "Institutional superstars" },
  { value: "fii", label: "FII superstars" },
  { value: "bulk_block", label: "Bulk / block deals" },
  { value: "mutual_fund", label: "Mutual funds" },
];

// How often we poll the run status while a run is in progress (Requirement
// 13.4 / 14.3: the UI shows the actual status reported by the API_Server).
const POLL_INTERVAL_MS = 1500;

// The run reaches this terminal state when the orchestrator is done; polling
// stops once it is observed (RunState.COMPLETED on the server).
const TERMINAL_STATE = "COMPLETED";

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return `${err.message} (HTTP ${err.status})`;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return String(err);
}

export function CollectionView() {
  const [source, setSource] = useState<string>(SOURCE_OPTIONS[0].value);
  const [validation, setValidation] = useState(false);
  const [force, setForce] = useState(false);

  const [runId, setRunId] = useState<string | null>(null);
  const [lastRequest, setLastRequest] = useState<CollectResponse | null>(null);
  const [status, setStatus] = useState<RunStatus | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Whether the run is still in progress. Derived from the actual status so the
  // UI never claims a run finished before the API_Server reports it.
  const isRunning = status ? status.state !== TERMINAL_STATE : runId !== null;

  // Poll the actual run status while a run is active. We resolve the status
  // straight from the API_Server and stop once it reports the terminal state.
  useEffect(() => {
    if (!runId) {
      return;
    }

    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const poll = async () => {
      try {
        const next = await apiClient.getRunStatus(runId);
        if (cancelled) {
          return;
        }
        setStatus(next);
        setError(null);
        if (next.state !== TERMINAL_STATE) {
          timer = setTimeout(poll, POLL_INTERVAL_MS);
        }
      } catch (err) {
        if (cancelled) {
          return;
        }
        setError(errorMessage(err));
        // Keep trying: a transient read failure should not strand the poller
        // while the run is still in progress.
        timer = setTimeout(poll, POLL_INTERVAL_MS);
      }
    };

    poll();

    return () => {
      cancelled = true;
      if (timer) {
        clearTimeout(timer);
      }
    };
  }, [runId]);

  const startRun = useCallback(async () => {
    setStarting(true);
    setError(null);
    setStatus(null);
    setRunId(null);
    try {
      const response = await apiClient.collect({ source, validation, force });
      setLastRequest(response);
      setRunId(response.run_id);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setStarting(false);
    }
  }, [source, validation, force]);

  return (
    <section aria-labelledby="collection-heading" className="view">
      <h2 id="collection-heading">Collection</h2>
      <p>
        Trigger a collection run for a source and watch the live status reported
        by the local API server.
      </p>

      <form
        className="collection-form"
        onSubmit={(event) => {
          event.preventDefault();
          void startRun();
        }}
      >
        <label className="field">
          <span>Source</span>
          <select
            value={source}
            onChange={(event) => setSource(event.target.value)}
            disabled={starting || isRunning}
          >
            {SOURCE_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>

        <label className="toggle">
          <input
            type="checkbox"
            checked={validation}
            onChange={(event) => setValidation(event.target.checked)}
            disabled={starting || isRunning}
          />
          <span>Validation subset only</span>
        </label>

        <label className="toggle">
          <input
            type="checkbox"
            checked={force}
            onChange={(event) => setForce(event.target.checked)}
            disabled={starting || isRunning}
          />
          <span>Force refresh</span>
        </label>

        <button type="submit" disabled={starting || isRunning}>
          {starting ? "Starting…" : isRunning ? "Run in progress…" : "Start collection"}
        </button>
      </form>

      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      {lastRequest && (
        <p className="run-meta">
          Run <code>{lastRequest.run_id}</code> for{" "}
          <strong>{lastRequest.source}</strong>
          {lastRequest.validation ? " · validation" : ""}
          {lastRequest.force ? " · force" : ""}
        </p>
      )}

      {status && <RunStatusPanel status={status} />}
    </section>
  );
}

function RunStatusPanel({ status }: { status: RunStatus }) {
  const sourceResults = Object.values(status.source_results);
  return (
    <div className="run-status" aria-live="polite">
      <h3>
        Run status: <span className={`state state-${status.state.toLowerCase()}`}>{status.state}</span>
        {status.is_running ? " (running)" : ""}
      </h3>
      <dl className="run-totals">
        <div>
          <dt>Records upserted</dt>
          <dd>{status.total_records}</dd>
        </div>
        <div>
          <dt>Errors</dt>
          <dd>{status.total_errors}</dd>
        </div>
        <div>
          <dt>Started</dt>
          <dd>{status.started_at ?? "—"}</dd>
        </div>
        <div>
          <dt>Finished</dt>
          <dd>{status.finished_at ?? "—"}</dd>
        </div>
      </dl>

      {sourceResults.length === 0 ? (
        <p>No per-source results reported yet.</p>
      ) : (
        <table className="source-results">
          <thead>
            <tr>
              <th scope="col">Source</th>
              <th scope="col">State</th>
              <th scope="col">Processed</th>
              <th scope="col">Succeeded</th>
              <th scope="col">Failed</th>
              <th scope="col">Upserted</th>
            </tr>
          </thead>
          <tbody>
            {sourceResults.map((result) => (
              <SourceResultRow key={result.source} result={result} />
            ))}
          </tbody>
        </table>
      )}

      {sourceResults.map((result) =>
        result.reason ? (
          <p key={`${result.source}-reason`} className="source-reason">
            <strong>{result.source}:</strong> {result.reason}
          </p>
        ) : null,
      )}

      {sourceResults.some((result) => result.errors.length > 0) && (
        <div className="source-errors">
          <h4>Errors</h4>
          <ul>
            {sourceResults.flatMap((result) =>
              result.errors.map((err, index) => (
                <li key={`${result.source}-${err.target}-${index}`}>
                  <strong>
                    {result.source} / {err.target}:
                  </strong>{" "}
                  {err.message}
                </li>
              )),
            )}
          </ul>
        </div>
      )}
    </div>
  );
}

function SourceResultRow({ result }: { result: SourceResult }) {
  return (
    <tr>
      <td>{result.source}</td>
      <td>
        <span className={`state state-${result.state.toLowerCase()}`}>
          {result.state}
        </span>
      </td>
      <td>{result.targets_processed}</td>
      <td>{result.targets_succeeded}</td>
      <td>{result.targets_failed}</td>
      <td>{result.records_upserted}</td>
    </tr>
  );
}
