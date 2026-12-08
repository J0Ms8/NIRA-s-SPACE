"use client";

import { useCallback, useEffect, useState } from "react";
import { RequireAuth } from "@/context/AuthContext";
import { ApiError, niraApi } from "@/lib/api";
import type {
  MediaUsageValue,
  UsageOperationRecord,
  UsageSummaryResponse,
} from "@/types/api";

function formatNumber(val: number | null | undefined): string {
  if (val === null || val === undefined) return "—";
  return val.toLocaleString();
}

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function formatMediaUsage(media: MediaUsageValue | null | undefined): string {
  if (!media) return "—";
  const entries = Object.entries(media).filter(
    ([, v]) => v !== null && v !== undefined && v !== ""
  );
  if (entries.length === 0) return "—";
  return entries.map(([k, v]) => `${k}: ${String(v)}`).join(", ");
}

function resolveOpTokens(op: UsageOperationRecord) {
  return {
    prompt: op.prompt_tokens ?? op.tokens?.prompt_tokens ?? null,
    completion: op.completion_tokens ?? op.tokens?.completion_tokens ?? null,
    total: op.total_tokens ?? op.tokens?.total_tokens ?? null,
    cached: op.cached_tokens ?? op.tokens?.cached_tokens ?? null,
    reasoning: op.reasoning_tokens ?? op.tokens?.reasoning_tokens ?? null,
  };
}

function qualityBadgeClass(quality: string | null | undefined): string {
  const q = (quality ?? "unavailable").toLowerCase();
  if (q === "measured") {
    return "border-cyan-800/60 bg-cyan-950/60 text-cyan-300";
  }
  if (q === "estimated") {
    return "border-amber-800/60 bg-amber-950/60 text-amber-300";
  }
  return "border-zinc-700 bg-zinc-900 text-zinc-400";
}

