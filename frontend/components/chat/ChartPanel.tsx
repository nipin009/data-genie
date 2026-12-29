"use client";
import { forwardRef, useId } from "react";
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import type { ChartData } from "../../lib/chart";
import { SERIES_COLORS } from "../../lib/chart";
import { compact, formatValue, label } from "../../lib/format";
import { curveSketch } from "../../lib/sketch";
import { hatchDefs, SketchBar, tooltipStyle } from "../sketch/Marks";

// Recharts passes a function straight to d3; its own types only name the d3 factories.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const freehand = curveSketch as any;

/** Hand-drawn bar / line / area / pie over shaped data (see lib/chart.ts). Clicking a point reports its label. */
const ChartPanel = forwardRef<HTMLDivElement, { kind: "bar" | "line" | "area" | "pie"; shaped: ChartData; series?: boolean; onPick?: (x: string) => void }>(
  function ChartPanel({ kind, shaped, series, onPick }, ref) {
    const hatch = `hatch${useId().replace(/:/g, "")}`;
    const color = (i: number) => SERIES_COLORS[i % SERIES_COLORS.length];
    const fill = (i: number) => `url(#${hatch}-${i % SERIES_COLORS.length})`;
    const defs = hatchDefs(hatch);
    // The whole column is the hit target, not just the mark.
    const pick = (s: { activeLabel?: string | number } | null) => { if (s?.activeLabel != null) onPick?.(String(s.activeLabel)); };
    const { data, keys, x } = shaped;
    const many = data.length > 12;
    const legend = keys.length > 1 ? <Legend iconType="circle" iconSize={8} formatter={(v) => (series ? v : label(String(v)))} /> : null;
    const xAxis = <XAxis dataKey={x} tickLine={false} axisLine={false} interval={many ? "preserveStartEnd" : 0}
      angle={many ? -30 : 0} textAnchor={many ? "end" : "middle"} height={many ? 56 : 30} tickMargin={6} />;
    const yAxis = <YAxis tickLine={false} axisLine={false} width={56} tickFormatter={compact} />;
    const grid = <CartesianGrid vertical={false} strokeDasharray="3 4" />;
    const tip = <Tooltip {...tooltipStyle} cursor={{ fill: "rgb(var(--fg) / 0.04)" }}
      formatter={(v: unknown, name: unknown) => [formatValue(v), series ? String(name) : label(String(name))]} />;
    const margin = { top: 10, right: 22, left: 0, bottom: 0 };

    let chart: React.ReactElement;
    if (kind === "pie") {
      const key = keys[0];
      chart = (
        <PieChart>
          {defs}
          <Pie data={data} dataKey={key} nameKey={x} innerRadius="52%" outerRadius="80%" paddingAngle={2}
            onClick={(d: { name?: string | number }) => { if (d?.name != null) onPick?.(String(d.name)); }}
            label={({ percent }: { percent?: number }) => `${((percent ?? 0) * 100).toFixed(0)}%`} labelLine={false}>
            {data.map((_, i) => <Cell key={i} fill={fill(i)} stroke={color(i)} strokeWidth={2} />)}
          </Pie>
          <Tooltip {...tooltipStyle} formatter={(v: unknown) => formatValue(v)} />
          <Legend iconType="circle" iconSize={8} layout="vertical" align="right" verticalAlign="middle" />
        </PieChart>
      );
    } else if (kind === "line") {
      chart = (
        <LineChart data={data} margin={margin} onClick={pick}>
          {grid}{xAxis}{yAxis}{tip}{legend}
          {keys.map((k, i) => <Line key={k} type={freehand} dataKey={k} name={k} stroke={color(i)}
            strokeWidth={2.2} dot={data.length <= 24 ? { r: 4, fill: "rgb(var(--surface-1))", strokeWidth: 2 } : false} activeDot={{ r: 6 }} connectNulls />)}
        </LineChart>
      );
    } else if (kind === "area") {
      chart = (
        <AreaChart data={data} margin={margin} onClick={pick}>
          {defs}
          {grid}{xAxis}{yAxis}{tip}{legend}
          {keys.map((k, i) => <Area key={k} type={freehand} dataKey={k} name={k} stroke={color(i)}
            strokeWidth={2} fill={fill(i)} fillOpacity={0.6} connectNulls />)}
        </AreaChart>
      );
    } else {
      chart = (
        <BarChart data={data} margin={margin} onClick={pick} barCategoryGap={keys.length > 1 ? "18%" : "28%"}>
          {defs}{grid}{xAxis}{yAxis}{tip}{legend}
          {keys.map((k, i) => (
            <Bar key={k} dataKey={k} name={k} maxBarSize={56} fill={color(i)}
              shape={(p: object) => <SketchBar {...p} color={color(i)} hatch={`${hatch}-${i % SERIES_COLORS.length}`} />} />
          ))}
        </BarChart>
      );
    }
    return (
      <div ref={ref} className={`h-72 w-full ${onPick ? "[&_.recharts-surface]:cursor-pointer" : ""}`}>
        <ResponsiveContainer width="100%" height="100%">{chart}</ResponsiveContainer>
      </div>
    );
  });

export default ChartPanel;
