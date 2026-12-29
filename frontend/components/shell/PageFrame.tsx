"use client";
import Sidebar from "./Sidebar";

/** Sidebar + scrolling page body, used by Analytics and Data. */
export default function PageFrame({ title, subtitle, actions, children }: {
  title: string; subtitle?: string; actions?: React.ReactNode; children: React.ReactNode;
}) {
  return (
    <div className="flex h-screen overflow-hidden">
      <div className="hidden md:block"><Sidebar /></div>
      <main className="min-w-0 flex-1 overflow-y-auto bg-grid">
        <div className="mx-auto w-full max-w-6xl px-5 py-6">
          <header className="mb-6 flex flex-wrap items-end gap-3">
            <div className="min-w-0 flex-1">
              <h1 className="font-hand text-[30px] font-bold leading-tight text-fg">{title}</h1>
              {subtitle && <p className="mt-0.5 text-[13.5px] text-fg-muted">{subtitle}</p>}
            </div>
            {actions}
          </header>
          {children}
        </div>
      </main>
    </div>
  );
}

export function Panel({ title, hint, children, className = "", actions }: {
  title: string; hint?: string; children: React.ReactNode; className?: string; actions?: React.ReactNode;
}) {
  return (
    <section className={`rounded-xl border border-line bg-surface-1 p-4 ${className}`}>
      <div className="mb-3 flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <h2 className="font-hand text-[17px] font-semibold text-fg">{title}</h2>
          {hint && <p className="text-[12px] text-fg-subtle">{hint}</p>}
        </div>
        {actions}
      </div>
      {children}
    </section>
  );
}

export function Stat({ label, value, detail, tone }: { label: string; value: string | number; detail?: string; tone?: "bad" | "ok" }) {
  return (
    <div className="rounded-xl border border-line bg-surface-1 px-4 py-3">
      <p className="text-[12px] text-fg-subtle">{label}</p>
      <p className={`mt-1 font-mono text-[22px] font-semibold tabular tracking-tight ${tone === "bad" ? "text-bad" : tone === "ok" ? "text-ok" : "text-fg"}`}>{value}</p>
      {detail && <p className="mt-0.5 text-[11.5px] text-fg-subtle">{detail}</p>}
    </div>
  );
}
