"use client";
import * as Menu from "@radix-ui/react-dropdown-menu";
import { Check, ChevronDown, Cloud, Cpu } from "lucide-react";
import type { ModelOption, ModelProvider } from "../../lib/types";

/** Local model or hosted Gemini, per question. Unusable options are listed, disabled, with the reason. */
export default function ModelPicker({ models, value, disabled, onChange }: {
  models: ModelOption[]; value?: ModelProvider; disabled?: boolean; onChange: (id: ModelProvider) => void;
}) {
  const current = models.find((m) => m.id === value);
  if (!models.length) return null;
  const Icon = current?.id === "ollama" ? Cpu : Cloud;
  return (
    <Menu.Root>
      <Menu.Trigger disabled={disabled} aria-label="Choose a model"
        className="flex h-8 max-w-60 items-center gap-1.5 rounded-lg px-2 text-[12.5px] font-medium text-fg-muted outline-none transition-colors hover:bg-surface-2 hover:text-fg disabled:opacity-50 data-[state=open]:bg-surface-2 data-[state=open]:text-fg">
        <Icon size={14} className="shrink-0" />
        <span className="truncate font-mono text-[12px]">{current ? current.model : "No model available"}</span>
        <ChevronDown size={13} className="shrink-0 opacity-60" />
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Content side="top" align="start" sideOffset={8}
          className="z-50 w-80 animate-rise rounded-xl border border-line-strong bg-surface-1 p-1 shadow-sketch-lg">
          <Menu.Label className="px-2.5 pb-1.5 pt-2 text-[13px] font-semibold text-fg-subtle">Model that writes the SQL</Menu.Label>
          {models.map((m) => {
            const local = m.id === "ollama";
            return (
              <Menu.Item key={m.id} disabled={!m.available} onSelect={() => onChange(m.id)}
                className="flex cursor-default items-start gap-2.5 rounded-lg px-2.5 py-2 outline-none data-[disabled]:opacity-45 data-[highlighted]:bg-surface-2">
                <span className="mt-0.5 text-fg-muted">{local ? <Cpu size={15} /> : <Cloud size={15} />}</span>
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-1.5 text-[13px] font-medium text-fg">
                    {local ? "Local" : "Gemini"} <span className="truncate font-mono text-[11.5px] font-normal text-fg-muted">{m.model}</span>
                    {local && <span className="rounded bg-ok/15 px-1 text-[10px] font-medium text-ok">free</span>}
                  </span>
                  <span className="block text-[11.5px] leading-snug text-fg-subtle">
                    {!m.available && m.reason ? m.reason
                      : local ? "Runs on this computer; your question and schema stay here."
                        : "Hosted by Google: the question, the schema and rows of the queries it tries are sent to Gemini. Your own tables' rows never are."}
                  </span>
                </span>
                {m.id === value && <Check size={15} className="mt-0.5 text-accent-fg" aria-label="selected" />}
              </Menu.Item>
            );
          })}
        </Menu.Content>
      </Menu.Portal>
    </Menu.Root>
  );
}
