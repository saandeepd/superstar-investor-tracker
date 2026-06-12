import { useCallback, useEffect, useState } from "react";

import { apiClient, ApiError } from "../api/client";
import type { AppConfig } from "../api/types";

// The Settings view edits the tunable configuration the rest of the system
// reads from a single config document (Requirements 5.4, 14.1, 12.1). It loads
// the current config via GET /api/config on mount, lets the user edit the four
// sections the task calls out, and persists the result via PUT /api/config,
// reflecting the persisted document the server returns.
//
// The config document is intentionally open-ended (AppConfig = Record<string,
// unknown>): the API merges a partial document over documented defaults, and
// any section we omit would be reset to its default. We therefore keep the full
// loaded document around and only overlay the sections this view edits
// (retry_policy, validation, analysis, ai), preserving everything else such as
// the cadence section and any forward-compatible keys.

interface RetryPolicy {
  max_attempts: number;
  wait_seconds: number;
  backoff_multiplier: number;
}

interface ValidationConfig {
  enabled: boolean;
  superstar_subset: string[];
  mutual_fund_subset: string[];
}

interface AnalysisConfig {
  holding_window_days: number;
  positive_return_threshold: number;
}

// The shape of the form. List fields are edited as free text (newline/comma
// separated) and AI options as a JSON document, so they are strings here and
// parsed on save.
interface FormState {
  // retry_policy
  maxAttempts: string;
  waitSeconds: string;
  backoffMultiplier: string;
  // validation
  validationEnabled: boolean;
  superstarSubset: string;
  mutualFundSubset: string;
  // analysis
  holdingWindowDays: string;
  positiveReturnThreshold: string;
  // ai
  aiProvider: string;
  aiOptions: string;
}

const RETRY_DEFAULTS: RetryPolicy = {
  max_attempts: 3,
  wait_seconds: 5,
  backoff_multiplier: 1,
};

const ANALYSIS_DEFAULTS: AnalysisConfig = {
  holding_window_days: 365,
  positive_return_threshold: 0,
};

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return `${err.message} (HTTP ${err.status})`;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return String(err);
}

