"use client";

import { useCallback, useEffect, useState } from "react";
import { RequireAdmin } from "@/context/AuthContext";
import { ApiError, niraApi } from "@/lib/api";
import { getNonRoutableReasons, getResolvedUsageMode } from "@/lib/model-utils";
import type {
  AvailabilityStatus,
  DiscoveredModelItem,
  DownloadStatus,
  ModelDiscoveryResponse,
  ModelPublicResponse,
  RuntimeHealthSummary,
  UsageMode,
  ValidationStatus,
} from "@/types/api";

const DOWNLOAD_STATUSES: DownloadStatus[] = [
  "not_downloaded",
  "downloading",
  "downloaded",
  "failed",
];
const VALIDATION_STATUSES: ValidationStatus[] = [
  "unvalidated",
  "validating",
  "validated",
  "failed",
];
const AVAILABILITY_STATUSES: AvailabilityStatus[] = [
  "catalogued",
  "downloaded",
  "validated",
  "available",
  "unavailable",
  "failed",
  "disabled",
];
const USAGE_MODES: UsageMode[] = ["both", "auto", "manual"];

function AdminModelsContent() {
  const [models, setModels] = useState<ModelPublicResponse[]>([]);
  const [runtimes, setRuntimes] = useState<RuntimeHealthSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [checkingHealth, setCheckingHealth] = useState(false);
  const [discovering, setDiscovering] = useState(false);
  const [includeVllmDiscovery, setIncludeVllmDiscovery] = useState(false);
  const [discoveryResult, setDiscoveryResult] = useState<ModelDiscoveryResponse | null>(null);
  const [busyModelId, setBusyModelId] = useState<string | null>(null);
  const [editingModel, setEditingModel] = useState<ModelPublicResponse | null>(null);
  const [editDownload, setEditDownload] = useState<DownloadStatus>("not_downloaded");
  const [editValidation, setEditValidation] = useState<ValidationStatus>("unvalidated");
  const [editAvailability, setEditAvailability] = useState<AvailabilityStatus>("catalogued");
  const [editUsageMode, setEditUsageMode] = useState<UsageMode>("both");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const loadModels = useCallback(async (refreshHealth = false) => {
    if (refreshHealth) {
      setCheckingHealth(true);
    } else {
      setLoading(true);
    }
    setErrorMsg(null);
    try {
      const [modelsList, healthRes] = await Promise.allSettled([
        niraApi.listModels({ refresh_health: refreshHealth }),
        niraApi.getModelsHealth(),
      ]);
      if (modelsList.status === "fulfilled") {
        setModels(modelsList.value);
      } else {
        const err = modelsList.reason;
        setErrorMsg(err instanceof ApiError ? err.detail : "Failed to load models");
      }
      if (healthRes.status === "fulfilled") {
        setRuntimes(healthRes.value.runtimes);
      }
    } finally {
      setLoading(false);
      setCheckingHealth(false);
    }
  }, []);

  useEffect(() => {
    void loadModels(false);
  }, [loadModels]);

  async function handleDiscoverInstalled() {
    setDiscovering(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await niraApi.discoverModels({
        include_vllm: includeVllmDiscovery,
        register_new: false,
      });
      setDiscoveryResult(res);
      setStatusMsg(
        `Detected ${res.discovered_count} installed model(s) across connected runtimes without auto-enabling routing.`
      );
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Runtime model discovery failed"
      );
    } finally {
      setDiscovering(false);
    }
  }

  async function handleOnboardDiscovered(item: DiscoveredModelItem) {
    setBusyModelId(item.runtime_model_id);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const registered = await niraApi.onboardDiscoveredModel({
        runtime: item.runtime,
        runtime_model_id: item.runtime_model_id,
      });
      setStatusMsg(
        `Model '${registered.model_id}' incorporated in Model Registry as unvalidated/non-routable. Complete validation and approval before enabling routing.`
      );
      await handleDiscoverInstalled();
      await loadModels(false);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Could not incorporate discovered model"
      );
    } finally {
      setBusyModelId(null);
    }
  }

  async function handleToggleEnabled(model: ModelPublicResponse) {
    setBusyModelId(model.model_id);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await niraApi.updateModel(model.model_id, { enabled: !model.enabled });
      setStatusMsg(
        `${model.model_id} ${!model.enabled ? "enabled" : "disabled"}.`
      );
      await loadModels(false);
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Failed to update model");
    } finally {
      setBusyModelId(null);
    }
  }

  function openEditor(model: ModelPublicResponse) {
    setEditingModel(model);
    setEditDownload((model.download_status as DownloadStatus) || "not_downloaded");
    setEditValidation((model.validation_status as ValidationStatus) || "unvalidated");
    setEditAvailability((model.availability_status as AvailabilityStatus) || "catalogued");
    const resolved = getResolvedUsageMode(model);
    setEditUsageMode(
      resolved === "auto" || resolved === "manual" ? resolved : "both"
    );
  }

  async function handleSaveGovernance(e: React.FormEvent) {
    e.preventDefault();
    if (!editingModel) return;
    setBusyModelId(editingModel.model_id);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await niraApi.updateModel(editingModel.model_id, {
        download_status: editDownload,
        validation_status: editValidation,
        availability_status: editAvailability,
        inference_config: {
          ...(editingModel.inference_config ?? {}),
          usage_mode: editUsageMode,
        },
      });
      setStatusMsg(`Updated governance state for ${editingModel.model_id}.`);
      setEditingModel(null);
      await loadModels(false);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Failed to save model governance"
      );
    } finally {
      setBusyModelId(null);
    }
  }

  return (
    <div className="max-w-7xl space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800 pb-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-zinc-100">
            Model Governance Matrix
          </h1>
          <p className="mt-1 text-sm text-zinc-400">
            Catalog governance, lifecycle verification, usage modes, and live runtime health checks.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-800 bg-zinc-950 px-2.5 py-1.5 text-[11px] text-zinc-300">
            <input
              type="checkbox"
              checked={includeVllmDiscovery}
              onChange={(e) => setIncludeVllmDiscovery(e.target.checked)}
              className="rounded border-zinc-700"
            />
            Include vLLM
          </label>
          <button
            type="button"
            onClick={() => void handleDiscoverInstalled()}
            disabled={loading || discovering}
            className="rounded-lg border border-[#EAB04D]/50 bg-[#EAB04D]/15 px-3 py-2 text-xs font-semibold text-[#FFD27A] hover:bg-[#EAB04D]/25 disabled:opacity-50"
          >
            {discovering ? "Discovering..." : "Discover installed models"}
          </button>
          <button
            type="button"
            onClick={() => void loadModels(false)}
            disabled={loading || checkingHealth}
            className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-2 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
          >
            Refresh List
          </button>
          <button
            type="button"
            onClick={() => void loadModels(true)}
            disabled={loading || checkingHealth}
            className="rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-cyan-400 disabled:opacity-50"
          >
            {checkingHealth ? "Checking Runtimes..." : "Run Runtime Health Check"}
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

      {runtimes.length > 0 && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {runtimes.map((rt, idx) => (
            <div
              key={`${rt.runtime}-${idx}`}
              className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4 space-y-1.5"
            >
              <div className="flex items-center justify-between">
                <span className="font-mono text-xs font-semibold uppercase text-zinc-100">
                  {rt.runtime}
                </span>
                <span
                  className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${
                    rt.healthy
                      ? "border-emerald-800/60 bg-emerald-950/60 text-emerald-300"
                      : "border-rose-800/60 bg-rose-950/60 text-rose-300"
                  }`}
                >
                  {rt.status}
                </span>
              </div>
              <p className="text-xs text-zinc-400 truncate" title={rt.detail}>
                {rt.detail}
              </p>
              <p className="font-mono text-[11px] text-zinc-500">
                Available: {rt.available_models.length} · Active: {rt.active_models.length}
              </p>
            </div>
          ))}
        </div>
      )}

      {discoveryResult && (
        <div className="rounded-xl border border-[#EAB04D]/35 bg-[#17191F]/90 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-[#FFD27A]">
                Runtime Model Discovery
              </h2>
              <p className="text-[11px] text-[#A8ADB7]">
                Last scan:{" "}
                {discoveryResult.checked_at
                  ? new Date(discoveryResult.checked_at).toLocaleString()
                  : "just now"}{" "}
                · Flow: discovered → registered → validated → approved → enabled → routable
              </p>
            </div>
            <span className="font-mono text-[11px] text-[#F4F5F7]">
              Detected: {discoveryResult.discovered_count} · Registered:{" "}
              {discoveryResult.already_registered_count + discoveryResult.registered_new_count}
            </span>
          </div>

          {discoveryResult.runtimes && discoveryResult.runtimes.length > 0 && (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {discoveryResult.runtimes.map((rt) => (
                <div
                  key={rt.runtime}
                  className="rounded-lg border border-[#252832] bg-[#08090C]/80 px-3 py-2 text-xs flex items-center justify-between"
                >
                  <div>
                    <span className="font-mono font-semibold uppercase text-[#F4F5F7]">
                      {rt.runtime}
                    </span>{" "}
                    <span className="text-[11px] text-[#A8ADB7]">({rt.detail})</span>
                  </div>
                  <span
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                      rt.reachable
                        ? "border-emerald-800/60 bg-emerald-950/60 text-emerald-300"
                        : "border-zinc-700 bg-zinc-900 text-zinc-400"
                    }`}
                  >
                    {rt.reachable ? "reachable" : "offline/disabled"}
                  </span>
                </div>
              ))}
            </div>
          )}

          {discoveryResult.items.length > 0 && (
            <div className="overflow-x-auto rounded-lg border border-[#252832]">
              <table className="min-w-full divide-y divide-[#252832] text-left text-xs">
                <thead className="bg-[#08090C] text-[10px] uppercase text-[#A8ADB7]">
                  <tr>
                    <th className="px-3 py-2">Runtime / External ID</th>
                    <th className="px-3 py-2">Metadata</th>
                    <th className="px-3 py-2">Capabilities (Declared / Inferred / Verified)</th>
                    <th className="px-3 py-2">Lifecycle</th>
                    <th className="px-3 py-2 text-right">Governance</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#252832]/70">
                  {discoveryResult.items.map((item) => {
                    const sizeGb = item.size_bytes
                      ? `${(item.size_bytes / (1024 ** 3)).toFixed(2)} GB`
                      : "—";
                    const canRegister =
                      item.registration_status === "discovered_unregistered";
                    return (
                      <tr key={`${item.runtime}-${item.runtime_model_id}`}>
                        <td className="px-3 py-2 font-mono text-[#F4F5F7]">
                          <div>{item.runtime_model_id}</div>
                          <div className="text-[10px] text-[#A8ADB7]">
                            {item.runtime} · slug: {item.model_id}
                          </div>
                        </td>
                        <td className="px-3 py-2 font-mono text-[11px] text-[#A8ADB7]">
                          <div>{sizeGb}</div>
                          <div>
                            {item.family ?? "unknown"} · {item.parameter_size ?? "—"} ·{" "}
                            {item.quantization ?? "—"}
                          </div>
                        </td>
                        <td className="px-3 py-2 text-[10px] text-[#A8ADB7]">
                          <div>
                            <span className="text-[#F4F5F7]">Inferred:</span>{" "}
                            {item.capability_provenance?.inferred?.join(", ") || "—"}
                          </div>
                          <div>
                            <span className="text-[#FFD27A]">Verified:</span>{" "}
                            {item.capability_provenance?.verified?.join(", ") || "unvalidated"}
                          </div>
                        </td>
                        <td className="px-3 py-2 font-mono text-[10px] text-[#A8ADB7]">
                          <div>{item.registration_status}</div>
                          <div>
                            val={item.validation_status} · routable={String(item.routable)}
                          </div>
                        </td>
                        <td className="px-3 py-2 text-right">
                          {canRegister ? (
                            <button
                              type="button"
                              disabled={busyModelId === item.runtime_model_id}
                              onClick={() => void handleOnboardDiscovered(item)}
                              className="rounded border border-[#EAB04D]/50 bg-[#EAB04D]/15 px-2.5 py-1 text-[11px] font-semibold text-[#FFD27A] hover:bg-[#EAB04D]/25 disabled:opacity-50"
                            >
                              {busyModelId === item.runtime_model_id
                                ? "Incorporating..."
                                : "Register in Governance"}
                            </button>
                          ) : (
                            <span className="font-mono text-[10px] text-emerald-300">
                              In Registry
                            </span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {editingModel && (
        <form
          onSubmit={(e) => void handleSaveGovernance(e)}
          className="rounded-xl border border-cyan-800/60 bg-zinc-900/80 p-5 space-y-4"
        >
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-cyan-200">
              Edit Governance: <span className="font-mono">{editingModel.model_id}</span>
            </h2>
            <button
              type="button"
              onClick={() => setEditingModel(null)}
              className="text-xs text-zinc-400 hover:text-zinc-200"
            >
              Cancel
            </button>
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-4">
            <div>
              <label className="block text-xs uppercase text-zinc-400">
                Download Status
              </label>
              <select
                value={editDownload}
                onChange={(e) => setEditDownload(e.target.value as DownloadStatus)}
                className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs text-zinc-100"
              >
                {DOWNLOAD_STATUSES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs uppercase text-zinc-400">
                Validation Status
              </label>
              <select
                value={editValidation}
                onChange={(e) => setEditValidation(e.target.value as ValidationStatus)}
                className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs text-zinc-100"
              >
                {VALIDATION_STATUSES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs uppercase text-zinc-400">
                Availability Status
              </label>
              <select
                value={editAvailability}
                onChange={(e) => setEditAvailability(e.target.value as AvailabilityStatus)}
                className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs text-zinc-100"
              >
                {AVAILABILITY_STATUSES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs uppercase text-zinc-400">
                Usage Mode
              </label>
              <select
                value={editUsageMode}
                onChange={(e) => setEditUsageMode(e.target.value as UsageMode)}
                className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs text-zinc-100"
              >
                {USAGE_MODES.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <button
            type="submit"
            disabled={busyModelId === editingModel.model_id}
            className="rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-cyan-400 disabled:opacity-50"
          >
            Save Governance Changes
          </button>
        </form>
      )}

      <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
            <tr>
              <th className="px-4 py-3">Model / Runtime</th>
              <th className="px-4 py-3">Routable</th>
              <th className="px-4 py-3">Usage Mode</th>
              <th className="px-4 py-3">Lifecycle (Download / Validation / Availability)</th>
              <th className="px-4 py-3">Runtime Health</th>
              <th className="px-4 py-3">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-800/80">
            {models.map((m) => {
              const usageMode = getResolvedUsageMode(m);
              const reasons = m.routable ? [] : getNonRoutableReasons(m);
              const isBusy = busyModelId === m.model_id;
              return (
                <tr key={m.model_id}>
                  <td className="px-4 py-3">
                    <p className="font-semibold text-zinc-100">{m.name}</p>
                    <p className="font-mono text-[11px] text-zinc-400">
                      {m.model_id} · <span className="text-cyan-300">{m.runtime}</span>
                    </p>
                  </td>
                  <td className="px-4 py-3">
                    <span
                      className={`inline-block rounded border px-2 py-0.5 font-mono text-[11px] uppercase ${
                        m.routable
                          ? "border-emerald-800/60 bg-emerald-950/60 text-emerald-300"
                          : "border-zinc-700 bg-zinc-900 text-zinc-400"
                      }`}
                    >
                      {m.routable ? "routable" : "blocked"}
                    </span>
                    {reasons.length > 0 && (
                      <p className="mt-1 font-mono text-[10px] text-zinc-500">
                        {reasons.join(", ")}
                      </p>
                    )}
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-zinc-200">
                    {usageMode}
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex flex-wrap gap-1 font-mono text-[10px]">
                      <span className="rounded border border-zinc-700 bg-zinc-950 px-1.5 py-0.5 text-zinc-300">
                        dl: {m.download_status}
                      </span>
                      <span className="rounded border border-zinc-700 bg-zinc-950 px-1.5 py-0.5 text-zinc-300">
                        val: {m.validation_status}
                      </span>
                      <span className="rounded border border-zinc-700 bg-zinc-950 px-1.5 py-0.5 text-zinc-300">
                        avail: {m.availability_status}
                      </span>
                    </div>
                  </td>
                  <td className="px-4 py-3 font-mono text-xs">
                    <span
                      className={
                        m.health_status === "healthy"
                          ? "text-emerald-400"
                          : "text-amber-400"
                      }
                    >
                      {m.health_status}
                    </span>{" "}
                    <span className="text-zinc-500">
                      ({m.runtime_available ? "rt up" : "rt down"})
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-3 text-xs">
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleToggleEnabled(m)}
                        className={`underline disabled:opacity-50 ${
                          m.enabled
                            ? "text-amber-300 hover:text-amber-200"
                            : "text-emerald-300 hover:text-emerald-200"
                        }`}
                      >
                        {m.enabled ? "Disable" : "Enable"}
                      </button>
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => openEditor(m)}
                        className="text-cyan-300 hover:text-cyan-200 underline disabled:opacity-50"
                      >
                        Governance
                      </button>
                    </div>
                  </td>
                </tr>
              );
            })}
            {!loading && models.length === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-xs text-zinc-500">
                  No models registered in catalog.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function AdminModelsPage() {
  return (
    <RequireAdmin>
      <AdminModelsContent />
    </RequireAdmin>
  );
}
