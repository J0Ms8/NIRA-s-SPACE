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
  external_user_id?: string | null;
  scopes: string[];
  is_active: boolean;
  auth_type: string;
  created_at: string;
}

export interface SessionSummary {
  id: string;
  ip_address: string | null;
  user_agent: string | null;
  expires_at: string;
  revoked_at: string | null;
  created_at: string;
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
  device_ids: number[];
  tensor_parallel_size: number;
  nvlink_required: boolean;
  max_vram_gb: number;
  preferred_gpu?: number | null;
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
  request_analysis?: RequestAnalysisDetail | null;
  selection_rationale?: SelectionRationale | null;
  timestamp: string;
}

export interface RequestAnalysisDetail {
  capabilities: Record<string, number>;
  provenance: "estimated_from_request" | string;
  input_modalities: string[];
  output_modalities: string[];
  required_engines: string[];
  complexity: "low" | "medium" | "high" | string;
  required_tools: string[];
  decision_engine: string;
  decision_engine_version: string;
}

export interface RejectedCandidateSummary {
  model_id: string;
  reason: string;
}

export interface SelectionRationale {
  summary: string;
  matched_verified_capabilities: string[];
  rejected_candidates: RejectedCandidateSummary[];
  runtime_status: string;
  hardware_constraints_applied: string;
  fallback_occurred: boolean;
  fallback_reason?: string | null;
}

export type FeedbackCategory =
  | "incorrect_task_classification"
  | "incorrect_capability_requirements"
  | "wrong_engine"
  | "wrong_model"
  | "missing_tool"
  | "other";

export type FeedbackStatus =
  | "pending"
  | "reviewed"
  | "accepted"
  | "rejected"
  | "incorporated_in_evaluation";

export interface RoutingFeedbackCreateRequest {
  conversation_id?: string | null;
  message_id?: string | null;
  request_id?: string | null;
  execution_id?: string | null;
  idempotency_key?: string | null;
  model_id?: string | null;
  engine_id?: string | null;
  decision_engine_version?: string | null;
  original_request_analysis?: Record<string, unknown>;
  feedback_category: FeedbackCategory;
  suggested_correction?: {
    suggested_category?: string | null;
    suggested_engine?: string | null;
    suggested_model_id?: string | null;
  };
  user_comment?: string | null;
}

export interface RoutingFeedbackResponse {
  feedback_id: string;
  user_id: string;
  conversation_id: string | null;
  message_id: string | null;
  request_id: string | null;
  execution_id: string | null;
  model_id: string | null;
  engine_id: string | null;
  decision_engine_version: string | null;
  original_request_analysis: Record<string, unknown>;
  feedback_category: FeedbackCategory | string;
  suggested_correction: Record<string, unknown>;
  user_comment: string | null;
  status: FeedbackStatus | string;
  created_at: string;
}

// ---------------------------------------------------------------------------
// Conversations, Files & Chat Contracts
// ---------------------------------------------------------------------------

export interface Conversation {
  id: string;
  user_id: string;
  title: string;
  default_mode: string;
  default_model_id: string | null;
  status: string;
  archived: boolean;
  archived_at: string | null;
  message_count: number;
  created_at: string;
  updated_at: string;
  last_message_at: string | null;
}

export interface ConversationDetail extends Conversation {
  summary_text: string | null;
  summary_updated_at: string | null;
  structured_memory: Record<string, unknown>;
}

export interface ConversationCreateRequest {
  title?: string;
  default_mode?: string;
  default_model_id?: string | null;
}

export interface ConversationUpdateRequest {
  title?: string;
  default_mode?: string;
  default_model_id?: string | null;
  archived?: boolean;
  status?: "active" | "archived";
}

export interface FileRecord {
  id: string;
  user_id: string;
  conversation_id: string | null;
  original_filename: string;
  mime_type: string;
  size_bytes: number;
  sha256: string;
  storage_backend: string;
  kind: string;
  modality: string;
  artifact_type: string;
  retention_policy: string;
  retention_source: string;
  source_execution_id: string | null;
  source_model_id: string | null;
  metadata: Record<string, unknown>;
  expires_at: string | null;
  deleted_at: string | null;
  created_at: string;
}

export interface MessageArtifactBadge {
  id: string;
  file_id: string;
  original_filename: string;
  filename: string;
  mime_type: string;
  modality: string;
  artifact_type: string;
  role: string;
  role_in_message: string;
  size_bytes: number | null;
  source_model_id: string | null;
  summary: string | null;
}

export interface TokenUsage {
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  cached_tokens?: number | null;
  reasoning_tokens?: number | null;
  source: MetricProvenance;
}

