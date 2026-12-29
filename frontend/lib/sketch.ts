/** Hand-drawn geometry. The wobble is seeded, so a shape looks the same on every render. */
export function jitter(seed: number, amount: number): number {
  const s = Math.sin(seed * 12.9898 + 78.233) * 43758.5453;
  return (s - Math.floor(s) - 0.5) * 2 * amount;
}

/** A slightly wonky rectangle. Corners stay within `amount` px, so bar lengths still read true. */
export function sketchRect(x: number, y: number, w: number, h: number, seed: number, amount = 1.2): string {
  const j = (n: number) => jitter(seed * 31 + n, amount);
  const p = [[x + j(1), y], [x + w + j(2), y], [x + w + j(3), y + h], [x + j(4), y + h]];
  const mid = (a: number[], b: number[], n: number) => `${(a[0] + b[0]) / 2 + j(n)} ${(a[1] + b[1]) / 2 + j(n + 1)}`;
  return `M${p[0].join(" ")} Q${mid(p[0], p[1], 5)} ${p[1].join(" ")} Q${mid(p[1], p[2], 7)} ${p[2].join(" ")} `
    + `Q${mid(p[2], p[3], 9)} ${p[3].join(" ")} Q${mid(p[3], p[0], 11)} ${p[0].join(" ")}Z`;
}

interface PathContext {
  moveTo(x: number, y: number): void;
  lineTo(x: number, y: number): void;
  bezierCurveTo(a: number, b: number, c: number, d: number, x: number, y: number): void;
  closePath(): void;
}

/** d3 curve factory: passes exactly through every data point, with a freehand wobble between them. */
export function curveSketch(context: PathContext) {
  let line = NaN, started = false, count = 0, px = 0, py = 0;
  return {
    areaStart() { line = 0; },
    areaEnd() { line = NaN; },
    lineStart() { started = false; count = 0; },
    lineEnd() {
      if (line || (line !== 0 && count === 1)) context.closePath();
      line = 1 - line;
    },
    point(x: number, y: number) {
      x = +x; y = +y;
      count += 1;
      if (!started) {
        started = true;
        if (line) context.lineTo(x, y); else context.moveTo(x, y);
      } else {
        const a = Math.min(2.5, Math.hypot(x - px, y - py) / 14);
        context.bezierCurveTo(px + (x - px) / 3, py + (y - py) / 3 + jitter(count, a),
          px + ((x - px) * 2) / 3, py + ((y - py) * 2) / 3 + jitter(count + 50, a), x, y);
      }
      px = x; py = y;
    },
  };
}
