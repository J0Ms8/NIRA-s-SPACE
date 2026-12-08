"use client";

import { useCallback, useEffect, useState } from "react";
import { RequireAdmin } from "@/context/AuthContext";
import { API_BASE_URL, ApiError, niraApi } from "@/lib/api";
import type {
  DecisionEngineHealth,
  MetricProvenance,
  ModelsHealthResponse,
  ServiceStatus,
  SystemHealthResponse,
} from "@/types/api";

function statusClasses(status: ServiceStatus | string): string {
  if (status === "healthy") return "bg-emerald-950/70 text-emerald-300 border-emerald-800/60";
  if (status === "degraded") return "bg-amber-950/70 text-amber-300 border-amber-800/60";
  return "bg-rose-950/70 text-rose-300 border-rose-800/60";
}

function provenanceClasses(source: MetricProvenance | string): string {
  if (source === "measured") return "bg-cyan-950/70 text-cyan-300 border-cyan-800/50";
  if (source === "estimated") return "bg-amber-950/70 text-amber-300 border-amber-800/50";
  return "bg-zinc-900 text-zinc-400 border-zinc-700";
}

function AdminSystemContent() {
  const [health, setHealth] = useState<SystemHealthResponse | null>(null);
  const [modelsHealth, setModelsHealth] = useState<ModelsHealthResponse | null>(null);
  const [routerHealth, setRouterHealth] = useState<DecisionEngineHealth | null>(null);
  const [liveInfo, setLiveInfo] = useState<{ status: string; environment: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [sysRes, modRes, rtrRes] = await Promise.allSettled([
        niraApi.getSystemHealth(),
        niraApi.getModelsHealth(),
        niraApi.getRouterHealth(false),
      ]);

      if (sysRes.status === "fulfilled") {
        setHealth(sysRes.value);
        setLiveInfo(null);
      } else {
        const msg =
          sysRes.reason instanceof ApiError
            ? sysRes.reason.detail
            : "Failed to reach backend API";
        try {
          const live = await niraApi.getSystemLive();
          setLiveInfo(live);
        } catch {
          setLiveInfo(null);
        }
        setHealth(null);
        setError(msg);
      }

      if (modRes.status === "fulfilled") setModelsHealth(modRes.value);
      if (rtrRes.status === "fulfilled") setRouterHealth(rtrRes.value);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <div className="max-w-6xl space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800 pb-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-zinc-100">
            System Infrastructure Console
          </h1>
          <p className="mt-1 text-sm text-zinc-400">
            Live telemetry from <code className="text-cyan-300">{API_BASE_URL}/api/v1/system/health</code>
          </p>
        </div>
        <button
          type="button"
          onClick={() => void refresh()}
          disabled={loading}
          className="rounded-lg border border-zinc-700 bg-zinc-900 px-4 py-2 text-sm font-medium text-zinc-100 hover:bg-zinc-800 disabled:opacity-50"
        >
          {loading ? "Probing..." : "Refresh Probes"}
        </button>
      </div>

      {liveInfo && (
        <div className="rounded-xl border border-emerald-800/70 bg-emerald-950/30 p-4 text-sm text-emerald-200">
          Backend liveness: <code className="font-mono">{liveInfo.status}</code> · Environment:{" "}
          <code className="font-mono">{liveInfo.environment}</code>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-800/70 bg-rose-950/40 p-4 text-sm text-rose-200">
          {error}
        </div>
      )}

      {health && (
        <>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-4">
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
              <p className="text-xs uppercase tracking-wider text-zinc-500">Overall Status</p>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <span
                  className={`rounded-md border px-2 py-0.5 text-xs font-mono uppercase ${statusClasses(
                    health.status
                  )}`}
                >
                  {health.status}
                </span>
                {health.health_scope && (
                  <span className="font-mono text-[11px] text-zinc-400">
                    {health.health_scope}
                  </span>
                )}
              </div>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
              <p className="text-xs uppercase tracking-wider text-zinc-500">Environment</p>
              <p className="mt-2 font-mono text-lg text-zinc-100">{health.environment}</p>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
              <p className="text-xs uppercase tracking-wider text-zinc-500">Active Profile</p>
              <p className="mt-2 font-mono text-lg text-cyan-300">
                {health.active_model_profile}
              </p>
            </div>
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
              <p className="text-xs uppercase tracking-wider text-zinc-500">Host RAM Available</p>
              <p className="mt-2 font-mono text-lg text-zinc-100">
                {health.host_resources.ram_available_gb?.value ?? "—"} /{" "}
                {health.host_resources.ram_total_gb?.value ?? "—"} GB
              </p>
            </div>
          </div>

          <section className="space-y-3">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
              Hardware GPU Telemetry (Real Local Probe)
            </h2>
            {health.gpus.length === 0 ? (
              <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4 text-sm text-zinc-400">
                <span className="mr-2 rounded border border-zinc-700 bg-zinc-900 px-1.5 py-0.5 font-mono text-[11px] uppercase">
                  {health.gpu_probe_status}
                </span>
                {health.gpu_probe_note ?? "No GPU metrics available."}
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                {health.gpus.map((gpu) => (
                  <div
                    key={gpu.index}
                    className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-5 space-y-3"
                  >
                    <div className="flex items-center justify-between">
                      <div>
                        <p className="text-xs font-mono text-zinc-500">GPU #{gpu.index}</p>
                        <h3 className="font-semibold text-zinc-100">{gpu.name}</h3>
                      </div>
                      <span
                        className={`rounded border px-2 py-0.5 font-mono text-[11px] uppercase ${provenanceClasses(
                          gpu.vram_total_mib.source
                        )}`}
                      >
                        {gpu.vram_total_mib.source}
                      </span>
                    </div>
                    <div className="grid grid-cols-3 gap-3 text-sm">
                      <div>
                        <p className="text-xs text-zinc-500">VRAM Used / Total</p>
                        <p className="font-mono text-zinc-100">
                          {gpu.vram_used_mib.value} / {gpu.vram_total_mib.value} MiB
                        </p>
                      </div>
                      <div>
                        <p className="text-xs text-zinc-500">Utilization</p>
                        <p className="font-mono text-zinc-100">
                          {gpu.utilization_pct.value ?? "N/A"}%
                        </p>
                      </div>
                      <div>
                        <p className="text-xs text-zinc-500">Temp / Driver</p>
                        <p className="font-mono text-zinc-100">
                          {gpu.temperature_c.value ?? "N/A"}°C · {gpu.driver_version ?? "—"}
                        </p>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>

          <section className="space-y-3">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
              Auxiliary & Runtime Services
            </h2>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
              {Object.values(health.services).map((svc) => (
                <div
                  key={svc.name}
                  className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4 space-y-2"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-sm font-semibold text-zinc-100 uppercase">
                      {svc.name}
                    </span>
                    <div className="flex items-center gap-1.5">
                      <span
                        className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${provenanceClasses(
                          svc.source
                        )}`}
                      >
                        {svc.source}
                      </span>
                      <span
                        className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${statusClasses(
                          svc.status
                        )}`}
                      >
                        {svc.status}
                      </span>
                    </div>
                  </div>
                  <p className="text-xs text-zinc-400">{svc.detail}</p>
                  {svc.latency_ms.value !== null && (
                    <p className="font-mono text-[11px] text-zinc-500">
                      Probe latency: {svc.latency_ms.value} ms
                    </p>
                  )}
                </div>
              ))}
            </div>
          </section>

          <section className="space-y-3">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
              Separated Execution Queue Lanes
            </h2>
            <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
                  <tr>
                    <th className="px-4 py-3">Lane Type</th>
                    <th className="px-4 py-3">Redis Key Pattern</th>
                    <th className="px-4 py-3">Purpose</th>
                    <th className="px-4 py-3">Depth</th>
                    <th className="px-4 py-3">Provenance</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-800/80">
                  {health.queue_lanes.map((lane) => (
                    <tr key={lane.key_pattern}>
                      <td className="px-4 py-3 font-mono text-xs text-cyan-300">
                        {lane.lane_type}
                      </td>
                      <td className="px-4 py-3 font-mono text-xs text-zinc-200">
                        {lane.key_pattern}
                      </td>
                      <td className="px-4 py-3 text-xs text-zinc-400">{lane.purpose}</td>
                      <td className="px-4 py-3 font-mono text-xs text-zinc-100">
                        {lane.depth.value ?? "unavailable"}
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${provenanceClasses(
                            lane.depth.source
                          )}`}
                        >
                          {lane.depth.source}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      {(modelsHealth || routerHealth) && (
        <section className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {routerHealth && (
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-5 space-y-2">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
                Laya Router Decision Engine
              </h2>
              <div className="flex items-center gap-2 text-xs font-mono">
                <span className={`rounded border px-2 py-0.5 uppercase ${statusClasses(routerHealth.status)}`}>
                  {routerHealth.status}
                </span>
                <span className="text-zinc-300">{routerHealth.decision_engine}</span>
                {routerHealth.device && (
                  <span className="text-zinc-500">device: {routerHealth.device}</span>
                )}
              </div>
              <p className="text-xs text-zinc-400">
                Loaded: {String(routerHealth.model_loaded)} · Fallback available:{" "}
                {String(routerHealth.fallback_available ?? false)}
              </p>
            </div>
          )}

          {modelsHealth && (
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-5 space-y-2">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
                Runtime Adapters ({modelsHealth.runtimes.length})
              </h2>
              <div className="space-y-1.5">
                {modelsHealth.runtimes.map((rt, i) => (
                  <div
                    key={`${rt.runtime}-${i}`}
                    className="flex items-center justify-between text-xs border-b border-zinc-800/70 pb-1 last:border-b-0"
                  >
                    <span className="font-mono text-zinc-200">{rt.runtime}</span>
                    <span className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${statusClasses(rt.status)}`}>
                      {rt.status}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  );
}

export default function AdminSystemPage() {
  return (
    <RequireAdmin>
      <AdminSystemContent />
    </RequireAdmin>
  );
}
