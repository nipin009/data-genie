"use client";
import { useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import type { DataRefresh } from "../../lib/types";
import { getDataRefresh, startDataRefresh } from "../../lib/api";
import { when } from "../../lib/format";
import { Button } from "../ui/Button";

/** When the live dataset was last synced, with a button to sync now. Shows nothing for a fixed dataset. */
export default function RefreshStatus({ onUpdated }: { onUpdated: () => void }) {
  const [state, setState] = useState<DataRefresh | null>(null);
  const [error, setError] = useState<string | null>(null);
  const updated = useRef(onUpdated);
  updated.current = onUpdated;

  useEffect(() => { getDataRefresh().then(setState).catch(() => setState(null)); }, []);
  useEffect(() => {
    if (!state?.running) return;
    const timer = setInterval(() => {
      getDataRefresh().then((next) => { setState(next); if (!next.running && !next.error) updated.current(); }).catch(() => undefined);
    }, 4000);
    return () => clearInterval(timer);
  }, [state?.running]);

  if (!state?.live) return null;
  async function run() {
    setError(null);
    try { await startDataRefresh(); setState((s) => s && { ...s, running: true, error: null }); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  return (
    <div className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[13px] text-fg-muted">
      <span className="h-2 w-2 rounded-full bg-ok" aria-hidden />
      <span>Live data, last updated {state.last_synced_at ? when(state.last_synced_at) : "never"}
        {state.refresh_hours ? `. Updates every ${state.refresh_hours} hours while the app runs.` : "."}</span>
      <Button size="xs" variant="outline" disabled={state.running} onClick={() => void run()}>
        <RefreshCw size={12} className={state.running ? "animate-spin" : ""} /> {state.running ? "Updating…" : "Update now"}
      </Button>
      {(error || state.error) && <span role="alert" className="text-bad">{error || state.error}</span>}
    </div>
  );
}
