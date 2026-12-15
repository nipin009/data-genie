"use client";
import { forwardRef } from "react";
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import type { ChartData } from "../../lib/chart";
import { SERIES_COLORS } from "../../lib/chart";
import { compact, formatValue, label } from "../../lib/format";

const tooltipStyle = {
  contentStyle: { background: "rgb(var(--surface-1))", border: "1px solid rgb(var(--line-strong))", borderRadius: 10, fontSize: 12 },
  labelStyle: { color: "rgb(var(--fg))", fontWeight: 600, marginBottom: 4 },
  itemStyle: { color: "rgb(var(--fg-muted))", padding: 0 },
};

/** Recharts renderer for bar / line / area / pie over shaped data (see lib/chart.ts). */
const ChartPanel = forwardRef<HTMLDivElement, { kind: "bar" | "line" | "area" | "pie"; shaped: ChartData; series?: boolean }>(
  function ChartPanel({ kind, shaped, series }, ref) {
    const { data, keys, x } = shaped;
    const many = data.length > 12;
    const legend = keys.length > 1 ? <Legend iconType="circle" iconSize={8} formatter={(v) => (series ? v : label(String(v)))} /> : null;
    const xAxis = <XAxis dataKey={x} tickLine={false} axisLine={false} interval={many ? "preserveStartEnd" : 0}
      angle={many ? -30 : 0} textAnchor={many ? "end" : "middle"} height={many ? 56 : 30} tickMargin={6} />;
    const yAxis = <YAxis tickLine={false} axisLine={false} width={56} tickFormatter={compact} />;
    const grid = <CartesianGrid vertical={false} strokeDasharray="3 4" />;
    const tip = <Tooltip {...tooltipStyle} cursor={{ fill: "rgb(var(--fg) / 0.04)" }}
      formatter={(v: unknown, name: unknown) => [formatValue(v), series ? String(name) : label(String(name))]} />;
    const margin = { top: 10, right: 12, left: 0, bottom: 0 };

    let chart: React.ReactElement;
    if (kind === "pie") {
      const key = keys[0];
      chart = (
        <PieChart>
          <Pie data={data} dataKey={key} nameKey={x} innerRadius="52%" outerRadius="80%" paddingAngle={2} stroke="none"
            label={({ percent }: { percent?: number }) => `${((percent ?? 0) * 100).toFixed(0)}%`} labelLine={false}>
            {data.map((_, i) => <Cell key={i} fill={SERIES_COLORS[i % SERIES_COLORS.length]} />)}
          </Pie>
          <Tooltip {...tooltipStyle} formatter={(v: unknown) => formatValue(v)} />
          <Legend iconType="circle" iconSize={8} layout="vertical" align="right" verticalAlign="middle" />
        </PieChart>
      );
    } else if (kind === "line") {
      chart = (
        <LineChart data={data} margin={margin}>
          {grid}{xAxis}{yAxis}{tip}{legend}
          {keys.map((k, i) => <Line key={k} type="monotone" dataKey={k} name={k} stroke={SERIES_COLORS[i % SERIES_COLORS.length]}
            strokeWidth={2.2} dot={data.length <= 24 ? { r: 2.5 } : false} activeDot={{ r: 4 }} connectNulls />)}
        </LineChart>
      );
    } else if (kind === "area") {
      chart = (
        <AreaChart data={data} margin={margin}>
          <defs>
            {keys.map((k, i) => (
              <linearGradient key={k} id={`fill-${i}`} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={SERIES_COLORS[i % SERIES_COLORS.length]} stopOpacity={0.35} />
                <stop offset="100%" stopColor={SERIES_COLORS[i % SERIES_COLORS.length]} stopOpacity={0.02} />
              </linearGradient>
            ))}
          </defs>
          {grid}{xAxis}{yAxis}{tip}{legend}
          {keys.map((k, i) => <Area key={k} type="monotone" dataKey={k} name={k} stroke={SERIES_COLORS[i % SERIES_COLORS.length]}
            strokeWidth={2} fill={`url(#fill-${i})`} connectNulls />)}
        </AreaChart>
      );
    } else {
      chart = (
        <BarChart data={data} margin={margin} barCategoryGap={keys.length > 1 ? "18%" : "28%"}>
          {grid}{xAxis}{yAxis}{tip}{legend}
          {keys.map((k, i) => (
            <Bar key={k} dataKey={k} name={k} radius={[4, 4, 0, 0]} maxBarSize={56}
              fill={SERIES_COLORS[i % SERIES_COLORS.length]} />
          ))}
        </BarChart>
      );
    }
    return (
      <div ref={ref} className="h-72 w-full">
        <ResponsiveContainer width="100%" height="100%">{chart}</ResponsiveContainer>
      </div>
    );
  });

export default ChartPanel;
