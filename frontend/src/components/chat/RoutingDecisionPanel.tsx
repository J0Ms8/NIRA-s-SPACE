"use client";

import { useState } from "react";
import type { RoutingDecision } from "@/types/api";

export function RoutingDecisionPanel({
  decision,
  defaultExpanded = false,
}: {
  decision: RoutingDecision;
  defaultExpanded?: boolean;
}) {
  const [expanded, setExpanded] = useState(defaultExpanded);

  return (
    <div className="rounded-xl border border-[#EAB04D]/30 bg-[#17191F]/90 text-xs">
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        className="w-full flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-left hover:bg-[#252832]/50 transition-colors rounded-xl"
      >
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded border border-[#EAB04D]/45 bg-[#EAB04D]/12 px-1.5 py-0.5 font-mono text-[10px] uppercase text-[#FFD27A]">
            nira-auto
          </span>
          <span className="font-mono text-[#F4F5F7]">
            {decision.selected_model ?? "unresolved"}
          </span>
          {decision.runtime && (
            <span className="font-mono text-[11px] text-[#A8ADB7]">
              ({decision.runtime})
            </span>
          )}
          <span className="rounded border border-[#252832] bg-[#08090C]/70 px-1.5 py-0.5 font-mono text-[10px] text-[#F4F5F7]">
            {decision.intent}
          </span>
          <span className="rounded border border-[#252832] bg-[#08090C]/70 px-1.5 py-0.5 font-mono text-[10px] text-[#A8ADB7]">
            {decision.complexity}
          </span>
          {decision.fallback?.occurred && (
            <span className="rounded border border-amber-700/60 bg-amber-950/60 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
              fallback
            </span>
          )}
        </div>
        <span className="text-[11px] text-[#EAB04D]">
          {expanded ? "Hide reason" : "Why this model?"}
        </span>
      </button>

      {expanded && (
        <div className="border-t border-[#252832] px-3 py-2.5 space-y-2 text-[#A8ADB7]">
          <p className="text-xs text-[#F4F5F7]">{decision.selection_reason}</p>

          {!decision.execution_supported && decision.unsupported_reason && (
            <div className="rounded border border-rose-800/60 bg-rose-950/40 px-2.5 py-1.5 text-rose-200">
              Unsupported: {decision.unsupported_reason}
            </div>
          )}

          {decision.fallback?.occurred && (
            <div className="rounded border border-amber-800/60 bg-amber-950/30 px-2.5 py-1.5 text-amber-200">
              Fallback:{" "}
              <code className="font-mono">
                {decision.fallback.original_model_id ?? "—"}
              </code>{" "}
              →{" "}
              <code className="font-mono">
                {decision.fallback.fallback_model_id ?? "—"}
              </code>
              {decision.fallback.reason ? ` (${decision.fallback.reason})` : ""}
            </div>
          )}

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 text-[11px] text-[#A8ADB7]">
            <div>
              <span className="text-[#A8ADB7]/75">Task / Engine:</span>{" "}
              <span className="font-mono text-[#F4F5F7]">
                {decision.task_type} · {decision.decision_engine} (
                {decision.classification_method})
              </span>
            </div>
            <div>
              <span className="text-[#A8ADB7]/75">Decision Latency:</span>{" "}
              <span className="font-mono text-[#F4F5F7]">
                {decision.decision_latency_ms !== null
                  ? `${decision.decision_latency_ms.toFixed(1)} ms`
                  : "—"}
              </span>{" "}
              <span className="text-[#A8ADB7]/75">
                ({decision.decision_latency_source})
              </span>
            </div>
          </div>

          {decision.required_capabilities.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] text-[#A8ADB7]/75">Capabilities:</span>
              {decision.required_capabilities.map((cap) => (
                <span
                  key={cap}
                  className="rounded border border-[#252832] bg-[#08090C]/70 px-1.5 py-0.5 font-mono text-[10px] text-[#F4F5F7]"
                >
                  {cap}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
