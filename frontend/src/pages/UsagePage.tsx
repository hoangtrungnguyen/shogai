import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api";
import { Icon } from "../components/Icon";
import { UsageCharts } from "../components/UsageCharts";
import type { UsageCall, UsageSummary, UsageTotals } from "../types";

const REFRESH_MS = 10_000;

const n = (value: number | null | undefined) => (value == null ? "—" : value.toLocaleString());

function seconds(ms: number | null | undefined): string {
  if (ms == null) return "—";
  return ms < 10_000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms / 1000)} s`;
}

function when(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

/** Share of output spent reasoning, e.g. "84%". */
function reasoningShare(t: { output_tokens: number | null; reasoning_tokens: number | null }): string {
  if (!t.output_tokens || !t.reasoning_tokens) return "";
  return `${Math.round((t.reasoning_tokens / t.output_tokens) * 100)}%`;
}

function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="card usage-stat">
      <span className="usage-stat-label">{label}</span>
      <strong className="usage-stat-value">{value}</strong>
      {note && <span className="usage-stat-note">{note}</span>}
    </div>
  );
}

function TotalsTable({ title, keyLabel, rows }: { title: string; keyLabel: string; rows: UsageTotals[] }) {
  return (
    <section className="usage-section">
      <h2>{title}</h2>
      <div className="table-wrap">
        <table className="usage-table">
          <thead>
            <tr>
              <th>{keyLabel}</th>
              <th className="num">Calls</th>
              <th className="num">Input</th>
              <th className="num">Output</th>
              <th className="num">Reasoning</th>
              <th className="num">Total</th>
              <th className="num">Time</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.key}>
                <td className="usage-key">{row.key}</td>
                <td className="num">
                  {n(row.calls)}
                  {row.errors > 0 && <span className="usage-errors"> · {row.errors} failed</span>}
                </td>
                <td className="num">{n(row.input_tokens)}</td>
                <td className="num">{n(row.output_tokens)}</td>
                <td className="num">
                  {n(row.reasoning_tokens)}
                  {reasoningShare(row) && <span className="muted"> ({reasoningShare(row)})</span>}
                </td>
                <td className="num strong">{n(row.total_tokens)}</td>
                <td className="num">{seconds(row.duration_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function CallsTable({ rows }: { rows: UsageCall[] }) {
  return (
    <section className="usage-section">
      <h2>Recent calls</h2>
      <div className="table-wrap">
        <table className="usage-table">
          <thead>
            <tr>
              <th>When</th>
              <th>Model</th>
              <th>Task</th>
              <th className="num">Input</th>
              <th className="num">Output</th>
              <th className="num">Reasoning</th>
              <th className="num">Total</th>
              <th className="num">Time</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => (
              <tr key={`${row.timestamp}-${i}`} className={row.status === "error" ? "usage-failed" : undefined}>
                <td className="nowrap">{when(row.timestamp)}</td>
                <td className="usage-key">
                  {row.model}
                  <span className="usage-provider">{row.provider}</span>
                </td>
                <td>
                  {row.task}
                  {row.status === "error" && (
                    <span className="usage-error-text" title={row.error}>
                      <Icon name="alert" size={13} /> {row.error || "failed"}
                    </span>
                  )}
                </td>
                <td className="num">{n(row.input_tokens)}</td>
                <td className="num">{n(row.output_tokens)}</td>
                <td className="num">{n(row.reasoning_tokens)}</td>
                <td className="num strong">{n(row.total_tokens)}</td>
                <td className="num">{seconds(row.duration_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function UsagePage() {
  const [data, setData] = useState<UsageSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [tick, setTick] = useState(0); // bumps on every refresh, so the charts refetch too
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "charts" ? "charts" : "overview";

  const load = useCallback(async () => {
    setLoading(true);
    setTick((t) => t + 1);
    try {
      setData(await api.usage(200));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const o = data?.overall;
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>Token usage</h1>
          <p className="sub">
            Every call to a model provider, from <code>{data?.path ?? "data/logs/token_usage.csv"}</code>. Output
            includes reasoning tokens. Refreshes every 10 seconds.
          </p>
        </div>
        <div className="head-actions">
          <button type="button" className="btn ghost" onClick={() => void load()} disabled={loading}>
            <Icon name="history" size={16} /> Refresh
          </button>
          {o && o.calls > 0 && (
            <a className="btn" href="/api/usage.csv" download="token_usage.csv">
              <Icon name="consume" size={16} /> Download CSV
            </a>
          )}
        </div>
      </header>

      {error && (
        <div className="banner error">
          <Icon name="alert" size={16} /> <span>{error}</span>
        </div>
      )}

      <div className="tabs" role="tablist">
        {(["overview", "charts"] as const).map((key) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={tab === key}
            className={tab === key ? "active" : ""}
            onClick={() => setParams(key === "charts" ? { tab: "charts" } : {}, { replace: true })}
          >
            {key === "overview" ? "Overview" : "Charts"}
          </button>
        ))}
      </div>

      {o && o.calls === 0 && (
        <div className="empty-state">
          <h2>No model calls yet</h2>
          <p>Add a note, photo or video, or ask the advisor something — each call shows up here.</p>
        </div>
      )}

      {tab === "charts" && o && o.calls > 0 && <UsageCharts tick={tick} />}

      {tab === "overview" && data && o && o.calls > 0 && (
        <>
          <div className="usage-stats">
            <Stat label="Calls" value={n(o.calls)} note={o.errors ? `${o.errors} failed` : undefined} />
            <Stat label="Input tokens" value={n(o.input_tokens)} />
            <Stat
              label="Output tokens"
              value={n(o.output_tokens)}
              note={reasoningShare(o) ? `${reasoningShare(o)} reasoning` : undefined}
            />
            <Stat label="Total tokens" value={n(o.total_tokens)} />
            <Stat label="Model time" value={seconds(o.duration_ms)} />
          </div>
          <TotalsTable title="By model" keyLabel="Model" rows={data.by_model} />
          <TotalsTable title="By task" keyLabel="Task" rows={data.by_task} />
          <TotalsTable title="By day" keyLabel="Day" rows={data.by_day} />
          <CallsTable rows={data.recent} />
        </>
      )}
    </div>
  );
}
