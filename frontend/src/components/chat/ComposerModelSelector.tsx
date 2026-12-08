"use client";

import { useEffect, useRef, useState } from "react";
import { getVerifiedCapabilitiesList } from "@/lib/model-utils";
import type { ModelPublicResponse } from "@/types/api";

interface ComposerModelSelectorProps {
  mode: "auto" | "manual";
  selectedModelId: string;
  models: ModelPublicResponse[];
  disabled?: boolean;
  onSelectAuto: () => void;
  onSelectModel: (modelId: string) => void;
}

export function ComposerModelSelector({
  mode,
  selectedModelId,
  models,
  disabled = false,
  onSelectAuto,
  onSelectModel,
}: ComposerModelSelectorProps) {
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement | null>(null);

  const selectedModel =
    models.find((m) => m.model_id === selectedModelId) ?? null;

  useEffect(() => {
    if (!open) return;

    function handleMouseDown(e: MouseEvent) {
      if (
        containerRef.current &&
        !containerRef.current.contains(e.target as Node)
      ) {
        setOpen(false);
      }
    }

    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setOpen(false);
      }
    }

    document.addEventListener("mousedown", handleMouseDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleMouseDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  const triggerLabel =
    mode === "auto"
      ? "NIRA Auto"
      : selectedModel?.name ??
        (selectedModelId || "No manual model");

  return (
    <div ref={containerRef} className="sm:relative">
      <button
        type="button"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label="Model selector"
        onClick={() => setOpen((prev) => !prev)}
        className={`inline-flex items-center gap-2 rounded-xl border px-3 py-1.5 text-xs transition-colors disabled:opacity-50 ${
          mode === "auto"
            ? "border-[#EAB04D]/40 bg-[#252832]/90 text-[#FFD27A] hover:border-[#EAB04D]/70"
            : selectedModel
              ? "border-[#252832] bg-[#252832]/90 text-[#F4F5F7] hover:border-[#EAB04D]/55"
              : "border-amber-700/60 bg-amber-950/30 text-amber-200 hover:border-amber-600/80"
        }`}
      >
        <span
          aria-hidden="true"
          className={`h-2 w-2 rounded-full shrink-0 ${
            mode === "auto"
              ? "bg-[#EAB04D] shadow-[0_0_8px_rgba(234,176,77,0.65)]"
              : selectedModel
                ? "bg-emerald-400"
                : "bg-amber-400"
          }`}
        />
        <span className="truncate max-w-[130px] sm:max-w-[200px] font-medium">
          {triggerLabel}
        </span>
        <svg
          aria-hidden="true"
          viewBox="0 0 16 16"
          fill="none"
          className={`h-3.5 w-3.5 shrink-0 text-[#A8ADB7] transition-transform ${
            open ? "rotate-180 text-[#FFD27A]" : ""
          }`}
        >
          <path
            d="M4 10L8 6L12 10"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      </button>

      {open && (
        <div
          role="listbox"
          aria-label="Model options"
          className="absolute bottom-full left-2 right-2 sm:left-auto sm:right-0 mb-2 z-40 sm:w-[22rem] rounded-2xl border border-[#252832] bg-[#17191F] shadow-[0_18px_48px_rgba(0,0,0,0.72)] overflow-hidden"
        >
          <div className="p-2 space-y-2 max-h-[min(60vh,420px)] overflow-y-auto">
            {/* Auto Mode Entry */}
            <button
              type="button"
              role="option"
              aria-selected={mode === "auto"}
              data-option-kind="auto"
              onClick={() => {
                onSelectAuto();
                setOpen(false);
              }}
              className={`w-full rounded-xl border px-3 py-2.5 text-left transition-colors ${
                mode === "auto"
                  ? "border-[#EAB04D]/55 bg-[#252832] text-[#F4F5F7]"
                  : "border-transparent bg-[#08090C]/40 text-[#F4F5F7] hover:bg-[#252832]/65"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                  <span className="h-2 w-2 rounded-full bg-[#EAB04D] shrink-0" />
                  <span className="text-xs font-semibold text-[#FFD27A]">
                    NIRA Auto
                  </span>
                  <span className="rounded border border-[#EAB04D]/40 bg-[#EAB04D]/10 px-1.5 py-0.5 font-mono text-[10px] text-[#FFD27A]">
                    nira-auto
                  </span>
                </div>
                {mode === "auto" && (
                  <span className="text-[11px] font-medium text-[#EAB04D]">
                    Active
                  </span>
                )}
              </div>
              <p className="mt-1 text-[11px] leading-4 text-[#A8ADB7]">
                Intelligent routing via Laya + capability verification
              </p>
            </button>

            <div className="border-t border-[#252832] pt-2">
              <div className="px-2 pb-1.5 flex items-center justify-between gap-2">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-[#A8ADB7]">
                  Manual · Eligible Models ({models.length})
                </span>
                {mode === "auto" && models.length > 0 && (
                  <span className="text-[10px] text-[#EAB04D]">
                    Switches to Manual
                  </span>
                )}
              </div>

              {models.length > 0 ? (
                <div className="space-y-1">
                  {models.map((m) => {
                    const isSelected =
                      mode === "manual" && selectedModelId === m.model_id;
                    const caps = getVerifiedCapabilitiesList(m);
                    const shownCaps = caps.slice(0, 4);
                    const extraCapsCount = caps.length - shownCaps.length;
                    const inputMods =
                      m.modalities?.input?.length > 0
                        ? m.modalities.input.join("/")
                        : "text";
                    const outputMods =
                      m.modalities?.output?.length > 0
                        ? m.modalities.output.join("/")
                        : "text";

                    return (
                      <button
                        key={m.model_id}
                        type="button"
                        role="option"
                        aria-selected={isSelected}
                        data-option-kind="manual"
                        data-model-id={m.model_id}
                        onClick={() => {
                          onSelectModel(m.model_id);
                          setOpen(false);
                        }}
                        className={`w-full rounded-xl border px-3 py-2 text-left transition-colors ${
                          isSelected
                            ? "border-[#EAB04D]/55 bg-[#252832]"
                            : "border-transparent hover:border-[#252832] hover:bg-[#252832]/55"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-xs font-medium text-[#F4F5F7]">
                            {m.name}
                          </span>
                          <div className="flex items-center gap-1.5 shrink-0">
                            <span className="rounded border border-[#252832] bg-[#08090C]/70 px-1.5 py-0.5 font-mono text-[10px] text-[#A8ADB7]">
                              {m.runtime}
                            </span>
                            <span className="rounded border border-emerald-700/50 bg-emerald-950/60 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                              available
                            </span>
                            {isSelected && (
                              <span
                                aria-hidden="true"
                                className="text-xs font-semibold text-[#FFD27A]"
                              >
                                ✓
                              </span>
                            )}
                          </div>
                        </div>

                        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px] text-[#A8ADB7]">
                          <span className="font-mono text-[#A8ADB7]">
                            {inputMods} → {outputMods}
                          </span>
                          {shownCaps.map((cap) => (
                            <span
                              key={cap}
                              className="rounded border border-[#252832] bg-[#08090C]/60 px-1.5 py-0.5 font-mono text-[10px] text-[#F4F5F7]/85"
                            >
                              {cap}
                            </span>
                          ))}
                          {extraCapsCount > 0 && (
                            <span className="font-mono text-[10px] text-[#A8ADB7]">
                              +{extraCapsCount}
                            </span>
                          )}
                        </div>
                      </button>
                    );
                  })}
                </div>
              ) : (
                <div className="rounded-xl border border-amber-800/60 bg-amber-950/30 px-3 py-2.5 text-[11px] leading-4 text-amber-200">
                  No routable manual models available right now. Keep{" "}
                  <span className="font-semibold text-[#FFD27A]">NIRA Auto</span>{" "}
                  active or enable a validated model in Model Governance.
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}