function UsageContent() {
  const [summary, setSummary] = useState<UsageSummaryResponse | null>(null);
  const [operations, setOperations] = useState<UsageOperationRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadUsage = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    const [sumRes, opsRes] = await Promise.allSettled([
      niraApi.getUsageSummary(),
      niraApi.getUsageOperations(),
    ]);

    const errs: string[] = [];
    if (sumRes.status === "fulfilled") {
      setSummary(sumRes.value);
    } else {
      errs.push(
        `Summary: ${
          sumRes.reason instanceof ApiError ? sumRes.reason.detail : "unavailable"
        }`
      );
    }

    if (opsRes.status === "fulfilled") {
      setOperations(opsRes.value);
    } else {
      errs.push(
        `Operations: ${
          opsRes.reason instanceof ApiError ? opsRes.reason.detail : "unavailable"
        }`
      );
    }

    if (errs.length > 0) setErrorMsg(errs.join(" · "));
    setLoading(false);
  }, []);

  useEffect(() => {
    void loadUsage();
  }, [loadUsage]);

  const totalOperations =
    summary?.operations ?? summary?.total_operations ?? null;
  const promptTokens =
    summary?.tokens?.prompt_tokens ?? summary?.prompt_tokens ?? null;
  const completionTokens =
    summary?.tokens?.completion_tokens ?? summary?.completion_tokens ?? null;
  const totalTokens =
    summary?.tokens?.total_tokens ?? summary?.total_tokens ?? null;
  const cachedTokens =
    summary?.tokens?.cached_tokens ?? summary?.cached_tokens ?? null;
  const reasoningTokens =
    summary?.tokens?.reasoning_tokens ?? summary?.reasoning_tokens ?? null;

  return (
    <div className="max-w-6xl space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800 pb-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-zinc-100">
            Technical Usage & Metering
          </h1>
          <p className="mt-1 text-sm text-zinc-400">
            Verified execution telemetry: operations, token counts, media usage, measurement quality, and external correlation IDs.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadUsage()}
          disabled={loading}
          className="rounded-lg border border-zinc-700 bg-zinc-900 px-4 py-2 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
        >
          {loading ? "Refreshing..." : "Refresh Telemetry"}
        </button>
      </div>

      {errorMsg && (
        <div className="rounded-xl border border-rose-800/70 bg-rose-950/40 p-3.5 text-sm text-rose-200">
          {errorMsg}
        </div>
      )}

      {/* Technical Summary Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs uppercase tracking-wider text-zinc-500">
            Operations
          </p>
          <p className="mt-2 font-mono text-2xl font-semibold text-zinc-100">
            {formatNumber(totalOperations)}
          </p>
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs uppercase tracking-wider text-zinc-500">
            Total Tokens
          </p>
          <p className="mt-2 font-mono text-2xl font-semibold text-cyan-300">
            {formatNumber(totalTokens)}
          </p>
          <p className="mt-1 font-mono text-[11px] text-zinc-500">
            In: {formatNumber(promptTokens)} · Out: {formatNumber(completionTokens)}
          </p>
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs uppercase tracking-wider text-zinc-500">
            Cached Tokens
          </p>
          <p className="mt-2 font-mono text-2xl font-semibold text-zinc-100">
            {formatNumber(cachedTokens)}
          </p>
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs uppercase tracking-wider text-zinc-500">
            Reasoning Tokens
          </p>
          <p className="mt-2 font-mono text-2xl font-semibold text-zinc-100">
            {formatNumber(reasoningTokens)}
          </p>
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs uppercase tracking-wider text-zinc-500">
            Media Usage
          </p>
          <p className="mt-2 font-mono text-xs text-zinc-200 break-words">
            {formatMediaUsage(summary?.media_usage)}
          </p>
        </div>
      </div>

      {/* Measurement Quality Breakdown */}
      {summary?.measurement_quality && (
        <section className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 flex flex-wrap items-center gap-3">
          <span className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
            Measurement Quality:
          </span>
          {typeof summary.measurement_quality === "string" ? (
            <span
              className={`rounded border px-2 py-0.5 font-mono text-xs uppercase ${qualityBadgeClass(
                summary.measurement_quality
              )}`}
            >
              {summary.measurement_quality}
            </span>
          ) : (
            Object.entries(summary.measurement_quality).map(([k, count]) => (
              <span
                key={k}
                className={`rounded border px-2 py-0.5 font-mono text-xs uppercase ${qualityBadgeClass(
                  k
                )}`}
              >
                {k}: {count}
              </span>
            ))
          )}
        </section>
      )}

      {/* Operation History Table */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
          Operation History
        </h2>
        <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
              <tr>
                <th className="px-4 py-3">Timestamp</th>
                <th className="px-4 py-3">Operation</th>
                <th className="px-4 py-3">Model</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Quality</th>
                <th className="px-4 py-3">Tokens (P / C / Cached / Rsn)</th>
                <th className="px-4 py-3">Media Usage</th>
                <th className="px-4 py-3">Correlation IDs</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/80">
              {operations.map((op, idx) => {
                const tok = resolveOpTokens(op);
                return (
                  <tr key={op.execution_id ?? op.id ?? idx}>
                    <td className="px-4 py-3 text-xs text-zinc-400 whitespace-nowrap">
                      {formatDate(op.created_at)}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-cyan-300">
                      {op.operation_type}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-200">
                      {op.model_id ?? "—"}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs">
                      <span
                        className={`rounded border px-1.5 py-0.5 uppercase ${
                          op.status === "completed" || op.status === "success"
                            ? "border-emerald-800/60 bg-emerald-950/60 text-emerald-300"
                            : op.status === "cancelled"
                              ? "border-amber-800/60 bg-amber-950/60 text-amber-300"
                              : "border-rose-800/60 bg-rose-950/60 text-rose-300"
                        }`}
                      >
                        {op.status}
                      </span>
                    </td>
                    <td className="px-4 py-3">
                      <span
                        className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${qualityBadgeClass(
                          op.measurement_quality
                        )}`}
                      >
                        {op.measurement_quality ?? "unavailable"}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-200 whitespace-nowrap">
                      {formatNumber(tok.prompt)} / {formatNumber(tok.completion)} /{" "}
                      {formatNumber(tok.cached)} / {formatNumber(tok.reasoning)}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-400">
                      {formatMediaUsage(op.media_usage)}
                    </td>
                    <td className="px-4 py-3 font-mono text-[11px] text-zinc-400 space-y-0.5">
                      <div>exec: {op.execution_id ?? "—"}</div>
                      <div>ext: {op.external_operation_id ?? "—"}</div>
                    </td>
                  </tr>
                );
              })}
              {!loading && operations.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-xs text-zinc-500">
                    No usage operations recorded yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

export default function UsagePage() {
  return (
    <RequireAuth>
      <UsageContent />
    </RequireAuth>
  );
}
