"use client";
import { useEffect, useId, useState } from "react";
import Link from "next/link";
import {
  Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { Power, RefreshCw } from "lucide-react";
import type { AnalyticsPayload, DashboardLog, DashboardMetrics, FreshnessEntry, KillSwitchState } from "../../lib/types";
import { getAnalytics, getFreshness, getKillSwitch, getLogs, getMetrics, setKillSwitch } from "../../lib/api";
import { compact, ms, pct, when } from "../../lib/format";
import { SERIES_COLORS } from "../../lib/chart";
import { curveSketch } from "../../lib/sketch";
import { hatchDefs, SketchBar, tooltipStyle } from "../../components/sketch/Marks";
import PageFrame, { Panel, Stat } from "../../components/shell/PageFrame";
import { Badge, Button, Spinner } from "../../components/ui/Button";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const freehand = curveSketch as any;
const FAILED = "rgb(var(--bad))";
const STEP_NAMES: Record<string, string> = {
  cache_lookup: "Cache", classify: "Understand", retrieve: "Plan", generate: "Write SQL", validate: "Validate",
  repair: "Repair", execute: "Run query",
};

function shortBucket(b: string) {
  return b.length > 10 ? b.slice(5, 16).replace("T", " ") : b.slice(5);
}

function Bars({ data, keyName, valueName, color = SERIES_COLORS[0], height = 220 }: {
  data: Array<Record<string, unknown>>; keyName: string; valueName: string; color?: string; height?: number;
}) {
  const hatch = `bars${useId().replace(/:/g, "")}`;
  if (!data.length) return <p className="py-8 text-center text-[12.5px] text-fg-subtle">No data yet.</p>;
  return (
    <div style={{ height }}>
      <ResponsiveContainer>
        <BarChart data={data} layout="vertical" margin={{ left: 8, right: 16 }}>
          {hatchDefs(hatch, [color])}
          <CartesianGrid horizontal={false} strokeDasharray="3 4" />
          <XAxis type="number" tickLine={false} axisLine={false} tickFormatter={compact} />
          <YAxis type="category" dataKey={keyName} tickLine={false} axisLine={false} width={120} />
          <Tooltip {...tooltipStyle} cursor={{ fill: "rgb(var(--fg) / 0.04)" }} />
          <Bar dataKey={valueName} fill={color} maxBarSize={18}
            shape={(p: object) => <SketchBar {...p} color={color} hatch={`${hatch}-0`} />} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export default function AnalyticsPage() {
  const [bucket, setBucket] = useState<"day" | "hour">("hour");
  const [metrics, setMetrics] = useState<DashboardMetrics | null>(null);
  const [analytics, setAnalytics] = useState<AnalyticsPayload | null>(null);
  const [logs, setLogs] = useState<DashboardLog[]>([]);
  const [kill, setKill] = useState<KillSwitchState | null>(null);
  const [freshness, setFreshness] = useState<FreshnessEntry[] | null>(null);
  const [loadingFreshness, setLoadingFreshness] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState<"all" | "error">("all");

  async function load() {
    setLoading(true); setError(null);
    try {
      const [m, a, l] = await Promise.all([getMetrics(), getAnalytics(bucket), getLogs()]);
      setMetrics(m); setAnalytics(a); setLogs(l);
      getKillSwitch().then(setKill).catch(() => setKill(null));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void load(); }, [bucket]);

  async function toggleKill() {
    if (!kill) return;
    const turningOff = kill.enabled;
    const reason = turningOff ? window.prompt("Why turn SQL generation off? (shown in logs)") : "";
    if (turningOff && reason === null) return;
    try { setKill(await setKillSwitch(!kill.enabled, reason || "")); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  async function loadFreshness() {
    setLoadingFreshness(true);
    try { setFreshness(await getFreshness()); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setLoadingFreshness(false); }
  }

  const series = (analytics?.timeseries ?? []).map((p) => ({ ...p, label: shortBucket(p.bucket), ok: p.requests - p.failures }));
  const steps = Object.entries(metrics?.node_latency_ms ?? {})
    .map(([node, v]) => ({ step: STEP_NAMES[node] ?? node, p50: v.p50 ?? 0, p95: v.p95 ?? 0 }));
  const outcomes = Object.entries(metrics?.classification_counts ?? {}).map(([k, v]) => ({ outcome: k.replace(/_/g, " "), count: v }));
  const blocks = Object.entries(metrics?.blocked_by_code ?? {}).map(([k, v]) => ({ code: k, count: v })).sort((a, b) => b.count - a.count);
  const shownLogs = logs.filter((l) => filter === "all" || l.status !== "ok");

  return (
    <PageFrame title="Analytics" subtitle="How Data Genie is doing: volume, speed, failures, guardrails and the models side by side."
      actions={
        <div className="flex items-center gap-2">
          <div className="flex rounded-lg bg-surface-2 p-0.5 text-[12px]">
            {(["hour", "day"] as const).map((b) => (
              <button key={b} type="button" onClick={() => setBucket(b)}
                className={`h-7 rounded-md px-2.5 ${bucket === b ? "bg-surface-1 text-fg shadow-sm" : "text-fg-subtle hover:text-fg"}`}>By {b}</button>
            ))}
          </div>
          <Button variant="outline" onClick={load} disabled={loading}>{loading ? <Spinner size={13} /> : <RefreshCw size={13} />} Refresh</Button>
        </div>
      }>
      {error && <p className="mb-4 rounded-lg border border-bad/30 bg-bad/5 px-3 py-2 text-[13px] text-bad">{error}</p>}

      {metrics && (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Stat label="Questions" value={metrics.window_requests.toLocaleString()} detail={`last ${metrics.window_size.toLocaleString()} requests`} />
          <Stat label="Failure rate" value={pct(metrics.failure_rate, 1)} detail={`${metrics.failed_requests} failed`} tone={metrics.failed_requests ? "bad" : "ok"} />
          <Stat label="Latency p50 / p95" value={`${ms(metrics.p50_latency_ms)} / ${ms(metrics.p95_latency_ms)}`} detail="whole question, end to end" />
          <Stat label="Helpful answers" value={metrics.feedback_score === null ? "—" : pct(metrics.feedback_score)}
            detail={`${metrics.positive_feedback} 👍 · ${metrics.negative_feedback} 👎`} />
          <Stat label="Guardrail blocks" value={pct(metrics.block_rate, 1)} detail={`${blocks.reduce((a, b) => a + b.count, 0)} blocked`} />
          <Stat label="Cache hit rate" value={pct(metrics.cache_hit_rate)} detail="validated SQL reused" />
          <Stat label="Model calls / question" value={metrics.avg_llm_calls ?? "—"} detail="fewer is cheaper on the free tier" />
          <Stat label="Repair success" value={pct(metrics.repair_success_rate)} detail="after a rejected first query" />
        </div>
      )}

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Panel title="Questions over time" hint="Answered vs failed, per time bucket">
          {series.length ? (
            <div className="h-60">
              <ResponsiveContainer>
                <BarChart data={series} margin={{ left: 0, right: 8 }}>
                  {hatchDefs("volume", [SERIES_COLORS[0], FAILED])}
                  <CartesianGrid vertical={false} strokeDasharray="3 4" />
                  <XAxis dataKey="label" tickLine={false} axisLine={false} />
                  <YAxis tickLine={false} axisLine={false} width={36} allowDecimals={false} />
                  <Tooltip {...tooltipStyle} cursor={{ fill: "rgb(var(--fg) / 0.04)" }} />
                  <Legend iconType="circle" iconSize={8} />
                  <Bar dataKey="ok" name="answered" stackId="a" fill={SERIES_COLORS[0]}
                    shape={(p: object) => <SketchBar {...p} color={SERIES_COLORS[0]} hatch="volume-0" />} />
                  <Bar dataKey="failures" name="failed" stackId="a" fill={FAILED}
                    shape={(p: object) => <SketchBar {...p} color={FAILED} hatch="volume-1" />} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          ) : <p className="py-8 text-center text-[12.5px] text-fg-subtle">No questions yet.</p>}
        </Panel>
        <Panel title="Latency over time" hint="p50 and p95 per bucket">
          {series.length ? (
            <div className="h-60">
              <ResponsiveContainer>
                <LineChart data={series} margin={{ left: 0, right: 8 }}>
                  <CartesianGrid vertical={false} strokeDasharray="3 4" />
                  <XAxis dataKey="label" tickLine={false} axisLine={false} />
                  <YAxis tickLine={false} axisLine={false} width={48} tickFormatter={(v) => ms(v)} />
                  <Tooltip {...tooltipStyle} formatter={(v: unknown) => ms(v as number)} />
                  <Legend iconType="circle" iconSize={8} />
                  <Line type={freehand} dataKey="p50_latency_ms" name="p50" stroke={SERIES_COLORS[0]} strokeWidth={2} dot={false} connectNulls />
                  <Line type={freehand} dataKey="p95_latency_ms" name="p95" stroke={SERIES_COLORS[1]} strokeWidth={2} dot={false} connectNulls />
                </LineChart>
              </ResponsiveContainer>
            </div>
          ) : <p className="py-8 text-center text-[12.5px] text-fg-subtle">No questions yet.</p>}
        </Panel>
      </div>

      <Panel className="mt-4" title="Models side by side" hint="Every question is tagged with the model that answered it">
        <div className="overflow-x-auto">
          <table className="w-full text-[12.5px]">
            <thead className="text-left text-fg-subtle">
              <tr>{["Model", "Questions", "Failure rate", "Blocked", "p50", "p95", "Model calls", "Helpful"].map((h) =>
                <th key={h} className="border-b border-line pb-2 pr-4 font-medium">{h}</th>)}</tr>
            </thead>
            <tbody>
              {(analytics?.by_model ?? []).map((m) => (
                <tr key={m.model} className="border-b border-line/50 last:border-0">
                  <td className="py-2 pr-4 font-mono text-fg">{m.model}</td>
                  <td className="py-2 pr-4 font-mono tabular">{m.requests}</td>
                  <td className={`py-2 pr-4 font-mono tabular ${m.failure_rate > 0.1 ? "text-bad" : ""}`}>{pct(m.failure_rate, 1)}</td>
                  <td className="py-2 pr-4 font-mono tabular">{m.blocked}</td>
                  <td className="py-2 pr-4 font-mono tabular">{ms(m.p50_latency_ms)}</td>
                  <td className="py-2 pr-4 font-mono tabular">{ms(m.p95_latency_ms)}</td>
                  <td className="py-2 pr-4 font-mono tabular">{m.avg_llm_calls ?? "—"}</td>
                  <td className="py-2 pr-4 font-mono tabular">{m.feedback_score === null ? "—" : `${pct(m.feedback_score)} (${m.feedback_up + m.feedback_down})`}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!analytics?.by_model.length && <p className="py-6 text-center text-[12.5px] text-fg-subtle">No questions yet.</p>}
        </div>
      </Panel>

      <div className="mt-4 grid gap-4 lg:grid-cols-3">
        <Panel title="Time per step" hint="p50 across recent questions">
          <Bars data={steps} keyName="step" valueName="p50" />
        </Panel>
        <Panel title="Outcomes" hint="How questions were classified">
          <Bars data={outcomes} keyName="outcome" valueName="count" color={SERIES_COLORS[1]} />
        </Panel>
        <Panel title="Most-used tables" hint="Tables the planner picked">
          <Bars data={analytics?.top_tables ?? []} keyName="table" valueName="count" color={SERIES_COLORS[2]} />
        </Panel>
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-3">
        <Panel title="Guardrail blocks" hint="Refusals by rule">
          {blocks.length ? (
            <ul className="space-y-1.5">
              {blocks.map((b) => (
                <li key={b.code} className="flex items-center justify-between text-[12.5px]">
                  <span className="font-mono text-fg-muted">{b.code}</span><Badge tone="warn">{b.count}</Badge>
                </li>
              ))}
            </ul>
          ) : <p className="text-[12.5px] text-fg-subtle">Nothing blocked recently.</p>}
        </Panel>
        <Panel title="SQL generation" hint="Admin kill switch: off stops every new query">
          {kill ? (
            <div className="space-y-3">
              <p className="flex items-center gap-2 text-[13px]">
                <span className={`h-2 w-2 rounded-full ${kill.enabled ? "bg-ok" : "bg-bad"}`} />
                {kill.enabled ? "On: questions are answered" : `Off${kill.reason ? `: ${kill.reason}` : ""}`}
              </p>
              <Button variant="outline" onClick={toggleKill}><Power size={13} /> Turn {kill.enabled ? "off" : "on"}</Button>
            </div>
          ) : <p className="text-[12.5px] text-fg-subtle">Admin access required.</p>}
        </Panel>
        <Panel title="Data freshness" hint="Latest business date per table (scans the tables)"
          actions={<Button size="xs" variant="outline" onClick={loadFreshness} disabled={loadingFreshness}>{loadingFreshness ? <Spinner size={12} /> : <RefreshCw size={12} />} Check</Button>}>
          {freshness ? (
            <ul className="max-h-48 space-y-1 overflow-y-auto pr-1 text-[12px]">
              {freshness.map((f) => (
                <li key={f.table} className="flex justify-between gap-2">
                  <span className="truncate font-mono text-fg-muted">{f.table}</span>
                  <span className="shrink-0 font-mono text-fg-subtle">{f.status === "ok" ? f.latest_value?.slice(0, 10) : f.status.replace(/_/g, " ")}</span>
                </li>
              ))}
            </ul>
          ) : <p className="text-[12.5px] text-fg-subtle">Not checked yet.</p>}
        </Panel>
      </div>

      <Panel className="mt-4" title="Recent questions" hint="Click a question to open its conversation"
        actions={
          <div className="flex rounded-lg bg-surface-2 p-0.5 text-[12px]">
            {(["all", "error"] as const).map((f) => (
              <button key={f} type="button" onClick={() => setFilter(f)}
                className={`h-6 rounded-md px-2 ${filter === f ? "bg-surface-1 text-fg shadow-sm" : "text-fg-subtle hover:text-fg"}`}>{f === "all" ? "All" : "Failed"}</button>
            ))}
          </div>
        }>
        <div className="max-h-[420px] overflow-auto">
          <table className="w-full text-[12.5px]">
            <thead className="sticky top-0 bg-surface-1 text-left text-fg-subtle">
              <tr>{["Time", "Question", "Outcome", "Rows", "Latency", "Status"].map((h) => <th key={h} className="border-b border-line pb-2 pr-3 font-medium">{h}</th>)}</tr>
            </thead>
            <tbody>
              {shownLogs.map((l) => (
                <tr key={l.log_id} className="border-b border-line/50 last:border-0 hover:bg-surface-2/40">
                  <td className="whitespace-nowrap py-1.5 pr-3 font-mono text-fg-subtle">{when(l.created_at)}</td>
                  <td className="max-w-[380px] truncate py-1.5 pr-3" title={l.request_text}>
                    {l.conversation_id ? <Link href={`/?c=${encodeURIComponent(l.conversation_id)}`} className="text-fg hover:text-accent-fg">{l.request_text}</Link> : l.request_text}
                  </td>
                  <td className="py-1.5 pr-3 text-fg-muted">{l.classification ?? "—"}</td>
                  <td className="py-1.5 pr-3 font-mono tabular">{l.row_count ?? "—"}</td>
                  <td className="py-1.5 pr-3 font-mono tabular">{ms(l.latency_ms)}</td>
                  <td className="py-1.5 pr-3"><Badge tone={l.status === "ok" ? "ok" : "bad"}>{l.status}</Badge></td>
                </tr>
              ))}
            </tbody>
          </table>
          {!shownLogs.length && <p className="py-6 text-center text-[12.5px] text-fg-subtle">Nothing here.</p>}
        </div>
      </Panel>
    </PageFrame>
  );
}