// Safely read a nested record section from the open-ended config document.
function section(config: AppConfig, key: string): Record<string, unknown> {
  const value = config[key];
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function num(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function strList(value: unknown): string[] {
  return Array.isArray(value) ? value.map((item) => String(item)) : [];
}

// Render a list field as newline-separated text for editing.
function listToText(values: string[]): string {
  return values.join("\n");
}

// Parse a newline/comma-separated textarea into a clean list of names.
function textToList(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((value) => value.trim())
    .filter((value) => value.length > 0);
}

// Build the editable form state from a loaded config document.
function formFromConfig(config: AppConfig): FormState {
  const retry = section(config, "retry_policy");
  const validation = section(config, "validation");
  const analysis = section(config, "analysis");
  const ai = section(config, "ai");

  const aiOptions = ai.options;
  const optionsText =
    aiOptions && typeof aiOptions === "object"
      ? JSON.stringify(aiOptions, null, 2)
      : "{}";

  return {
    maxAttempts: String(num(retry.max_attempts, RETRY_DEFAULTS.max_attempts)),
    waitSeconds: String(num(retry.wait_seconds, RETRY_DEFAULTS.wait_seconds)),
    backoffMultiplier: String(
      num(retry.backoff_multiplier, RETRY_DEFAULTS.backoff_multiplier),
    ),
    validationEnabled: validation.enabled === true,
    superstarSubset: listToText(strList(validation.superstar_subset)),
    mutualFundSubset: listToText(strList(validation.mutual_fund_subset)),
    holdingWindowDays: String(
      num(analysis.holding_window_days, ANALYSIS_DEFAULTS.holding_window_days),
    ),
    positiveReturnThreshold: String(
      num(
        analysis.positive_return_threshold,
        ANALYSIS_DEFAULTS.positive_return_threshold,
      ),
    ),
    aiProvider: typeof ai.provider === "string" ? ai.provider : "",
    aiOptions: optionsText,
  };
}

// Parse a required finite number from a form text field, throwing a friendly
// error (caught and surfaced) when the input is not a valid number.
function parseNumber(label: string, raw: string): number {
  const value = Number(raw.trim());
  if (raw.trim() === "" || !Number.isFinite(value)) {
    throw new Error(`${label} must be a number.`);
  }
  return value;
}

function parseInteger(label: string, raw: string, min: number): number {
  const value = parseNumber(label, raw);
  if (!Number.isInteger(value) || value < min) {
    throw new Error(`${label} must be a whole number ≥ ${min}.`);
  }
  return value;
}

// Build the persisted document by overlaying the edited sections on top of the
// full loaded config, so untouched sections (e.g. cadence) are preserved.
function buildUpdatedConfig(base: AppConfig, form: FormState): AppConfig {
  const retry_policy: RetryPolicy = {
    max_attempts: parseInteger("Max attempts", form.maxAttempts, 1),
    wait_seconds: parseNumber("Wait seconds", form.waitSeconds),
    backoff_multiplier: parseNumber(
      "Backoff multiplier",
      form.backoffMultiplier,
    ),
  };

  const validation: ValidationConfig = {
    enabled: form.validationEnabled,
    superstar_subset: textToList(form.superstarSubset),
    mutual_fund_subset: textToList(form.mutualFundSubset),
  };

  const analysis: AnalysisConfig = {
    holding_window_days: parseInteger(
      "Holding window (days)",
      form.holdingWindowDays,
      0,
    ),
    positive_return_threshold: parseNumber(
      "Positive return threshold",
      form.positiveReturnThreshold,
    ),
  };

  const provider = form.aiProvider.trim();
  let options: Record<string, unknown>;
  const optionsText = form.aiOptions.trim();
  if (optionsText === "") {
    options = {};
  } else {
    let parsed: unknown;
    try {
      parsed = JSON.parse(optionsText);
    } catch {
      throw new Error("AI options must be valid JSON (an object).");
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("AI options must be a JSON object.");
    }
    options = parsed as Record<string, unknown>;
  }

  return {
    ...base,
    retry_policy,
    validation,
    analysis,
    ai: {
      // provider is null when AI is disabled (no provider name entered).
      provider: provider === "" ? null : provider,
      options,
    },
  };
}

export function SettingsView() {
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [form, setForm] = useState<FormState | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    setSuccess(null);
    try {
      const loaded = await apiClient.getConfig();
      setConfig(loaded);
      setForm(formFromConfig(loaded));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const update = useCallback(
    <K extends keyof FormState>(key: K, value: FormState[K]) => {
      setForm((prev) => (prev ? { ...prev, [key]: value } : prev));
      // Editing invalidates the last success notice.
      setSuccess(null);
    },
    [],
  );

  const save = useCallback(async () => {
    if (!config || !form) {
      return;
    }
    setError(null);
    setSuccess(null);

    let updated: AppConfig;
    try {
      updated = buildUpdatedConfig(config, form);
    } catch (err) {
      // Validation/parse error from the form values: surface and don't submit.
      setError(errorMessage(err));
      return;
    }

    setSaving(true);
    try {
      const persisted = await apiClient.putConfig(updated);
      // Reflect the persisted document the server returns.
      setConfig(persisted);
      setForm(formFromConfig(persisted));
      setSuccess("Settings saved.");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }, [config, form]);

  return (
    <section aria-labelledby="settings-heading" className="view">
      <h2 id="settings-heading">Settings</h2>
      <p>
        Edit the retry policy, validation subset, analysis parameters, and AI
        provider. Changes are persisted to the local configuration.
      </p>

      {loading && <p className="data-status">Loading configuration…</p>}

      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      {!loading && form && (
        <form
          className="settings-form"
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <fieldset className="settings-group" disabled={saving}>
            <legend>Retry policy</legend>
            <p className="settings-hint">
              How failed network, scrape, and AI operations are re-attempted. A
              backoff multiplier of 1 keeps a fixed wait; greater than 1 grows
              the wait between attempts.
            </p>
            <div className="settings-fields">
              <label className="field">
                <span>Max attempts</span>
                <input
                  type="number"
                  min={1}
                  step={1}
                  value={form.maxAttempts}
                  onChange={(event) =>
                    update("maxAttempts", event.target.value)
                  }
                />
              </label>
              <label className="field">
                <span>Wait (seconds)</span>
                <input
                  type="number"
                  min={0}
                  step="any"
                  value={form.waitSeconds}
                  onChange={(event) =>
                    update("waitSeconds", event.target.value)
                  }
                />
              </label>
              <label className="field">
                <span>Backoff multiplier</span>
                <input
                  type="number"
                  min={0}
                  step="any"
                  value={form.backoffMultiplier}
                  onChange={(event) =>
                    update("backoffMultiplier", event.target.value)
                  }
                />
              </label>
            </div>
          </fieldset>

          <fieldset className="settings-group" disabled={saving}>
            <legend>Validation subset</legend>
            <p className="settings-hint">
              When enabled, a validation collection run is restricted to the
              superstars and mutual funds listed below (one per line or
              comma-separated).
            </p>
            <label className="toggle">
              <input
                type="checkbox"
                checked={form.validationEnabled}
                onChange={(event) =>
                  update("validationEnabled", event.target.checked)
                }
              />
              <span>Enable validation subset</span>
            </label>
            <div className="settings-fields">
              <label className="field">
                <span>Superstar subset</span>
                <textarea
                  rows={3}
                  value={form.superstarSubset}
                  placeholder={"Rakesh Jhunjhunwala\nRadhakishan Damani"}
                  onChange={(event) =>
                    update("superstarSubset", event.target.value)
                  }
                />
              </label>
              <label className="field">
                <span>Mutual fund subset</span>
                <textarea
                  rows={3}
                  value={form.mutualFundSubset}
                  placeholder={"HDFC Flexi Cap\nParag Parikh Flexi Cap"}
                  onChange={(event) =>
                    update("mutualFundSubset", event.target.value)
                  }
                />
              </label>
            </div>
          </fieldset>

          <fieldset className="settings-group" disabled={saving}>
            <legend>Analysis parameters</legend>
            <p className="settings-hint">
              The holding window and positive-return threshold the success-rate
              analytics use. The threshold is a fraction (e.g. 0.1 for +10%).
            </p>
            <div className="settings-fields">
              <label className="field">
                <span>Holding window (days)</span>
                <input
                  type="number"
                  min={0}
                  step={1}
                  value={form.holdingWindowDays}
                  onChange={(event) =>
                    update("holdingWindowDays", event.target.value)
                  }
                />
              </label>
              <label className="field">
                <span>Positive return threshold</span>
                <input
                  type="number"
                  step="any"
                  value={form.positiveReturnThreshold}
                  onChange={(event) =>
                    update("positiveReturnThreshold", event.target.value)
                  }
                />
              </label>
            </div>
          </fieldset>

          <fieldset className="settings-group" disabled={saving}>
            <legend>AI provider</legend>
            <p className="settings-hint">
              Leave the provider blank to disable AI; all non-AI functionality
              keeps working. Provider-specific settings are a JSON object.
            </p>
            <div className="settings-fields">
              <label className="field">
                <span>Provider (blank = disabled)</span>
                <input
                  type="text"
                  value={form.aiProvider}
                  placeholder="e.g. openai"
                  onChange={(event) =>
                    update("aiProvider", event.target.value)
                  }
                />
              </label>
              <label className="field">
                <span>Options (JSON)</span>
                <textarea
                  rows={4}
                  className="json-input"
                  value={form.aiOptions}
                  placeholder={'{\n  "model": "gpt-4o-mini"\n}'}
                  onChange={(event) => update("aiOptions", event.target.value)}
                />
              </label>
            </div>
          </fieldset>

          <div className="settings-actions">
            <button type="submit" disabled={saving}>
              {saving ? "Saving…" : "Save settings"}
            </button>
            <button
              type="button"
              className="refresh-button"
              disabled={saving}
              onClick={() => void load()}
            >
              Reset
            </button>
            {success && (
              <span role="status" className="settings-success">
                {success}
              </span>
            )}
          </div>
        </form>
      )}
    </section>
  );
}