export interface InferenceMetrics {
  total_latency_ms: MetricValue<number>;
  ttft_ms: MetricValue<number>;
  usage: TokenUsage;
  cached_tokens?: number | null;
  reasoning_tokens?: number | null;
  measurement_quality?: MetricProvenance;
}

export interface ChatMessageRecord {
  id: string;
  conversation_id: string;
  role: "system" | "user" | "assistant" | "tool";
  content: string;
  model_used_id: string | null;
  routing_decision: RoutingDecision | null;
  token_usage: TokenUsage | null;
  latency_ms: number | null;
  execution_id: string | null;
  artifact_ids: string[];
  artifacts: MessageArtifactBadge[];
  attachments: Array<Record<string, unknown>>;
  context_meta: Record<string, unknown> | null;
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
  conversation_id: string | null;
  execution_id: string | null;
  request_id: string | null;
  artifact_ids: string[];
  routing?: RoutingDecision | null;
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
    message_id?: string | null;
    artifact_ids?: string[];
    measurement_quality?: MetricProvenance;
    external_operation_id?: string | null;
    context_meta?: Record<string, unknown> | null;
    metrics?: InferenceMetrics;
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
    conversation_id: string | null;
    execution_id: string | null;
    request_id: string | null;
    message_id: string | null;
    artifact_ids: string[];
    measurement_quality: MetricProvenance;
    external_operation_id: string | null;
    context_meta: Record<string, unknown> | null;
    metrics: InferenceMetrics;
    routing: RoutingDecision | null;
  };
}

// ---------------------------------------------------------------------------
// Technical Usage Contracts (No prices / balances / credits)
// ---------------------------------------------------------------------------

export interface UsageModelBucket {
  operations: number;
  completed_operations: number;
  failed_operations: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  reasoning_tokens: number;
}

export interface UsageSummaryResponse {
  user_id: string;
  external_user_id: string | null;
  total_operations: number;
  completed_operations: number;
  failed_operations: number;
  cancelled_operations: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  reasoning_tokens: number;
  media_totals: Record<string, number>;
  by_model: Record<string, UsageModelBucket>;
  by_measurement_quality: Record<string, number>;
}

export interface OperationUsageItem {
  id: string;
  execution_id: string;
  idempotency_key: string | null;
  user_id: string;
  external_user_id: string | null;
  conversation_id: string | null;
  message_id: string | null;
  request_id: string;
  model_id: string | null;
  engine_id: string | null;
  operation_type: string;
  status: string;
  measurement_quality: MetricProvenance | string;
  token_usage: {
    prompt_tokens?: number | null;
    completion_tokens?: number | null;
    total_tokens?: number | null;
    cached_tokens?: number | null;
    reasoning_tokens?: number | null;
    source?: MetricProvenance | string | null;
  };
  media_usage: Record<string, number | string | boolean | null>;
  artifact_ids: string[];
  latency_ms: number | null;
  external_operation_id: string | null;
  error_type: string | null;
  created_at: string;
}

export interface OperationUsageListResponse {
  items: OperationUsageItem[];
  total: number;
  limit: number;
  offset: number;
}

// ---------------------------------------------------------------------------
// Admin Governance & Operations Contracts
// ---------------------------------------------------------------------------

