import { sketchRect } from "../../lib/sketch";
import { SERIES_COLORS } from "../../lib/chart";

/** Crayon-hatch fills, one per series; the angle alternates so neighbours differ by more than hue. */
export function hatchDefs(id: string, colors: string[] = SERIES_COLORS) {
  return (
    <defs>
      {colors.map((c, i) => (
        <pattern key={i} id={`${id}-${i}`} width="7" height="7" patternUnits="userSpaceOnUse" patternTransform={`rotate(${i % 2 ? 135 : 45})`}>
          <rect width="7" height="7" fill={c} fillOpacity={0.28} />
          <path d="M0 2 H7" stroke={c} strokeWidth={2.6} strokeOpacity={0.75} fill="none" />
        </pattern>
      ))}
    </defs>
  );
}

/** Recharts bar shape: hatched body with a pencil outline. */
export function SketchBar({ x = 0, y = 0, width = 0, height = 0, index = 0, color, hatch }: {
  x?: number; y?: number; width?: number; height?: number; index?: number; color: string; hatch: string;
}) {
  const left = width < 0 ? x + width : x, top = height < 0 ? y + height : y;
  const w = Math.abs(width), h = Math.abs(height);
  if (!w || !h) return null;
  const amount = Math.min(1.4, w / 8, h / 4);
  return (
    <g>
      <path d={sketchRect(left, top, w, h, index + 1, amount)} fill={`url(#${hatch})`} stroke={color} strokeWidth={1.8} strokeLinejoin="round" />
      <path d={sketchRect(left, top, w, h, index + 40, amount * 1.4)} fill="none" stroke={color} strokeWidth={0.8} strokeOpacity={0.55} />
    </g>
  );
}

export const tooltipStyle = {
  contentStyle: {
    background: "rgb(var(--surface-1))", border: "1.5px solid rgb(var(--line-strong))",
    borderRadius: "12px 8px 14px 7px / 8px 14px 7px 12px", fontSize: 13, boxShadow: "3px 3px 0 rgb(var(--shade) / 0.18)",
  },
  labelStyle: { color: "rgb(var(--fg))", fontWeight: 600, marginBottom: 4 },
  itemStyle: { color: "rgb(var(--fg-muted))", padding: 0 },
};
