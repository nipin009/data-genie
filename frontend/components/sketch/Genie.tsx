"use client";
import { useEffect, useRef } from "react";

export type Mood = "idle" | "thinking" | "happy" | "puzzled";

const INK = { stroke: "rgb(var(--fg))", strokeWidth: 2.2, strokeLinecap: "round", strokeLinejoin: "round" } as const;
const SKIN = "rgb(var(--genie))";
const PAPER = "rgb(var(--surface-1))";

/** Head and face, drawn around (0,0) with a radius of about 24. */
function Head({ mood, pupils }: { mood: Mood; pupils?: React.Ref<SVGGElement> }) {
  return (
    <g>
      <path d="M-5 -23 Q-9 -36 4 -37 Q14 -34 5 -23" fill="rgb(var(--fg))" {...INK} />
      <path d="M-23 1 Q-31 -3 -29 6 Q-27 11 -22 8 M23 1 Q31 -3 29 6 Q27 11 22 8" fill={SKIN} {...INK} />
      <circle cx="-28" cy="13" r="2.6" fill="rgb(var(--marker))" {...INK} strokeWidth={1.4} />
      <path d="M-23 -2 C-24 -17 -12 -25 1 -24 C15 -24 25 -14 24 1 C23 15 13 24 -1 24 C-14 23 -23 13 -23 -2Z" fill={SKIN} {...INK} />
      <path d="M-8 -22.5 Q0 -19 8 -22.5" fill="none" {...INK} stroke="rgb(var(--marker))" strokeWidth={4} />
      {mood === "happy" ? (
        <path d="M-14 -1 Q-9 -8 -4 -1 M5 -1 Q10 -8 15 -1" fill="none" {...INK} />
      ) : (
        <g className="genie-blink">
          <ellipse cx="-9" cy="-3" rx="5.5" ry="6.3" fill={PAPER} {...INK} strokeWidth={1.8} />
          <ellipse cx="10" cy="-3" rx="5.5" ry="6.3" fill={PAPER} {...INK} strokeWidth={1.8} />
          <g ref={pupils} transform={mood === "thinking" ? "translate(1.5 -3)" : undefined}>
            <circle cx="-9" cy="-3" r="2.5" fill="rgb(var(--fg))" /><circle cx="10" cy="-3" r="2.5" fill="rgb(var(--fg))" />
          </g>
        </g>
      )}
      {mood === "puzzled" && <path d="M-15 -13 L-5 -11 M5 -15 Q10 -18 15 -14" fill="none" {...INK} />}
      <path fill={mood === "happy" ? PAPER : "none"} {...INK}
        d={mood === "happy" ? "M-8 7 Q1 19 10 7Z" : mood === "thinking" ? "M-2 12 Q2 8 5 12 Q2 16 -2 12Z" : mood === "puzzled" ? "M-7 13 Q-3 8 1 12 T9 11" : "M-7 9 Q1 17 9 8"} />
    </g>
  );
}

/** Moves the pupils toward the pointer without re-rendering React. */
function useGaze(active: boolean) {
  const svg = useRef<SVGSVGElement>(null);
  const pupils = useRef<SVGGElement>(null);
  useEffect(() => {
    if (!active) return;
    const look = (e: PointerEvent) => {
      const box = svg.current?.getBoundingClientRect();
      if (!box || !pupils.current) return;
      const dx = e.clientX - (box.left + box.width / 2), dy = e.clientY - (box.top + box.height / 3);
      const d = Math.hypot(dx, dy) || 1;
      const reach = Math.min(2.8, d / 30);
      pupils.current.setAttribute("transform", `translate(${(dx / d) * reach} ${(dy / d) * reach})`);
    };
    window.addEventListener("pointermove", look, { passive: true });
    return () => window.removeEventListener("pointermove", look);
  }, [active]);
  return { svg, pupils };
}

/** Small face used as the logo and beside each answer; its expression follows the answer's state. */
export function GenieFace({ mood = "idle", size = 34 }: { mood?: Mood; size?: number }) {
  return (
    <svg viewBox="-33 -40 66 67" width={size} height={size} aria-hidden className={`shrink-0 overflow-visible ${mood === "thinking" ? "animate-bob" : ""}`}>
      <Head mood={mood} />
    </svg>
  );
}

/** The full genie, floating out of the lamp and watching the pointer. */
export default function Genie({ mood = "idle", size = 170 }: { mood?: Mood; size?: number }) {
  const { svg, pupils } = useGaze(mood === "idle");
  return (
    <svg ref={svg} viewBox="0 0 164 176" width={size} height={size * (176 / 164)} aria-hidden className="overflow-visible">
      <g className="animate-bob">
        <path d="M146 118 C160 98 142 100 124 98 C130 82 122 68 106 66 L62 66 C44 68 40 86 52 98 C68 114 128 104 138 122Z" fill={SKIN} {...INK} />
        <path d="M50 80 Q62 98 86 90 L116 82 M120 82 Q110 100 84 90 L56 84" fill="none" {...INK} />
        <path d="M68 66 Q84 76 102 66" fill="none" {...INK} stroke="rgb(var(--marker))" strokeWidth={4} />
        <g transform="translate(84 42)"><Head mood={mood} pupils={pupils} /></g>
        <path d="M24 34 l3 -8 l3 8 l8 3 l-8 3 l-3 8 l-3 -8 l-8 -3Z M136 22 l2 -5 l2 5 l5 2 l-5 2 l-2 5 l-2 -5 l-5 -2Z" fill="rgb(var(--marker))" {...INK} strokeWidth={1.4} className="animate-twinkle" />
      </g>
      <path d="M38 140 Q14 128 17 147 Q22 162 50 154" fill="none" {...INK} strokeWidth={3} />
      <path d="M62 164 L55 173 Q80 176 104 173 L96 164" fill="rgb(var(--marker))" {...INK} />
      <path d="M33 137 Q76 129 116 137 Q133 131 151 117 Q147 141 119 150 Q105 166 78 166 Q46 165 33 137Z" fill="rgb(var(--marker))" {...INK} />
      <path d="M52 148 Q58 157 70 159" fill="none" {...INK} strokeWidth={1.6} />
    </svg>
  );
}
