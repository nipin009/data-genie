import { forwardRef, type ButtonHTMLAttributes } from "react";

type Variant = "ghost" | "outline" | "solid" | "subtle";

const STYLES: Record<Variant, string> = {
  ghost: "text-fg-muted hover:bg-surface-2 hover:text-fg",
  outline: "border border-line text-fg-muted hover:border-line-strong hover:bg-surface-2 hover:text-fg",
  solid: "bg-accent text-accent-ink hover:brightness-110 font-semibold",
  subtle: "bg-surface-2 text-fg-muted hover:bg-surface-3 hover:text-fg",
};

/** Forwards its ref: Radix menus position themselves from the trigger element. */
export const Button = forwardRef<HTMLButtonElement,
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: "xs" | "sm" | "icon" }>(function Button(
  { variant = "ghost", className = "", size = "sm", ...props }, ref) {
  const sizing = size === "xs" ? "h-7 px-2 text-[12px] gap-1" : size === "icon" ? "h-8 w-8 justify-center" : "h-8 px-2.5 text-[13px] gap-1.5";
  return (
    <button ref={ref} type="button" {...props}
      className={`inline-flex shrink-0 items-center rounded-lg transition-colors outline-none focus-visible:ring-2 focus-visible:ring-accent/50 disabled:pointer-events-none disabled:opacity-45 ${sizing} ${STYLES[variant]} ${className}`} />
  );
});

export function Badge({ children, tone = "muted", className = "", title }:
  { children: React.ReactNode; tone?: "muted" | "accent" | "ok" | "warn" | "bad"; className?: string; title?: string }) {
  const tones = {
    muted: "border-line text-fg-subtle", accent: "border-accent/30 bg-accent/10 text-accent-fg",
    ok: "border-ok/30 bg-ok/10 text-ok", warn: "border-warn/30 bg-warn/10 text-warn", bad: "border-bad/30 bg-bad/10 text-bad",
  } as const;
  return <span title={title} className={`inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 font-mono text-[10.5px] leading-none ${tones[tone]} ${className}`}>{children}</span>;
}

export function Spinner({ size = 14, className = "" }: { size?: number; className?: string }) {
  return <span style={{ width: size, height: size }} className={`inline-block animate-spin rounded-full border-2 border-line-strong border-t-accent ${className}`} aria-hidden />;
}
