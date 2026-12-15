"use client";
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";
import { ArrowUp, Square } from "lucide-react";
import type { ModelOption, ModelProvider } from "../../lib/types";
import ModelPicker from "./ModelPicker";

export interface ComposerHandle { focus: () => void }

/** Question box: Enter sends, Shift+Enter adds a line; the model picker sits inside, like a query editor's toolbar. */
const Composer = forwardRef<ComposerHandle, {
  value: string; onChange: (v: string) => void; onSend: () => void; onStop: () => void; busy: boolean;
  models: ModelOption[]; model?: ModelProvider; onModel: (m: ModelProvider) => void; placeholder: string;
}>(function Composer({ value, onChange, onSend, onStop, busy, models, model, onModel, placeholder }, ref) {
  const area = useRef<HTMLTextAreaElement>(null);
  useImperativeHandle(ref, () => ({ focus: () => area.current?.focus() }));
  useEffect(() => {
    const el = area.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [value]);

  return (
    <div className="rounded-2xl border border-line-strong bg-surface-1 shadow-lg shadow-black/5 transition-colors focus-within:border-accent/60">
      <div className="flex items-start gap-2 px-3 pt-3">
        <span className="mt-[3px] select-none font-mono text-[13px] font-semibold text-accent-fg">&gt;</span>
        <textarea ref={area} value={value} rows={1} autoFocus maxLength={2000}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              if (!busy) onSend();
            }
          }}
          placeholder={placeholder} aria-label="Ask a question about your data"
          className="max-h-[200px] min-h-[24px] flex-1 resize-none bg-transparent text-[14.5px] leading-6 text-fg outline-none placeholder:text-fg-subtle" />
      </div>
      <div className="flex items-center gap-2 px-2 pb-2 pt-1">
        <ModelPicker models={models} value={model} onChange={onModel} disabled={busy} />
        <span className="ml-auto hidden font-mono text-[10.5px] text-fg-subtle sm:block">↵ send · ⇧↵ new line</span>
        {busy ? (
          <button type="button" onClick={onStop} aria-label="Stop"
            className="flex h-8 w-8 items-center justify-center rounded-lg bg-fg text-ink hover:opacity-90"><Square size={12} fill="currentColor" /></button>
        ) : (
          <button type="button" onClick={onSend} disabled={!value.trim()} aria-label="Send"
            className="flex h-8 w-8 items-center justify-center rounded-lg bg-accent text-accent-ink transition hover:brightness-110 disabled:opacity-35"><ArrowUp size={16} strokeWidth={2.5} /></button>
        )}
      </div>
    </div>
  );
});

export default Composer;
