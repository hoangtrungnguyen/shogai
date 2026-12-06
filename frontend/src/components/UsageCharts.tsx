import { useEffect, useMemo, useState, type FocusEvent, type PointerEvent, type ReactNode } from "react";
import { api } from "../api";
import type { UsageSummary, UsageTotals } from "../types";

/* Token-usage charts. Colors: the dataviz reference palette's first three slots, validated
   (CVD + contrast) against this app's card surface in light and dark; see .usage-charts in styles.css. */

type Range = "24h" | "7d" | "30d" | "all";

const RANGES: { key: Range; label: string }[] = [
  { key: "24h", label: "Last 24 hours" },
  { key: "7d", label: "Last 7 days" },
  { key: "30d", label: "Last 30 days" },
  { key: "all", label: "All time" },
];

const SERIES = [
  { key: "input", label: "Input", color: "var(--series-1)" },
  { key: "answer", label: "Output", color: "var(--series-2)" },
  { key: "reasoning", label: "Reasoning", color: "var(--series-3)" },
] as const;

type SeriesKey = (typeof SERIES)[number]["key"];
type Parts = Record<SeriesKey, number>;

interface Bucket {
  key: string;
  label: string;
  long: string;
  parts: Parts;
  calls: number;
  errors: number;
}

const EMPTY: Parts = { input: 0, answer: 0, reasoning: 0 };

function partsOf(t: UsageTotals | undefined): Parts {
  if (!t) return EMPTY;
  return {
    input: t.input_tokens,
    answer: Math.max(0, t.output_tokens - t.reasoning_tokens),
    reasoning: t.reasoning_tokens,
  };
}

const sum = (p: Parts) => p.input + p.answer + p.reasoning;
const full = (v: number) => Math.round(v).toLocaleString();

/** Axis/label figures: in full under 10,000, compact above (12K, 1.2M). */
function compact(v: number): string {
  if (v < 10_000) return full(v);
  if (v < 1_000_000) return `${+(v / 1000).toFixed(v < 100_000 ? 1 : 0)}K`;
  return `${+(v / 1_000_000).toFixed(1)}M`;
}

/** A round axis maximum and its 4 steps. */
function niceScale(max: number): number[] {
  if (max <= 0) return [0, 1, 2, 3, 4];
  const rough = max / 4;
  const mag = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= rough) ?? 10 * mag;
  return [0, 1, 2, 3, 4].map((i) => i * step);
}

const pad = (n: number) => String(n).padStart(2, "0");
const dayKey = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const hourKey = (d: Date) => `${dayKey(d)}T${pad(d.getHours())}`;

function startOfDay(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

/** The buckets a range covers (oldest first) and where to start fetching. */
function plan(range: Range, now: Date, firstDay: string | undefined): { since?: Date; slots: { key: string; label: string; long: string }[] } {
  if (range === "24h") {
    const first = new Date(now.getFullYear(), now.getMonth(), now.getDate(), now.getHours() - 23);
    const slots = Array.from({ length: 24 }, (_, i) => {
      const d = new Date(first.getFullYear(), first.getMonth(), first.getDate(), first.getHours() + i);
      return {
        key: hourKey(d),
        label: `${pad(d.getHours())}:00`,
        long: d.toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" }),
      };
    });
    return { since: first, slots };
  }
  let first: Date;
  if (range === "all") {
    const [y, m, d] = (firstDay ?? "").split("-").map(Number);
    first = y ? new Date(y, m - 1, d) : startOfDay(new Date(now.getTime() - 6 * 86_400_000));
  } else {
    const days = range === "7d" ? 7 : 30;
    first = startOfDay(new Date(now.getFullYear(), now.getMonth(), now.getDate() - (days - 1)));
  }
  const slots = [];
  for (let d = first; d <= now; d = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1)) {
    slots.push({
      key: dayKey(d),
      label: d.toLocaleDateString(undefined, { month: "short", day: "numeric" }),
      long: d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" }),
    });
  }
  return { since: range === "all" ? undefined : first, slots };
}

/* ------------------------------------------------------------------ tooltip */

interface Tip {
  x: number;
  y: number;
  title: string;
  parts?: Parts;
  rows?: { label: string; value: string }[];
  calls?: number;
  errors?: number;
}

function useTip() {
  const [tip, setTip] = useState<Tip | null>(null);
  const place = (e: PointerEvent<HTMLElement> | FocusEvent<HTMLElement>, data: Omit<Tip, "x" | "y">) => {
    const card = (e.currentTarget as HTMLElement).closest(".uc-card") as HTMLElement | null;
    if (!card) return;
    const box = card.getBoundingClientRect();
    let x: number;
    let y: number;
    if ("clientX" in e) {
      x = e.clientX - box.left;
      y = e.clientY - box.top;
    } else {
      const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
      x = r.left + r.width / 2 - box.left;
      y = r.top - box.top + 20;
    }
    setTip({ ...data, x, y });
  };
  return { tip, place, clear: () => setTip(null) };
}

