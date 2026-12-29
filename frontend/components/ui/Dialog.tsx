"use client";
import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { Button, Spinner } from "./Button";

export const fieldClass = "h-9 w-full rounded-lg border border-line bg-ink px-2.5 text-[13.5px] text-fg outline-none placeholder:text-fg-subtle focus:border-accent";

/** "Borough Targets" -> borough_targets: table and column names as the database wants them, while typing. */
export const asName = (text: string) => text.toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^[0-9_]+/, "");

/** Modal on the native <dialog>: focus stays inside and Escape closes it. */
export function Dialog({ title, onClose, children, wide }: {
  title: string; onClose: () => void; children: React.ReactNode; wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (!ref.current?.open) ref.current?.showModal();
    // showModal focuses the first button (Close); typing should go to the first field.
    ref.current?.querySelector<HTMLElement>("input:not([type=file]), select")?.focus();
  }, []);
  return (
    <dialog ref={ref} aria-label={title} onCancel={(e) => { e.preventDefault(); onClose(); }}
      className={`w-[calc(100vw-2rem)] ${wide ? "max-w-2xl" : "max-w-md"} max-h-[85vh] overflow-y-auto rounded-lg border border-line-strong bg-surface-1 p-5 text-fg shadow-sketch-lg backdrop:bg-black/40`}>
      <div className="mb-3 flex items-center gap-2">
        <h2 className="min-w-0 flex-1 break-words font-hand text-[20px] font-bold">{title}</h2>
        <Button size="icon" aria-label="Close" onClick={onClose}><X size={16} /></Button>
      </div>
      {children}
    </dialog>
  );
}

export function ErrorNote({ children }: { children: React.ReactNode }) {
  return <p role="alert" className="rounded-lg border border-bad/30 bg-bad/5 px-3 py-2 text-[13px] text-bad">{children}</p>;
}

/** One-form dialog: runs `action` on submit, shows its error, closes when it succeeds. */
export function FormDialog({ title, submit, danger, disabled, onClose, action, children, wide }: {
  title: string; submit: string; danger?: boolean; disabled?: boolean; onClose: () => void;
  action: () => Promise<unknown>; children: React.ReactNode; wide?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(e: React.FormEvent) {
    e.preventDefault();
    if (busy || disabled) return;
    setBusy(true);
    setError(null);
    try { await action(); onClose(); } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }
  return (
    <Dialog title={title} onClose={onClose} wide={wide}>
      <form onSubmit={run} className="grid gap-3">
        {children}
        {error && <ErrorNote>{error}</ErrorNote>}
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="solid" disabled={busy || disabled} className={danger ? "!bg-bad !text-surface-1" : ""}>
            {busy && <Spinner size={12} />} {submit}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
