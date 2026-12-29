"use client";
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";
import { ArrowUp, Pencil, Square } from "lucide-react";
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
    <div className="rounded-2xl border border-line-strong bg-surface-1 shadow-sketch transition focus-within:border-accent focus-within:shadow-sketch-lg">
      <div className="flex items-start gap-2 px-3 pt-3">
        <Pencil size={17} aria-hidden className={`ml-1 mt-1 shrink-0 text-accent-fg transition-transform ${value.length % 2 ? "-rotate-12" : "rotate-6"}`} />
        <textarea ref={area} value={value} rows={1} autoFocus maxLength={2000}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              if (!busy) onSend();
            }
          }}
          placeholder={placeholder} aria-label="Ask a question about your data"
          className="max-h-[200px] min-h-[24px] flex-1 resize-none bg-transparent text-[15.5px] leading-6 text-fg outline-none placeholder:text-fg-subtle" />
      </div>
      <div className="flex items-center gap-2 px-4 pb-2.5 pt-1">
        <ModelPicker models={models} value={model} onChange={onModel} disabled={busy} />
        <span className="ml-auto hidden text-[12px] text-fg-subtle sm:block">↵ send · ⇧↵ new line</span>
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