function Tooltip({ tip }: { tip: Tip | null }) {
  if (!tip) return null;
  const flip = tip.x > 220;
  return (
    <div
      className="uc-tip"
      role="status"
      style={{ left: tip.x, top: tip.y, transform: `translate(${flip ? "calc(-100% - 14px)" : "14px"}, -50%)` }}
    >
      <div className="uc-tip-title">{tip.title}</div>
      {tip.parts &&
        [...SERIES].reverse().map((s) => (
          <div key={s.key} className="uc-tip-row">
            <span className="uc-key-line" style={{ background: s.color }} />
            <strong>{full(tip.parts![s.key])}</strong>
            <span>{s.label}</span>
          </div>
        ))}
      {tip.rows?.map((r) => (
        <div key={r.label} className="uc-tip-row">
          <strong>{r.value}</strong>
          <span>{r.label}</span>
        </div>
      ))}
      {tip.parts && (
        <div className="uc-tip-foot">
          {full(sum(tip.parts))} tokens · {tip.calls ?? 0} call{tip.calls === 1 ? "" : "s"}
          {tip.errors ? ` · ${tip.errors} failed` : ""}
        </div>
      )}
    </div>
  );
}

function Legend() {
  return (
    <ul className="uc-legend" aria-label="Series">
      {SERIES.map((s) => (
        <li key={s.key}>
          <span className="uc-swatch" style={{ background: s.color }} />
          {s.label}
        </li>
      ))}
    </ul>
  );
}

function ChartCard({ title, sub, legend, children }: { title: string; sub?: string; legend?: boolean; children: ReactNode }) {
  return (
    <section className="card uc-card">
      <header className="uc-head">
        <div>
          <h3>{title}</h3>
          {sub && <p className="uc-sub">{sub}</p>}
        </div>
        {legend && <Legend />}
      </header>
      {children}
    </section>
  );
}

/* ------------------------------------------------------- columns over time */

function Segments({ parts }: { parts: Parts }) {
  return (
    <>
      {SERIES.filter((s) => parts[s.key] > 0).map((s) => (
        <span key={s.key} className="uc-seg" style={{ background: s.color, flexGrow: parts[s.key] }} />
      ))}
    </>
  );
}

function TimeColumns({ buckets }: { buckets: Bucket[] }) {
  const { tip, place, clear } = useTip();
  const max = Math.max(0, ...buckets.map((b) => sum(b.parts)));
  const ticks = niceScale(max);
  const top = ticks[ticks.length - 1];
  const every = Math.max(1, Math.ceil(buckets.length / 8));

  return (
    <div className="uc-columns">
      <div className="uc-plot">
        {ticks.map((t) => (
          <div key={t} className="uc-grid" style={{ bottom: `${(t / top) * 100}%` }}>
            <span>{compact(t)}</span>
          </div>
        ))}
        <div className="uc-cols" onPointerLeave={clear}>
          {buckets.map((b) => {
            const total = sum(b.parts);
            const data = { title: b.long, parts: b.parts, calls: b.calls, errors: b.errors };
            return (
              <div
                key={b.key}
                className={`uc-col${tip?.title === b.long ? " hover" : ""}`}
                tabIndex={0}
                aria-label={`${b.long}: ${full(total)} tokens, ${b.calls} calls`}
                onPointerMove={(e) => place(e, data)}
                onFocus={(e) => place(e, data)}
                onBlur={clear}
              >
                {total > 0 && (
                  <span className="uc-vstack" style={{ height: `${(total / top) * 100}%` }}>
                    <Segments parts={b.parts} />
                  </span>
                )}
              </div>
            );
          })}
        </div>
      </div>
      <div className="uc-xaxis">
        {buckets.map((b, i) => (
          <span key={b.key}>{i % every === 0 || i === buckets.length - 1 ? b.label : ""}</span>
        ))}
      </div>
      <Tooltip tip={tip} />
    </div>
  );
}

/* --------------------------------------------------- horizontal bar charts */

function StackedRows({ rows }: { rows: UsageTotals[] }) {
  const { tip, place, clear } = useTip();
  const max = Math.max(1, ...rows.map((r) => sum(partsOf(r))));
  return (
    <div className="uc-rows" onPointerLeave={clear}>
      {rows.map((row) => {
        const parts = partsOf(row);
        const total = sum(parts);
        const pct = (total / max) * 100;
        const data = { title: row.key, parts, calls: row.calls, errors: row.errors };
        return (
          <div
            key={row.key}
            className={`uc-row${tip?.title === row.key ? " hover" : ""}`}
            tabIndex={0}
            aria-label={`${row.key}: ${full(total)} tokens`}
            onPointerMove={(e) => place(e, data)}
            onFocus={(e) => place(e, data)}
            onBlur={clear}
          >
            <span className="uc-row-name">{row.key}</span>
            <span className="uc-track">
              {total > 0 && (
                <span className="uc-hstack" style={{ width: `${pct}%` }}>
                  <Segments parts={parts} />
                </span>
              )}
              <span className="uc-tip-value" style={{ left: `calc(${pct}% + 8px)` }}>
                {compact(total)}
              </span>
            </span>
          </div>
        );
      })}
      <Tooltip tip={tip} />
    </div>
  );
}

