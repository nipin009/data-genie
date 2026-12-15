/** Save a rendered Recharts chart as a PNG (2x), keeping the theme's colors and background. */
export async function chartToPng(container: HTMLElement, filename: string): Promise<void> {
  const svg = container.querySelector("svg.recharts-surface") as SVGSVGElement | null;
  if (!svg) throw new Error("No chart to export.");
  const { width, height } = svg.getBoundingClientRect();
  const clone = svg.cloneNode(true) as SVGSVGElement;
  // Theme colors come from CSS; copy the computed values onto the clone so the file is self-contained.
  const source = svg.querySelectorAll<SVGElement>("text, line, path, rect, circle");
  const target = clone.querySelectorAll<SVGElement>("text, line, path, rect, circle");
  source.forEach((el, i) => {
    const cs = getComputedStyle(el);
    const t = target[i];
    if (!t) return;
    t.setAttribute("fill", cs.fill);
    t.setAttribute("stroke", cs.stroke);
    if (el.tagName === "text") t.setAttribute("style", `font-family:${cs.fontFamily};font-size:${cs.fontSize}`);
  });
  clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  clone.setAttribute("width", String(width));
  clone.setAttribute("height", String(height));
  const data = new XMLSerializer().serializeToString(clone);
  const img = new Image();
  img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(data)}`;
  await img.decode();
  const scale = 2;
  const canvas = document.createElement("canvas");
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas is not available.");
  ctx.fillStyle = getComputedStyle(container).backgroundColor !== "rgba(0, 0, 0, 0)"
    ? getComputedStyle(container).backgroundColor : `rgb(${getComputedStyle(document.documentElement).getPropertyValue("--surface-1")})`;
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.scale(scale, scale);
  ctx.drawImage(img, 0, 0, width, height);
  const blob: Blob | null = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
  if (!blob) throw new Error("Could not create the image.");
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
