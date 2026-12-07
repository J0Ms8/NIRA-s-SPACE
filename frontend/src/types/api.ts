export type MetricProvenance = "measured" | "estimated" | "unavailable";
export type ServiceStatus = "healthy" | "degraded" | "unavailable";

export interface MetricValue<T> {
  value: T | null;
  unit: string | null;
  source: MetricProvenance;
  observed_at: string;
  note: string | null;
}

export interface GpuDeviceTelemetry {
  index: number;
  name: string;
  vram_total_mib: MetricValue<number>;
  vram_used_mib: MetricValue<number>;
  vram_free_mib: MetricValue<number>;
  utilization_pct: MetricValue<number>;
  temperature_c: MetricValue<number>;
  driver_version: string | null;
}

export interface ServiceProbeResult {
  name: string;
  status: ServiceStatus;
  source: MetricProvenance;
  latency_ms: MetricValue<number>;
  detail: string;
  required?: boolean;
  category?: "core_infra" | "inference_provider" | "runtime_tool";
  metadata: Record<string, string | number | boolean | string[]>;
}

export interface QueueLaneInfo {
  lane_type: "inference" | "async_task";
  key_pattern: string;
  purpose: string;
  depth: MetricValue<number>;
}

export interface SystemHealthResponse {
  status: ServiceStatus;
  health_scope?: "healthy" | "provider_degraded" | "infra_degraded" | "system_unavailable";
  environment: string;
  active_model_profile: string;
  app_version: string;
  observed_at: string;
  required_services?: string[];
  optional_services?: string[];
  host_resources: Record<string, MetricValue<number>>;
  gpus: GpuDeviceTelemetry[];
  gpu_probe_status: MetricProvenance;
  gpu_probe_note: string | null;
  services: Record<string, ServiceProbeResult>;
  queue_lanes: QueueLaneInfo[];
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  user_id: string;
  email: string;
  role: string;
}

export interface UserMeResponse {
  id: string;
  email: string;
  role: string;
  is_active: boolean;
  auth_type: string;
  created_at: string;
}

export interface ApiKeySummary {
  id: string;
  name: string;
  key_prefix: string;
  scopes: string[];
  rate_limit_rpm: number;
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
  created_at: string;
}

export interface ApiKeyCreated extends ApiKeySummary {
  api_key: string;
}
