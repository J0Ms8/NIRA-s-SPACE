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
 * Never expose unavailable/non-routable models or auto-only models in Manual mode.
 */
export function isManualSelectableModel(model: ModelPublicResponse): boolean {
  if (!model.routable) return false;
  const mode = getResolvedUsageMode(model);
  return mode === "both" || mode === "manual";
}

export function filterManualSelectableModels(
  models: ModelPublicResponse[]
): ModelPublicResponse[] {
  return models.filter(isManualSelectableModel);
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
