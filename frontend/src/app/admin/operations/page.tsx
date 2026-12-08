"use client";

import { useCallback, useEffect, useState } from "react";
import { RequireAdmin } from "@/context/AuthContext";
import { ApiError, niraApi } from "@/lib/api";
import type {
  OperationUsageItem,
  OutboxCounts,
  OutboxItemResponse,
  RetentionPolicy,
  RetentionPolicyUpsertItem,
  RetentionScopeType,
} from "@/types/api";

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function AdminOperationsContent() {
  const [operations, setOperations] = useState<OperationUsageItem[]>([]);
  const [outboxItems, setOutboxItems] = useState<OutboxItemResponse[]>([]);
  const [outboxCounts, setOutboxCounts] = useState<OutboxCounts | null>(null);
  const [gatewayHealth, setGatewayHealth] = useState<Record<string, unknown> | null>(
    null
  );
  const [policies, setPolicies] = useState<RetentionPolicy[]>([]);
  const [newPolicyScopeType, setNewPolicyScopeType] =
    useState<RetentionScopeType>("artifact_type");
  const [newPolicyScopeValue, setNewPolicyScopeValue] = useState("");
  const [newPolicyTtlDays, setNewPolicyTtlDays] = useState("30");
  const [newPolicyGraceDays, setNewPolicyGraceDays] = useState("30");
  const [newPolicyAutoPurge, setNewPolicyAutoPurge] = useState(false);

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
      setOperations(opsRes.value.operations);
      setOutboxItems(opsRes.value.outbox_items);
      setOutboxCounts(opsRes.value.outbox_counts);
      setGatewayHealth(opsRes.value.gateway_health);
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
      setGatewayHealth(res.gateway_health);
      setStatusMsg(
        `Outbox flushed: processed=${res.processed}, delivered=${res.delivered}, failed=${res.failed}, dead_letter=${res.dead_letter}.`
      );
      await loadAll();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Outbox flush failed");
    } finally {
      setFlushing(false);
    }
  }

  function updatePolicyField(index: number, patch: Partial<RetentionPolicy>) {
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
      const payload: RetentionPolicyUpsertItem[] = policies.map((p) => ({
        scope_type: p.scope_type,
        scope_value: p.scope_value,
        policy_name: p.policy_name,
        ttl_days: p.ttl_days,
        retention_days: p.ttl_days,
        soft_delete_grace_days: p.soft_delete_grace_days,
        auto_purge: p.auto_purge,
        is_active: p.is_active,
        description: p.description,
      }));
      const updated = await niraApi.updateRetentionPolicies(payload);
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

  async function handleAddPolicy(e: React.FormEvent) {
    e.preventDefault();
    const val = newPolicyScopeValue.trim();
    if (!val) return;
    setSavingPolicies(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const ttl = newPolicyTtlDays.trim() ? Number(newPolicyTtlDays) : null;
      const grace = newPolicyGraceDays.trim() ? Number(newPolicyGraceDays) : 30;
      const updated = await niraApi.updateRetentionPolicies([
        {
          scope_type: newPolicyScopeType,
          scope_value: val,
          policy_name: `${newPolicyScopeType}_${val}`.slice(0, 64),
          ttl_days: ttl,
          retention_days: ttl,
          soft_delete_grace_days: grace,
          auto_purge: newPolicyAutoPurge,
          is_active: true,
        },
      ]);
      setPolicies(updated);
      setNewPolicyScopeValue("");
      setStatusMsg(`Added retention policy for ${newPolicyScopeType}:${val}.`);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Failed to add retention policy"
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
            Global execution operations, metering outbox delivery queue, external gateway status, and artifact retention rules.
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

      {/* Outbox & External Gateway Status */}
      {outboxCounts && (
        <section className="grid grid-cols-2 gap-4 sm:grid-cols-5">
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <p className="text-xs uppercase text-zinc-500">Outbox Pending</p>
            <p className="mt-1 font-mono text-xl text-amber-300">
              {outboxCounts.pending ?? 0}
            </p>
          </div>
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <p className="text-xs uppercase text-zinc-500">Delivered</p>
            <p className="mt-1 font-mono text-xl text-emerald-300">
              {outboxCounts.delivered ?? 0}
            </p>
          </div>
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <p className="text-xs uppercase text-zinc-500">Failed (Retry)</p>
            <p className="mt-1 font-mono text-xl text-rose-300">
              {outboxCounts.failed ?? 0}
            </p>
          </div>
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <p className="text-xs uppercase text-zinc-500">Dead Letter</p>
            <p className="mt-1 font-mono text-xl text-rose-400">
              {outboxCounts.dead_letter ?? 0}
            </p>
          </div>
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <p className="text-xs uppercase text-zinc-500">External Gateway</p>
            <p className="mt-1 font-mono text-xs text-cyan-300 break-words">
              {gatewayHealth
                ? `${String(gatewayHealth.mode ?? gatewayHealth.status ?? "unknown")}`
                : "—"}
            </p>
            {gatewayHealth?.detail !== undefined && (
              <p className="mt-0.5 text-[11px] text-zinc-500 truncate">
                {String(gatewayHealth.detail)}
              </p>
            )}
          </div>
        </section>
      )}

      {/* Operations Table */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
          Recent Platform Operations ({operations.length})
        </h2>
        <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
              <tr>
                <th className="px-4 py-3">Timestamp</th>
                <th className="px-4 py-3">Operation / Model</th>
                <th className="px-4 py-3">Status / Quality</th>
                <th className="px-4 py-3">Tokens (P / C / Cached / Rsn)</th>
                <th className="px-4 py-3">Latency</th>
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
                      <span className="ml-2 text-zinc-500">
                        ({op.measurement_quality})
                      </span>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-300 whitespace-nowrap">
                      {tu.prompt_tokens ?? "—"} / {tu.completion_tokens ?? "—"} /{" "}
                      {tu.cached_tokens ?? "—"} / {tu.reasoning_tokens ?? "—"}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                      {op.latency_ms !== null ? `${op.latency_ms.toFixed(0)} ms` : "—"}
                    </td>
                    <td className="px-4 py-3 font-mono text-[11px] text-zinc-400">
                      <div>exec: {op.execution_id}</div>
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

      {/* Outbox Items Table */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
          Outbox Delivery Queue ({outboxItems.length})
        </h2>
        <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
              <tr>
                <th className="px-4 py-3">Event Type</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Attempts</th>
                <th className="px-4 py-3">Execution / External ID</th>
                <th className="px-4 py-3">Last Error / Next Retry</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/80">
              {outboxItems.map((item) => (
                <tr key={item.id}>
                  <td className="px-4 py-3 font-mono text-xs text-cyan-300">
                    {item.event_type}
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-zinc-200">
                    {item.status}
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                    {item.attempts}
                  </td>
                  <td className="px-4 py-3 font-mono text-[11px] text-zinc-400">
                    <div>exec: {item.execution_id}</div>
                    <div>ext: {item.external_operation_id ?? "—"}</div>
                  </td>
                  <td className="px-4 py-3 text-xs text-zinc-400">
                    {item.last_error ? (
                      <span className="text-rose-300">{item.last_error}</span>
                    ) : (
                      <span>Delivered: {formatDate(item.delivered_at)}</span>
                    )}
                    {item.next_retry_at && (
                      <div className="text-[10px] text-zinc-500">
                        Next retry: {formatDate(item.next_retry_at)}
                      </div>
                    )}
                  </td>
                </tr>
              ))}
              {!loading && outboxItems.length === 0 && (
                <tr>
                  <td colSpan={5} className="px-4 py-6 text-center text-xs text-zinc-500">
                    No outbox records queued.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Retention Policies */}
      <section className="space-y-4">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
          Artifact Retention Policies
        </h2>

        <form
          onSubmit={(e) => void handleAddPolicy(e)}
          className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4 flex flex-wrap items-end gap-3"
        >
          <div>
            <label className="block text-[11px] uppercase text-zinc-400">
              Scope Type
            </label>
            <select
              value={newPolicyScopeType}
              onChange={(e) =>
                setNewPolicyScopeType(e.target.value as RetentionScopeType)
              }
              className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-zinc-100"
            >
              <option value="artifact_type">artifact_type</option>
              <option value="file_type">file_type</option>
              <option value="global">global</option>
              <option value="plan">plan</option>
              <option value="user">user</option>
            </select>
          </div>
          <div>
            <label className="block text-[11px] uppercase text-zinc-400">
              Scope Value
            </label>
            <input
              type="text"
              required
              value={newPolicyScopeValue}
              onChange={(e) => setNewPolicyScopeValue(e.target.value)}
              placeholder="e.g. generated_output"
              className="mt-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-zinc-100"
            />
          </div>
          <div>
            <label className="block text-[11px] uppercase text-zinc-400">
              TTL Days
            </label>
            <input
              type="number"
              min={0}
              value={newPolicyTtlDays}
              onChange={(e) => setNewPolicyTtlDays(e.target.value)}
              placeholder="Indefinite"
              className="mt-1 w-24 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-zinc-100"
            />
          </div>
          <div>
            <label className="block text-[11px] uppercase text-zinc-400">
              Grace Days
            </label>
            <input
              type="number"
              min={0}
              value={newPolicyGraceDays}
              onChange={(e) => setNewPolicyGraceDays(e.target.value)}
              className="mt-1 w-24 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-zinc-100"
            />
          </div>
          <label className="flex items-center gap-1.5 text-xs text-zinc-300 pb-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={newPolicyAutoPurge}
              onChange={(e) => setNewPolicyAutoPurge(e.target.checked)}
              className="rounded border-zinc-700 bg-zinc-950 text-cyan-500"
            />
            Auto Purge
          </label>
          <button
            type="submit"
            disabled={savingPolicies}
            className="rounded-lg border border-cyan-700/60 bg-cyan-950/60 px-3 py-1.5 text-xs font-medium text-cyan-200 hover:bg-cyan-900/60 disabled:opacity-50"
          >
            Add / Upsert Policy
          </button>
        </form>

        <form onSubmit={(e) => void handleSavePolicies(e)} className="space-y-4">
          <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
                <tr>
                  <th className="px-4 py-3">Scope / Policy</th>
                  <th className="px-4 py-3">TTL Days</th>
                  <th className="px-4 py-3">Soft-Delete Grace Days</th>
                  <th className="px-4 py-3">Auto Purge</th>
                  <th className="px-4 py-3">Active</th>
                  <th className="px-4 py-3">Updated</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/80">
                {policies.map((p, idx) => (
                  <tr key={p.id}>
                    <td className="px-4 py-3">
                      <p className="font-mono text-xs text-cyan-300">
                        {p.scope_type}:{p.scope_value}
                      </p>
                      <p className="font-mono text-[10px] text-zinc-500">
                        {p.policy_name}
                      </p>
                    </td>
                    <td className="px-4 py-3">
                      <input
                        type="number"
                        min={0}
                        value={p.ttl_days ?? ""}
                        placeholder="Indefinite"
                        onChange={(e) => {
                          const val = e.target.value ? Number(e.target.value) : null;
                          updatePolicyField(idx, {
                            ttl_days: val,
                            retention_days: val,
                          });
                        }}
                        className="w-28 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1 font-mono text-xs text-zinc-100"
                      />
                    </td>
                    <td className="px-4 py-3">
                      <input
                        type="number"
                        min={0}
                        value={p.soft_delete_grace_days}
                        onChange={(e) =>
                          updatePolicyField(idx, {
                            soft_delete_grace_days: Number(e.target.value) || 0,
                          })
                        }
                        className="w-28 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1 font-mono text-xs text-zinc-100"
                      />
                    </td>
                    <td className="px-4 py-3">
                      <input
                        type="checkbox"
                        checked={p.auto_purge}
                        onChange={(e) =>
                          updatePolicyField(idx, { auto_purge: e.target.checked })
                        }
                        className="rounded border-zinc-700 bg-zinc-950 text-cyan-500"
                      />
                    </td>
                    <td className="px-4 py-3">
                      <input
                        type="checkbox"
                        checked={p.is_active}
                        onChange={(e) =>
                          updatePolicyField(idx, { is_active: e.target.checked })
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
                    <td colSpan={6} className="px-4 py-6 text-center text-xs text-zinc-500">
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