function seconds(ms: number): string {
  const s = ms / 1000;
  return s < 10 ? `${s.toFixed(1)} s` : `${Math.round(s)} s`;
}

function AverageTimeRows({ rows }: { rows: UsageTotals[] }) {
  const { tip, place, clear } = useTip();
  const data = rows
    .filter((r) => r.calls > 0)
    .map((r) => ({ key: r.key, avg: r.duration_ms / r.calls, calls: r.calls, outPerCall: r.output_tokens / r.calls }))
    .sort((a, b) => b.avg - a.avg);
  const max = Math.max(1, ...data.map((d) => d.avg));
  return (
    <div className="uc-rows" onPointerLeave={clear}>
      {data.map((d) => {
        const pct = (d.avg / max) * 100;
        const info = {
          title: d.key,
          rows: [
            { label: "average per call", value: seconds(d.avg) },
            { label: "output tokens per call", value: full(d.outPerCall) },
            { label: d.calls === 1 ? "call" : "calls", value: full(d.calls) },
          ],
        };
        return (
          <div
            key={d.key}
            className={`uc-row${tip?.title === d.key ? " hover" : ""}`}
            tabIndex={0}
            aria-label={`${d.key}: ${seconds(d.avg)} per call`}
            onPointerMove={(e) => place(e, info)}
            onFocus={(e) => place(e, info)}
            onBlur={clear}
          >
            <span className="uc-row-name">{d.key}</span>
            <span className="uc-track">
              <span className="uc-hstack" style={{ width: `${pct}%` }}>
                <span className="uc-seg" style={{ background: "var(--series-1)", flexGrow: 1 }} />
              </span>
              <span className="uc-tip-value" style={{ left: `calc(${pct}% + 8px)` }}>
                {seconds(d.avg)}
              </span>
            </span>
          </div>
        );
      })}
      <Tooltip tip={tip} />
    </div>
  );
}

/* --------------------------------------------------------------------- tab */

export function UsageCharts({ tick }: { tick: number }) {
  const [range, setRange] = useState<Range>("7d");
  const [data, setData] = useState<UsageSummary | null>(null);
  const [firstDay, setFirstDay] = useState<string | undefined>();
  const [now, setNow] = useState(() => new Date());
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const { since, slots } = useMemo(() => plan(range, now, firstDay), [range, now, firstDay]);
  const sinceIso = since?.toISOString();

  useEffect(() => {
    let live = true;
    setLoading(true);
    api
      .usage(0, sinceIso)
      .then((d) => {
        if (!live) return;
        setData(d);
        setError(null);
        if (!sinceIso) setFirstDay(d.by_day[d.by_day.length - 1]?.key);
      })
      .catch((e) => live && setError(e instanceof Error ? e.message : String(e)))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [sinceIso, tick]);

  // Roll the time window forward on each refresh.
  useEffect(() => setNow(new Date()), [tick]);

  const buckets: Bucket[] = useMemo(() => {
    const source = range === "24h" ? data?.by_hour : data?.by_day;
    const byKey = new Map((source ?? []).map((t) => [t.key, t]));
    return slots.map((s) => {
      const t = byKey.get(s.key);
      return { ...s, parts: partsOf(t), calls: t?.calls ?? 0, errors: t?.errors ?? 0 };
    });
  }, [data, slots, range]);

  const o = data?.overall;
  const rangeLabel = RANGES.find((r) => r.key === range)!.label.toLowerCase();

  return (
    <div className={`usage-charts${loading && data ? " refreshing" : ""}`}>
      <div className="segmented" role="group" aria-label="Time range">
        {RANGES.map((r) => (
          <button key={r.key} type="button" className={range === r.key ? "active" : ""} onClick={() => setRange(r.key)}>
            {r.label}
          </button>
        ))}
      </div>

      {error && <div className="banner error">{error}</div>}

      {data && o && (
        <>
          <ChartCard
            title={range === "24h" ? "Tokens per hour" : "Tokens per day"}
            sub={`${full(o.total_tokens)} tokens in ${full(o.calls)} call${o.calls === 1 ? "" : "s"}, ${rangeLabel}`}
            legend
          >
            <TimeColumns buckets={buckets} />
          </ChartCard>

          {o.calls === 0 ? (
            <p className="muted">No model calls in this period.</p>
          ) : (
            <div className="uc-grid2">
              <ChartCard title="Tokens by model" legend>
                <StackedRows rows={data.by_model} />
              </ChartCard>
              <ChartCard title="Tokens by task" legend>
                <StackedRows rows={data.by_task} />
              </ChartCard>
              <ChartCard title="Average time per call, by model" sub="How long each call kept you waiting">
                <AverageTimeRows rows={data.by_model} />
              </ChartCard>
            </div>
          )}
          <p className="muted small">Exact figures for every model, task and day are on the Overview tab.</p>
        </>
      )}
    </div>
  );
}
