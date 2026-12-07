"use client";
import type { ChatMessage } from "../lib/types";
import ChartView from "./ChartView";

export default function ChatMessageView({ msg, conversationId, onResolved, onSwitchView, onFeedback }: {
  msg: ChatMessage; conversationId: string;
  onResolved: (m: ChatMessage) => void; onSwitchView: (id: string, v: "chart" | "table") => void;
  onFeedback?: (messageId: string, rating: "up" | "down") => void;
}) {
  if (msg.role === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] rounded-2xl rounded-br-sm bg-sky-600 px-4 py-2 text-sm">{msg.content}</div>
      </div>
    );
  }
  const showChart = (msg.rows?.length || 0) > 0 && msg.columns?.length &&
    ["bar", "line", "pie"].includes(msg.chart?.type || "");
  return (
    <div className="flex justify-start">
      <div className="max-w-[94%]">
        <p className="whitespace-pre-wrap text-sm leading-7 text-slate-100">{msg.content}</p>
        {showChart && <ChartView chartType={msg.chart?.type || "bar"} x={msg.chart?.x} y={msg.chart?.y} columns={msg.columns || []} rows={msg.rows || []} />}
        {msg.feedbackMessageId && onFeedback && (
          <div className="mt-2 flex items-center gap-1 text-xs text-slate-500">
            {msg.model && <span className="mr-2 rounded border border-slate-700 px-1.5 py-0.5 text-[10px] text-slate-400" title="Model that answered">{msg.model.replace(":", " · ")}</span>}
            <span>Was this useful?</span>
            <button aria-label="Helpful response" onClick={() => onFeedback(msg.feedbackMessageId!, "up")}
              className={`rounded px-1.5 py-0.5 hover:bg-slate-800 ${msg.feedbackRating === "up" ? "bg-emerald-500/20 text-emerald-300" : "hover:text-slate-300"}`}>👍</button>
            <button aria-label="Unhelpful response" onClick={() => onFeedback(msg.feedbackMessageId!, "down")}
              className={`rounded px-1.5 py-0.5 hover:bg-slate-800 ${msg.feedbackRating === "down" ? "bg-red-500/20 text-red-300" : "hover:text-slate-300"}`}>👎</button>
          </div>
        )}
      </div>
    </div>
  );
}
