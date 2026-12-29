"use client";
import { useState } from "react";
import { Ban, Check, CheckCircle2, TriangleAlert, X } from "lucide-react";
import type { TableChange } from "../../lib/types";
import { Button, Spinner } from "../ui/Button";

/** Approve / Cancel for a proposed change to the user's own table, then what came of it. */
export default function TableChangeCard({ change, onDecide }: {
  change: TableChange;
  onDecide: (decision: "approve" | "reject") => Promise<void>;
}) {
  const [deciding, setDeciding] = useState<"approve" | "reject" | null>(null);

  async function decide(decision: "approve" | "reject") {
    setDeciding(decision);
    try { await onDecide(decision); } finally { setDeciding(null); }
  }

  if (change.status === "pending") {
    return (
      <div role="group" aria-label="Approve this change" className="flex flex-wrap items-center gap-2">
        <Button variant="solid" disabled={deciding !== null} onClick={() => decide("approve")}
          className={change.danger ? "!bg-bad !text-ink" : ""}>
          {deciding === "approve" ? <Spinner /> : <Check size={14} />} {change.button || "Approve"}
        </Button>
        <Button variant="outline" disabled={deciding !== null} onClick={() => decide("reject")}>
          {deciding === "reject" ? <Spinner /> : <X size={14} />} Cancel
        </Button>
      </div>
    );
  }
  if (change.reply) return null;
  const done = { applied: [CheckCircle2, "text-ok"], rejected: [Ban, "text-fg-subtle"], replaced: [Ban, "text-fg-subtle"],
    failed: [TriangleAlert, "text-warn"] } as const;
  const look = done[change.status as keyof typeof done];
  const text = change.result || (change.status === "replaced" ? "Replaced by a newer version below." : "");
  if (!look || !text) return null;
  const Icon = look[0];
  return (
    <p role="status" className={`flex items-start gap-1.5 text-[14px] ${look[1]}`}>
      <Icon size={16} className="mt-0.5 shrink-0" /> <span>{text.replace(/`/g, "")}</span>
    </p>
  );
}
