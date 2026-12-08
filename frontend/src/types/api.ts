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
  external_user_id?: string | null;
  scopes?: string[];
  auth_type?: string;
  created_at: string;
}

export interface SessionSummary {
  id: string;
  ip_address: string | null;
  user_agent: string | null;
  expires_at: string;
  revoked_at: string | null;
  created_at: string;
  is_current?: boolean;
}

export interface CreateApiKeyRequest {
  name: string;
  scopes?: string[];
  rate_limit_rpm?: number;
  expires_in_days?: number;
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

// ---------------------------------------------------------------------------
// Model Registry & Router Contracts
// ---------------------------------------------------------------------------

export type UsageMode = "both" | "auto" | "manual";
export type DownloadStatus = "not_downloaded" | "downloading" | "downloaded" | "failed";
export type ValidationStatus = "unvalidated" | "validating" | "validated" | "failed";
export type AvailabilityStatus =
  | "catalogued"
  | "downloaded"
  | "validated"
  | "available"
  | "unavailable"
  | "failed"
  | "disabled";

export interface ModelModalities {
  input: string[];
  output: string[];
}

export interface ModelCapabilities {
  chat: boolean;
  generate: boolean;
  streaming: boolean;
  tool_calling: boolean;
  vision: boolean;
  embeddings: boolean;
  reasoning: boolean;
  json_mode: boolean;
  code: boolean;
}

export interface GPUAssignment {
  preferred_gpu: number | null;
  tensor_parallel_size: number;
  max_vram_gb: number;
}

export interface ModelPublicResponse {
  model_id: string;
  name: string;
  description: string;
  provider: string;
  runtime: string;
  model_name: string;
  modalities: ModelModalities;
  capabilities: string[];
  capability_flags: ModelCapabilities;
  estimated_size_gb: number;
  estimated_vram_gb: number;
  quantization: string;
  gpu_assignment: GPUAssignment;
  tensor_parallel_size: number;
  residency_policy: string;
  context_window: number | null;
  max_concurrency: number;
  priority: number;
  enabled: boolean;
  runtime_available: boolean;
  is_active: boolean;
  health_status: string;
  routable: boolean;
  status: string;
  experimental_local: boolean;
  usage_mode?: UsageMode;
  inference_config: Record<string, unknown>;
  model_family?: string | null;
  revision?: string | null;
  source_url?: string | null;
  license?: string | null;
  parameter_count?: string | null;
  precision?: string | null;
  engine_version?: string | null;
  minimum_vram_gb?: number | null;
  supported_profiles?: string[];
  maximum_resolution?: string | null;
  maximum_video_duration_sec?: number | null;
  download_status: DownloadStatus | string;
  validation_status: ValidationStatus | string;
  availability_status: AvailabilityStatus | string;
  last_health_check_at: string | null;
  updated_at: string;
}

export interface ModelUpdateRequest {
  name?: string;
  description?: string;
  enabled?: boolean;
  priority?: number;
  max_concurrency?: number;
  download_status?: DownloadStatus;
  validation_status?: ValidationStatus;
  availability_status?: AvailabilityStatus;
  usage_mode?: UsageMode;
  inference_config?: Record<string, unknown>;
}

export interface RuntimeHealthSummary {
  runtime: string;
  healthy: boolean;
  status: string;
  source: MetricProvenance | string;
  latency_ms: MetricValue<number>;
  available_models: string[];
  active_models: string[];
  detail: string;
}

export interface ModelsHealthResponse {
  checked_at: string;
  runtimes: RuntimeHealthSummary[];
  models: ModelPublicResponse[];
}

export interface DecisionEngineHealth {
  status: string;
  decision_engine: string;
  model_loaded: boolean;
  checkpoint?: string | null;
  revision?: string | null;
  laya_version?: string | null;
  device?: string | null;
  reference_latency_ms?: number | null;
  init_time_ms?: number | null;
  fallback_available?: boolean;
  fallback_order?: string[];
  experimental_mode?: boolean;
}

export interface FallbackRecord {
  occurred: boolean;
  original_model_id: string | null;
  fallback_model_id: string | null;
  reason: string | null;
  verified_capabilities: string[];
}

export interface ConversationContextSummary {
  has_prior_context: boolean;
  is_follow_up: boolean;
  topic_shifted: boolean;
  inherited_intent: string | null;
  context_note: string;
  recent_turns_considered: number;
}

export interface RoutingDecision {
  request_id: string | null;
  conversation_id: string | null;
  message_preview: string;
  intent: string;
  task_type: string;
  modality: string[];
  complexity: "low" | "medium" | "high";
  required_capabilities: string[];
  preferred_capabilities: string[];
  requires_tools: boolean;
  requires_web: boolean;
  requires_reasoning: boolean;
  requires_streaming: boolean;
  estimated_task_difficulty: string;
  selected_model: string | null;
  selected_runtime_model_id: string | null;
  runtime: string | null;
  selection_reason: string;
  fallback: FallbackRecord;
  fallback_available: boolean;
  execution_supported: boolean;
  unsupported_reason: string | null;
  routing_mode: "auto" | "manual";
  classification_method: string;
  classification_confidence: number | null;
  context_summary: ConversationContextSummary;
  input_language: string;
  decision_engine: string;
  selected_route?: string | null;
  decision_latency_ms: number | null;
  decision_latency_source: MetricProvenance;
  timestamp: string;
}

// ---------------------------------------------------------------------------
// Conversations, Files & Chat Contracts
// ---------------------------------------------------------------------------

export interface Conversation {
  id: string;
  title: string | null;
  default_mode: "auto" | "manual" | string;
  default_model_id: string | null;
  status?: string;
  message_count?: number;
  created_at: string;
  updated_at: string;
  last_message_at?: string | null;
}

export interface ConversationDetail extends Conversation {
  summary_text?: string | null;
  structured_memory?: Record<string, unknown> | Array<Record<string, unknown>> | null;
}

export interface ConversationCreateRequest {
  title?: string;
  default_mode?: "auto" | "manual";
  default_model_id?: string | null;
}

export interface ConversationUpdateRequest {
  title?: string;
  default_mode?: "auto" | "manual";
  default_model_id?: string | null;
}

export interface FileRecord {
  id: string;
  original_filename: string;
  mime_type: string;
  size_bytes: number;
  sha256?: string;
  kind?: string;
  modality?: string | null;
  artifact_type?: string | null;
  retention_policy?: string | null;
  processing_status?: string | null;
  conversation_id?: string | null;
  extracted_text?: string | null;
  transcript_text?: string | null;
  summary_text?: string | null;
  expires_at?: string | null;
  deleted_at?: string | null;
  created_at: string;
}

export interface MessageArtifactBadge {
  file_id?: string;
  id?: string;
  original_filename?: string;
  filename?: string;
  mime_type?: string;
  modality?: string;
  artifact_type?: string;
  role_in_message?: string;
  processing_status?: string;
  size_bytes?: number;
}

export interface TokenUsage {
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  cached_tokens?: number | null;
  cached_input_tokens?: number | null;
  reasoning_tokens?: number | null;
  source: MetricProvenance;
}

export interface InferenceMetrics {
  total_latency_ms: MetricValue<number>;
  ttft_ms: MetricValue<number>;
  usage: TokenUsage;
}

export interface ChatMessageRecord {
  id: string;
  conversation_id: string;
  role: "system" | "user" | "assistant" | "tool";
  content: string;
  model_used_id?: string | null;
  runtime?: string | null;
  selection_mode?: "auto" | "explicit" | string | null;
  routing_decision?: RoutingDecision | null;
  token_usage?: TokenUsage | null;
  metrics?: InferenceMetrics | null;
  latency_ms?: number | null;
  execution_id?: string | null;
  request_id?: string | null;
  external_operation_id?: string | null;
  artifacts?: MessageArtifactBadge[];
  attachments?: MessageArtifactBadge[];
  created_at: string;
}

export interface ChatMessageInput {
  role: "system" | "user" | "assistant" | "tool";
  content: string | Array<Record<string, unknown>>;
}

export interface ChatCompletionRequest {
  model: string;
  messages: ChatMessageInput[];
  stream: boolean;
  temperature?: number;
  top_p?: number;
  max_tokens?: number;
  conversation_id?: string | null;
  artifact_ids?: string[];
  use_server_context?: boolean;
}

export interface NiraStreamStartMetadata {
  model_id: string;
  runtime: string;
  runtime_model_id: string;
  selection_mode: "auto" | "explicit";
  conversation_id?: string | null;
  execution_id?: string | null;
  request_id?: string | null;
  external_operation_id?: string | null;
  routing?: RoutingDecision | null;
  artifacts?: MessageArtifactBadge[];
}

export interface SseStartEvent {
  event: "start";
  nira: NiraStreamStartMetadata;
}

export interface SseChunkPayload {
  id: string;
  object: string;
  model: string;
  choices: Array<{
    index: number;
    delta: {
      content?: string;
      tool_calls?: Array<Record<string, unknown>>;
    };
    finish_reason: string | null;
  }>;
  nira?: {
    model_id: string;
    runtime: string;
    done: boolean;
    execution_id?: string | null;
    request_id?: string | null;
    external_operation_id?: string | null;
    metrics?: InferenceMetrics;
    artifacts?: MessageArtifactBadge[];
  };
}

export interface SseErrorPayload {
  error: {
    type: string;
    message: string;
    request_id?: string | null;
  };
}

export interface ChatCompletionResponse {
  id: string;
  object: "chat.completion";
  created: number;
  model: string;
  choices: Array<{
    index: number;
    message: {
      role: "assistant";
      content: string;
      tool_calls?: Array<Record<string, unknown>> | null;
    };
    finish_reason: string | null;
  }>;
  usage: {
    prompt_tokens: number | null;
    completion_tokens: number | null;
    total_tokens: number | null;
  };
  nira: {
    model_id: string;
    runtime: string;
    runtime_model_id: string;
    selection_mode: "auto" | "explicit";
    conversation_id?: string | null;
    execution_id?: string | null;
    request_id?: string | null;
    external_operation_id?: string | null;
    metrics: InferenceMetrics;
    routing?: RoutingDecision | null;
    artifacts?: MessageArtifactBadge[];
  };
}

// ---------------------------------------------------------------------------
// Technical Usage Contracts (No prices / balances / credits)
// ---------------------------------------------------------------------------

export type MediaUsageValue = Record<string, number | string | boolean | null>;

export interface UsageSummaryResponse {
  operations?: number;
  total_operations?: number;
  tokens?: {
    prompt_tokens?: number;
    completion_tokens?: number;
    total_tokens?: number;
    cached_tokens?: number;
    reasoning_tokens?: number;
  };
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  cached_tokens?: number;
  reasoning_tokens?: number;
  media_usage?: MediaUsageValue | null;
  measurement_quality?: Record<string, number> | string | null;
  by_model?: Array<{
    model_id: string;
    operations: number;
    total_tokens?: number;
    prompt_tokens?: number;
    completion_tokens?: number;
    cached_tokens?: number;
    reasoning_tokens?: number;
  }>;
  by_operation_type?: Array<{
    operation_type: string;
    operations: number;
  }>;
  period_start?: string | null;
  period_end?: string | null;
}

export interface UsageOperationRecord {
  id?: string;
  execution_id?: string | null;
  request_id?: string | null;
  external_operation_id?: string | null;
  conversation_id?: string | null;
  user_id?: string | null;
  user_email?: string | null;
  operation_type: string;
  model_id: string | null;
  engine_id?: string | null;
  runtime?: string | null;
  status: string;
  measurement_quality?: MetricProvenance | string | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  total_tokens?: number | null;
  cached_tokens?: number | null;
  reasoning_tokens?: number | null;
  tokens?: {
    prompt_tokens?: number | null;
    completion_tokens?: number | null;
    total_tokens?: number | null;
    cached_tokens?: number | null;
    reasoning_tokens?: number | null;
  } | null;
  media_usage?: MediaUsageValue | null;
  outbox_status?: string | null;
  created_at: string;
}

// ---------------------------------------------------------------------------
// Admin Governance & Operations Contracts
// ---------------------------------------------------------------------------

export interface AdminUserSummary {
  id: string;
  email: string;
  role: string;
  is_active: boolean;
  external_user_id?: string | null;
  created_at: string;
  updated_at?: string;
}

export interface AdminUserUpdateRequest {
  is_active?: boolean;
  role?: string;
  external_user_id?: string | null;
}

export interface OutboxStatusSummary {
  pending?: number;
  delivered?: number;
  failed?: number;
  total?: number;
  last_flushed_at?: string | null;
}

export interface AdminOperationsResponse {
  operations?: UsageOperationRecord[];
  items?: UsageOperationRecord[];
  outbox?: OutboxStatusSummary | null;
  outbox_status?: OutboxStatusSummary | null;
}

export interface OutboxFlushResponse {
  flushed?: number;
  delivered?: number;
  failed?: number;
  remaining?: number;
  detail?: string;
}

export interface RetentionPolicy {
  artifact_type: string;
  retention_days: number | null;
  soft_delete_grace_days?: number | null;
  auto_purge?: boolean;
  description?: string | null;
  updated_at?: string | null;
}
