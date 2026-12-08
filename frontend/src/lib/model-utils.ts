import type { ModelPublicResponse, UsageMode } from "@/types/api";

/**
 * Mirrors backend `get_model_usage_mode` while also supporting a top-level
 * `usage_mode` field when provided directly on `ModelPublicResponse`.
 */
export function getResolvedUsageMode(
  model: ModelPublicResponse
): UsageMode | "none" | "conflict" | string {
  const cfg = model.inference_config ?? {};
  const rawMode =
    typeof model.usage_mode === "string"
      ? model.usage_mode
      : typeof cfg.usage_mode === "string"
        ? cfg.usage_mode
        : "both";

  let mode = rawMode.trim().toLowerCase();
  if (mode !== "both" && mode !== "auto" && mode !== "manual") {
    return mode;
  }

  const allowAuto = cfg.allow_auto;
  const allowManual = cfg.allow_manual;
  if (allowAuto === false && allowManual === false) {
    return "none";
  }
  if (allowAuto === false) {
    if (mode === "auto") return "conflict";
    mode = "manual";
  } else if (allowManual === false) {
    if (mode === "manual") return "conflict";
    mode = "auto";
  }

  return mode;
}

/**
 * Strict manual selector filter:
 * Never expose disabled, unavailable/non-routable, restricted, or auto-only models in Manual mode.
 */
export function isManualSelectableModel(model: ModelPublicResponse): boolean {
  if (!model.routable || !model.enabled) return false;
  if (model.availability_status && model.availability_status !== "available") {
    return false;
  }
  const cfg = model.inference_config ?? {};
  if (cfg.execution_restricted === true || Boolean(cfg.restricted_reason)) {
    return false;
  }
  const mode = getResolvedUsageMode(model);
  return mode === "both" || mode === "manual";
}

export function filterManualSelectableModels(
  models: ModelPublicResponse[]
): ModelPublicResponse[] {
  return models.filter(isManualSelectableModel);
}

/**
 * Returns concise, deduplicated capability tags backed by verified `capability_flags`
 * (falling back to `model.capabilities` when flags are omitted).
 */
export function getVerifiedCapabilitiesList(model: ModelPublicResponse): string[] {
  const flags = model.capability_flags;
  if (flags && typeof flags === "object") {
    const ordered: Array<[keyof typeof flags, string]> = [
      ["chat", "chat"],
      ["vision", "vision"],
      ["code", "code"],
      ["reasoning", "reasoning"],
      ["tool_calling", "tools"],
      ["json_mode", "json"],
      ["embeddings", "embeddings"],
      ["streaming", "streaming"],
    ];
    const active = ordered
      .filter(([key]) => Boolean(flags[key]))
      .map(([, label]) => label);
    if (active.length > 0) {
      return active;
    }
  }
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of model.capabilities ?? []) {
    const clean = raw.trim().toLowerCase();
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      out.push(clean);
    }
  }
  return out;
}

export function getNonRoutableReasons(model: ModelPublicResponse): string[] {
  const reasons: string[] = [];
  if (!model.enabled) reasons.push("disabled");
  if (model.download_status !== "downloaded") {
    reasons.push(`download:${model.download_status}`);
  }
  if (model.validation_status !== "validated") {
    reasons.push(`validation:${model.validation_status}`);
  }
  if (model.availability_status !== "available") {
    reasons.push(`availability:${model.availability_status}`);
  }
  if (!model.runtime_available) reasons.push("runtime_unavailable");
  if (model.health_status !== "healthy") reasons.push(`health:${model.health_status}`);
  const cfg = model.inference_config ?? {};
  if (cfg.execution_restricted === true || Boolean(cfg.restricted_reason)) {
    reasons.push("restricted");
  }
  return reasons;
}
