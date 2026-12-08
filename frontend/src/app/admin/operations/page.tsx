"use client";

import { useCallback, useEffect, useState } from "react";
import { RequireAdmin } from "@/context/AuthContext";
import { ApiError, niraApi } from "@/lib/api";
import type {
  OutboxStatusSummary,
  RetentionPolicy,
  UsageOperationRecord,
} from "@/types/api";

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function AdminOperationsContent() {
  const [operations, setOperations] = useState<UsageOperationRecord[]>([]);
  const [outbox, setOutbox] = useState<OutboxStatusSummary | null>(null);
  const [policies, setPolicies] = useState<RetentionPolicy[]>([]);
  const [loading, setLoading] = useState(true);
  const [flushing, setFlushing] = useState(false);
  const [savingPolicies, setSavingPolicies] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    const [opsRes, polRes] = await Promise.allSettled([
      niraApi.listAdminOperations(),
      niraApi.getRetentionPolicies(),
    ]);

    const errs: string[] = [];
    if (opsRes.status === "fulfilled") {
      const val = opsRes.value;
      if (Array.isArray(val)) {
        setOperations(val);
        setOutbox(null);
      } else {
        setOperations(val.operations ?? val.items ?? []);
        setOutbox(val.outbox ?? val.outbox_status ?? null);
      }
    } else {
      errs.push(
        `Operations: ${
          opsRes.reason instanceof ApiError ? opsRes.reason.detail : "unavailable"
        }`
      );
    }

    if (polRes.status === "fulfilled") {
      setPolicies(polRes.value);
    } else {
      errs.push(
        `Retention policies: ${
          polRes.reason instanceof ApiError ? polRes.reason.detail : "unavailable"
        }`
      );
    }

    if (errs.length > 0) setErrorMsg(errs.join(" · "));
    setLoading(false);
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function handleFlushOutbox() {
    setFlushing(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await niraApi.flushOutbox();
      setStatusMsg(
        res.detail ??
          `Outbox flushed (delivered: ${res.delivered ?? res.flushed ?? 0}, failed: ${
            res.failed ?? 0
          }, remaining: ${res.remaining ?? 0}).`
      );
      await loadAll();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Outbox flush failed");
    } finally {
      setFlushing(false);
    }
  }

  function updatePolicyField(
    index: number,
    patch: Partial<RetentionPolicy>
  ) {
    setPolicies((prev) =>
      prev.map((p, idx) => (idx === index ? { ...p, ...patch } : p))
    );
  }

  async function handleSavePolicies(e: React.FormEvent) {
    e.preventDefault();
    setSavingPolicies(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const updated = await niraApi.updateRetentionPolicies(policies);
      setPolicies(updated);
      setStatusMsg("Retention policies saved.");
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Failed to save retention policies"
      );
    } finally {
      setSavingPolicies(false);
    }
  }

  return (
    <div className="max-w-7xl space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800 pb-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-zinc-100">
            Operations, Outbox & Retention Policies
          </h1>
          <p className="mt-1 text-sm text-zinc-400">
            Global execution operations, outbox delivery queue, and artifact retention rules.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void loadAll()}
            disabled={loading}
            className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-2 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
          >
            Refresh
          </button>
          <button
            type="button"
            onClick={() => void handleFlushOutbox()}
            disabled={flushing}
            className="rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-cyan-400 disabled:opacity-50"
          >
            {flushing ? "Flushing Outbox..." : "Flush Outbox"}
          </button>
        </div>
      </div>

      {errorMsg && (
        <div className="rounded-xl border border-rose-800/70 bg-rose-950/40 p-3.5 text-sm text-rose-200">
          {errorMsg}
        </div>
      )}
      {statusMsg && (
        <div className="rounded-xl border border-emerald-800/70 bg-emerald-950/40 p-3.5 text-sm text-emerald-200">
          {statusMsg}
        </div>
      )}

      {/* Outbox Status */}
      {outbox && (
        <section className="grid grid-cols-2 gap-4 sm:grid-cols-4">
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <p className="text-xs uppercase text-zinc-500">Outbox Pending</p>
            <p className="mt-1 font-mono text-xl text-amber-300">
              {outbox.pending ?? 0}
            </p>
          </div>
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <p className="text-xs uppercase text-zinc-500">Delivered</p>
            <p className="mt-1 font-mono text-xl text-emerald-300">
              {outbox.delivered ?? 0}
            </p>
          </div>
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <p className="text-xs uppercase text-zinc-500">Failed</p>
            <p className="mt-1 font-mono text-xl text-rose-300">
              {outbox.failed ?? 0}
            </p>
          </div>
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <p className="text-xs uppercase text-zinc-500">Last Flushed</p>
            <p className="mt-1 text-xs text-zinc-300">
              {formatDate(outbox.last_flushed_at)}
            </p>
          </div>
        </section>
      )}

      {/* Operations Table */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
          Recent Platform Operations
        </h2>
        <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
              <tr>
                <th className="px-4 py-3">Timestamp</th>
                <th className="px-4 py-3">Operation / Model</th>
                <th className="px-4 py-3">Status / Quality</th>
                <th className="px-4 py-3">Tokens</th>
                <th className="px-4 py-3">Outbox</th>
                <th className="px-4 py-3">Correlation IDs</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/80">
              {operations.map((op, idx) => {
                const promptTok =
                  op.prompt_tokens ?? op.tokens?.prompt_tokens ?? null;
                const compTok =
                  op.completion_tokens ?? op.tokens?.completion_tokens ?? null;
                return (
                  <tr key={op.execution_id ?? op.id ?? idx}>
                    <td className="px-4 py-3 text-xs text-zinc-400 whitespace-nowrap">
                      {formatDate(op.created_at)}
                    </td>
                    <td className="px-4 py-3">
                      <p className="font-mono text-xs text-cyan-300">
                        {op.operation_type}
                      </p>
                      <p className="font-mono text-[11px] text-zinc-400">
                        {op.model_id ?? "—"}
                      </p>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs">
                      <span className="text-zinc-200">{op.status}</span>
                      {op.measurement_quality && (
                        <span className="ml-2 text-zinc-500">
                          ({op.measurement_quality})
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                      {promptTok ?? "—"} / {compTok ?? "—"}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                      {op.outbox_status ?? "—"}
                    </td>
                    <td className="px-4 py-3 font-mono text-[11px] text-zinc-400">
                      <div>exec: {op.execution_id ?? "—"}</div>
                      <div>ext: {op.external_operation_id ?? "—"}</div>
                    </td>
                  </tr>
                );
              })}
              {!loading && operations.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-xs text-zinc-500">
                    No operations found.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Retention Policies */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
          Artifact Retention Policies
        </h2>
        <form onSubmit={(e) => void handleSavePolicies(e)} className="space-y-4">
          <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
                <tr>
                  <th className="px-4 py-3">Artifact Type</th>
                  <th className="px-4 py-3">Retention Days</th>
                  <th className="px-4 py-3">Soft-Delete Grace Days</th>
                  <th className="px-4 py-3">Auto Purge</th>
                  <th className="px-4 py-3">Updated</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/80">
                {policies.map((p, idx) => (
                  <tr key={p.artifact_type}>
                    <td className="px-4 py-3 font-mono text-xs text-cyan-300">
                      {p.artifact_type}
                    </td>
                    <td className="px-4 py-3">
                      <input
                        type="number"
                        min={1}
                        value={p.retention_days ?? ""}
                        placeholder="Indefinite"
                        onChange={(e) =>
                          updatePolicyField(idx, {
                            retention_days: e.target.value
                              ? Number(e.target.value)
                              : null,
                          })
                        }
                        className="w-28 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1 font-mono text-xs text-zinc-100"
                      />
                    </td>
                    <td className="px-4 py-3">
                      <input
                        type="number"
                        min={0}
                        value={p.soft_delete_grace_days ?? ""}
                        placeholder="—"
                        onChange={(e) =>
                          updatePolicyField(idx, {
                            soft_delete_grace_days: e.target.value
                              ? Number(e.target.value)
                              : null,
                          })
                        }
                        className="w-28 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1 font-mono text-xs text-zinc-100"
                      />
                    </td>
                    <td className="px-4 py-3">
                      <input
                        type="checkbox"
                        checked={Boolean(p.auto_purge)}
                        onChange={(e) =>
                          updatePolicyField(idx, { auto_purge: e.target.checked })
                        }
                        className="rounded border-zinc-700 bg-zinc-950 text-cyan-500"
                      />
                    </td>
                    <td className="px-4 py-3 text-xs text-zinc-400">
                      {formatDate(p.updated_at)}
                    </td>
                  </tr>
                ))}
                {!loading && policies.length === 0 && (
                  <tr>
                    <td colSpan={5} className="px-4 py-6 text-center text-xs text-zinc-500">
                      No retention policies configured.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          {policies.length > 0 && (
            <button
              type="submit"
              disabled={savingPolicies}
              className="rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-cyan-400 disabled:opacity-50"
            >
              {savingPolicies ? "Saving..." : "Save Retention Policies"}
            </button>
          )}
        </form>
      </section>
    </div>
  );
}

export default function AdminOperationsPage() {
  return (
    <RequireAdmin>
      <AdminOperationsContent />
    </RequireAdmin>
  );
}
