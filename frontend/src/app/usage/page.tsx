"use client";

import { useCallback, useEffect, useState } from "react";
import { RequireAuth } from "@/context/AuthContext";
import { ApiError, niraApi } from "@/lib/api";
import type {
  OperationUsageItem,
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

function formatMediaUsage(
  media: Record<string, number | string | boolean | null> | null | undefined
): string {
  if (!media) return "—";
  const entries = Object.entries(media).filter(
    ([, v]) => v !== null && v !== undefined && v !== 0 && v !== ""
  );
  if (entries.length === 0) return "—";
  return entries.map(([k, v]) => `${k}: ${String(v)}`).join(", ");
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
  const [operations, setOperations] = useState<OperationUsageItem[]>([]);
  const [totalOpsCount, setTotalOpsCount] = useState<number>(0);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadUsage = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    const [sumRes, opsRes] = await Promise.allSettled([
      niraApi.getUsageSummary(),
      niraApi.getUsageOperations({ limit: 50, offset: 0 }),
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
      setOperations(opsRes.value.items);
      setTotalOpsCount(opsRes.value.total);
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

  const modelEntries = summary ? Object.entries(summary.by_model) : [];
  const qualityEntries = summary
    ? Object.entries(summary.by_measurement_quality)
    : [];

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
            {formatNumber(summary?.total_operations)}
          </p>
          {summary && (
            <p className="mt-1 font-mono text-[11px] text-zinc-400">
              ok {summary.completed_operations} · fail {summary.failed_operations} · cancel{" "}
              {summary.cancelled_operations}
            </p>
          )}
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs uppercase tracking-wider text-zinc-500">
            Total Tokens
          </p>
          <p className="mt-2 font-mono text-2xl font-semibold text-cyan-300">
            {formatNumber(summary?.total_tokens)}
          </p>
          <p className="mt-1 font-mono text-[11px] text-zinc-500">
            In: {formatNumber(summary?.prompt_tokens)} · Out:{" "}
            {formatNumber(summary?.completion_tokens)}
          </p>
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs uppercase tracking-wider text-zinc-500">
            Cached Tokens
          </p>
          <p className="mt-2 font-mono text-2xl font-semibold text-zinc-100">
            {formatNumber(summary?.cached_tokens)}
          </p>
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs uppercase tracking-wider text-zinc-500">
            Reasoning Tokens
          </p>
          <p className="mt-2 font-mono text-2xl font-semibold text-zinc-100">
            {formatNumber(summary?.reasoning_tokens)}
          </p>
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <p className="text-xs uppercase tracking-wider text-zinc-500">
            Media Totals
          </p>
          <p className="mt-2 font-mono text-xs text-zinc-200 break-words">
            {formatMediaUsage(summary?.media_totals)}
          </p>
        </div>
      </div>

      {/* Measurement Quality Breakdown */}
      {qualityEntries.length > 0 && (
        <section className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 flex flex-wrap items-center gap-3">
          <span className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
            Measurement Quality:
          </span>
          {qualityEntries.map(([k, count]) => (
            <span
              key={k}
              className={`rounded border px-2 py-0.5 font-mono text-xs uppercase ${qualityBadgeClass(
                k
              )}`}
            >
              {k}: {count}
            </span>
          ))}
        </section>
      )}

      {/* Breakdown by Model */}
      {modelEntries.length > 0 && (
        <section className="space-y-3">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
            Consumption by Model
          </h2>
          <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
                <tr>
                  <th className="px-4 py-3">Model</th>
                  <th className="px-4 py-3">Ops (OK / Fail)</th>
                  <th className="px-4 py-3">Prompt</th>
                  <th className="px-4 py-3">Completion</th>
                  <th className="px-4 py-3">Cached</th>
                  <th className="px-4 py-3">Reasoning</th>
                  <th className="px-4 py-3">Total Tokens</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/80">
                {modelEntries.map(([mId, bucket]) => (
                  <tr key={mId}>
                    <td className="px-4 py-3 font-mono text-xs text-cyan-300">
                      {mId}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-200">
                      {bucket.operations} ({bucket.completed_operations} /{" "}
                      {bucket.failed_operations})
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                      {formatNumber(bucket.prompt_tokens)}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                      {formatNumber(bucket.completion_tokens)}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                      {formatNumber(bucket.cached_tokens)}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                      {formatNumber(bucket.reasoning_tokens)}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs font-semibold text-zinc-100">
                      {formatNumber(bucket.total_tokens)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Operation History Table */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
            Operation History
          </h2>
          <span className="font-mono text-xs text-zinc-500">
            Showing {operations.length} of {totalOpsCount}
          </span>
        </div>
        <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
              <tr>
                <th className="px-4 py-3">Timestamp</th>
                <th className="px-4 py-3">Operation</th>
                <th className="px-4 py-3">Model / Engine</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Quality</th>
                <th className="px-4 py-3">Tokens (P / C / Cached / Rsn)</th>
                <th className="px-4 py-3">Media & Artifacts</th>
                <th className="px-4 py-3">Correlation IDs</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/80">
              {operations.map((op) => {
                const tu = op.token_usage ?? {};
                return (
                  <tr key={op.id}>
                    <td className="px-4 py-3 text-xs text-zinc-400 whitespace-nowrap">
                      {formatDate(op.created_at)}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-cyan-300">
                      {op.operation_type}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-200">
                      <div>{op.model_id ?? "—"}</div>
                      {op.engine_id && (
                        <div className="text-[10px] text-zinc-500">{op.engine_id}</div>
                      )}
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
                      {op.latency_ms !== null && (
                        <div className="mt-0.5 text-[10px] text-zinc-500">
                          {op.latency_ms.toFixed(0)} ms
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <span
                        className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${qualityBadgeClass(
                          op.measurement_quality
                        )}`}
                      >
                        {op.measurement_quality || "unavailable"}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-200 whitespace-nowrap">
                      {formatNumber(tu.prompt_tokens)} /{" "}
                      {formatNumber(tu.completion_tokens)} /{" "}
                      {formatNumber(tu.cached_tokens)} /{" "}
                      {formatNumber(tu.reasoning_tokens)}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-400">
                      <div>{formatMediaUsage(op.media_usage)}</div>
                      {op.artifact_ids.length > 0 && (
                        <div className="text-[10px] text-cyan-400">
                          artifacts: {op.artifact_ids.length}
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-3 font-mono text-[11px] text-zinc-400 space-y-0.5">
                      <div>exec: {op.execution_id}</div>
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