export interface AdminUserSummary {
  id: string;
  email: string;
  role: string;
  is_active: boolean;
  external_user_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface AdminUserUpdateRequest {
  is_active?: boolean;
  role?: "user" | "admin";
  external_user_id?: string | null;
}

export interface OutboxItemResponse {
  id: string;
  execution_id: string;
  event_type: string;
  status: string;
  attempts: number;
  last_error: string | null;
  external_operation_id: string | null;
  next_retry_at: string | null;
  delivered_at: string | null;
  created_at: string;
}

export interface OutboxCounts {
  pending: number;
  delivered: number;
  failed: number;
  dead_letter: number;
  total: number;
  [key: string]: number;
}

export interface AdminOperationsResponse {
  operations: OperationUsageItem[];
  outbox_items: OutboxItemResponse[];
  outbox_counts: OutboxCounts;
  gateway_health: Record<string, unknown>;
}

export interface OutboxFlushResponse {
  processed: number;
  delivered: number;
  failed: number;
  dead_letter: number;
  gateway_health: Record<string, unknown>;
}

export type RetentionScopeType =
  | "global"
  | "file_type"
  | "artifact_type"
  | "plan"
  | "user";

export interface RetentionPolicy {
  id: string;
  scope_type: RetentionScopeType | string;
  scope_value: string;
  policy_name: string;
  ttl_days: number | null;
  soft_delete_grace_days: number;
  auto_purge: boolean;
  is_active: boolean;
  description: string | null;
  artifact_type: string;
  retention_days: number | null;
  created_at: string;
  updated_at: string;
}

export interface RetentionPolicyUpsertItem {
  scope_type?: RetentionScopeType | string | null;
  scope_value?: string | null;
  policy_name?: string | null;
  ttl_days?: number | null;
  soft_delete_grace_days?: number;
  auto_purge?: boolean;
  is_active?: boolean;
  description?: string | null;
  artifact_type?: string | null;
  retention_days?: number | null;
}

// ---------------------------------------------------------------------------
// Wave 1 Contracts: Model Discovery, Embeddings & Async Media/Audio Tasks
// ---------------------------------------------------------------------------

export interface ModelDiscoverRequest {
  include_vllm?: boolean;
  register_new?: boolean;
}

export interface ModelDiscoverOnboardRequest {
  runtime: "ollama" | "vllm" | string;
  runtime_model_id: string;
  name?: string | null;
}

export interface RuntimeDiscoveryStatus {
  runtime: string;
  configured_targets: number;
  reachable: boolean;
  discovered_count: number;
  detail: string;
}

export interface DiscoveredModelItem {
  model_id: string;
  name: string;
  runtime: string;
  runtime_model_id: string;
  registration_status:
    | "registered"
    | "already_registered"
    | "discovered_unregistered"
    | string;
  enabled: boolean;
  routable: boolean;
  status: string;
  download_status: DownloadStatus | string;
  validation_status: ValidationStatus | string;
  availability_status: AvailabilityStatus | string;
  modalities: ModelModalities;
  capabilities: string[];
  capability_provenance?: {
    declared: string[];
    inferred: string[];
    verified: string[];
  };
  context_window?: number | null;
  quantization?: string;
  size_bytes?: number | null;
  parameter_size?: string | null;
  family?: string | null;
}

export interface ModelDiscoveryResponse {
  checked_at?: string | null;
  runtime_reachable: boolean;
  discovered_count: number;
  registered_new_count: number;
  already_registered_count: number;
  runtimes?: RuntimeDiscoveryStatus[];
  items: DiscoveredModelItem[];
  errors: string[];
}

export interface EmbeddingsRequest {
  model?: string;
  input: string | string[];
  dimensions?: number;
  idempotency_key?: string | null;
}

export interface EmbeddingDataItem {
  object?: string;
  index: number;
  embedding: number[];
}

export interface EmbeddingsResponse {
  object?: string;
  model: string;
  data: EmbeddingDataItem[];
  execution_id: string;
  model_id: string;
  runtime: string;
  measurement_quality: MetricProvenance | string;
  usage: {
    prompt_tokens: number | null;
    total_tokens: number | null;
    source?: MetricProvenance | string;
  };
}

export type TaskStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";
export type TaskQueueLane = "media" | string;
export type AsyncTaskType =
  | "image_generation"
  | "video_generation"
  | "audio_transcription"
  | "audio_speech"
  | string;

export interface TaskResponse {
  task_id: string;
  execution_id: string | null;
  request_id: string | null;
  conversation_id: string | null;
  model_id: string | null;
  engine_id: string | null;
  task_type: AsyncTaskType;
  queue_lane: TaskQueueLane;
  status: TaskStatus;
  progress_pct: number;
  attempt_count: number;
  max_retries?: number;
  timeout_seconds?: number;
  output_artifact_ids: string[];
  artifacts: MessageArtifactBadge[];
  result_payload: Record<string, unknown> | null;
  error_message: string | null;
  cancel_requested_at?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
  created_at: string;
  updated_at?: string | null;
}

export interface TaskListResponse {
  items: TaskResponse[];
  total?: number;
  limit?: number;
  offset?: number;
}

export interface TaskImageCreateRequest {
  prompt: string;
  negative_prompt?: string | null;
  model_id?: string | null;
  width?: number | null;
  height?: number | null;
  steps?: number | null;
  seed?: number | null;
  conversation_id?: string | null;
  idempotency_key?: string | null;
}

export interface TaskVideoCreateRequest {
  prompt: string;
  source_file_id?: string | null;
  model_id?: string | null;
  duration_sec?: number | null;
  fps?: number | null;
  resolution?: string | null;
  conversation_id?: string | null;
  idempotency_key?: string | null;
}

export interface TaskAudioTranscribeRequest {
  file_id: string;
  model_id?: string | null;
  language?: string | null;
  timestamps?: boolean;
  conversation_id?: string | null;
  idempotency_key?: string | null;
}

export interface TaskAudioSpeechRequest {
  text: string;
  model_id?: string | null;
  voice?: string | null;
  language?: string | null;
  format?: string | null;
  conversation_id?: string | null;
  idempotency_key?: string | null;
}
