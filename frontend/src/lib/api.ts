import type {
  AdminOperationsResponse,
  AdminUserSummary,
  AdminUserUpdateRequest,
  ApiKeyCreated,
  ApiKeySummary,
  ChatCompletionRequest,
  ChatCompletionResponse,
  ChatMessageRecord,
  Conversation,
  ConversationCreateRequest,
  ConversationDetail,
  ConversationUpdateRequest,
  CreateApiKeyRequest,
  DecisionEngineHealth,
  DiscoveredModelItem,
  EmbeddingsRequest,
  EmbeddingsResponse,
  FileRecord,
  ModelDiscoverOnboardRequest,
  ModelDiscoverRequest,
  ModelDiscoveryResponse,
  ModelPublicResponse,
  ModelsHealthResponse,
  ModelUpdateRequest,
  OperationUsageListResponse,
  OutboxFlushResponse,
  QueueLaneInfo,
  RetentionPolicy,
  RetentionPolicyUpsertItem,
  RoutingDecision,
  RoutingFeedbackCreateRequest,
  RoutingFeedbackResponse,
  SessionSummary,
  SseChunkPayload,
  SseErrorPayload,
  SseStartEvent,
  SystemHealthResponse,
  TaskAudioSpeechRequest,
  TaskAudioTranscribeRequest,
  TaskImageCreateRequest,
  TaskListResponse,
  TaskResponse,
  TaskVideoCreateRequest,
  TokenResponse,
  UsageSummaryResponse,
  UserMeResponse,
} from "@/types/api";

declare global {
  interface Window {
    __NIRA_CONFIG__?: {
      apiBaseUrl?: string;
    };
  }
}

function normalizeBaseUrl(raw: string | undefined | null): string {
  return (raw ?? "").trim().replace(/\/+$/, "");
}

function isLocalhostBaseUrl(url: string): boolean {
  return /^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/i.test(url);
}

export function getApiBaseUrl(): string {
  if (typeof window !== "undefined") {
    const runtimeUrl = normalizeBaseUrl(window.__NIRA_CONFIG__?.apiBaseUrl);
    if (runtimeUrl) {
      return runtimeUrl;
    }
  }
  const serverRuntimeUrl = normalizeBaseUrl(process.env.NIRA_PUBLIC_API_URL);
  if (serverRuntimeUrl) {
    return serverRuntimeUrl;
  }
  const envPublicUrl = normalizeBaseUrl(process.env.NEXT_PUBLIC_API_BASE_URL);
  if (envPublicUrl) {
    if (process.env.NODE_ENV === "production" && isLocalhostBaseUrl(envPublicUrl)) {
      return "";
    }
    return envPublicUrl;
  }
  return process.env.NODE_ENV === "development" ? "http://localhost:8000" : "";
}

export const API_BASE_URL = getApiBaseUrl();

export const ACCESS_TOKEN_KEY = "nira_access_token";
export const REFRESH_TOKEN_KEY = "nira_refresh_token";

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export interface StoredTokens {
  accessToken: string | null;
  refreshToken: string | null;
}

type AuthListener = (event: {
  type: "refreshed" | "expired";
  tokens?: TokenResponse;
}) => void;

const authListeners = new Set<AuthListener>();

export function subscribeAuthEvents(listener: AuthListener): () => void {
  authListeners.add(listener);
  return () => {
    authListeners.delete(listener);
  };
}

function emitAuthEvent(event: { type: "refreshed" | "expired"; tokens?: TokenResponse }) {
  for (const listener of authListeners) {
    try {
      listener(event);
    } catch {
      // ignore subscriber errors
    }
  }
}

export function getStoredTokens(): StoredTokens {
  if (typeof window === "undefined") {
    return { accessToken: null, refreshToken: null };
  }
  const accessToken = window.localStorage.getItem(ACCESS_TOKEN_KEY);
  const refreshToken = window.localStorage.getItem(REFRESH_TOKEN_KEY);
  return { accessToken, refreshToken };
}

export function setStoredTokens(accessToken: string, refreshToken: string): void {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(ACCESS_TOKEN_KEY, accessToken);
  window.localStorage.setItem(REFRESH_TOKEN_KEY, refreshToken);
  window.sessionStorage.removeItem(ACCESS_TOKEN_KEY);
}

export function clearStoredTokens(): void {
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(ACCESS_TOKEN_KEY);
  window.localStorage.removeItem(REFRESH_TOKEN_KEY);
  window.sessionStorage.removeItem(ACCESS_TOKEN_KEY);
}

let inFlightRefresh: Promise<TokenResponse | null> | null = null;

async function performRefreshToken(refreshToken: string): Promise<TokenResponse | null> {
  try {
    const res = await fetch(`${getApiBaseUrl()}/api/v1/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
      cache: "no-store",
    });
    if (!res.ok) {
      // Only clear stored session on explicit invalid/expired auth rejection (401/403).
      // Preserve tokens across transient 429/5xx outages so users are not logged out.
      if (res.status === 401 || res.status === 403) {
        clearStoredTokens();
        emitAuthEvent({ type: "expired" });
      }
      return null;
    }
    const tokens = (await res.json()) as TokenResponse;
    setStoredTokens(tokens.access_token, tokens.refresh_token);
    emitAuthEvent({ type: "refreshed", tokens });
    return tokens;
  } catch {
    return null;
  }
}

async function runCoordinatedRefresh(initialRefreshToken: string): Promise<TokenResponse | null> {
  const execute = async (): Promise<TokenResponse | null> => {
    const latest = getStoredTokens();
    if (!latest.refreshToken) {
      return null;
    }
    if (latest.refreshToken !== initialRefreshToken && latest.accessToken) {
      const syncedTokens: TokenResponse = {
        access_token: latest.accessToken,
        refresh_token: latest.refreshToken,
        token_type: "bearer",
        expires_in: 0,
        user_id: "",
        email: "",
        role: "",
      };
      emitAuthEvent({ type: "refreshed", tokens: syncedTokens });
      return syncedTokens;
    }
    return performRefreshToken(latest.refreshToken);
  };

  if (typeof navigator !== "undefined" && navigator.locks?.request) {
    return navigator.locks.request("nira_auth_refresh", execute);
  }
  return execute();
}

export async function refreshAuthSingleFlight(): Promise<TokenResponse | null> {
  if (inFlightRefresh) {
    return inFlightRefresh;
  }
  const { refreshToken } = getStoredTokens();
  if (!refreshToken) {
    return null;
  }
  inFlightRefresh = runCoordinatedRefresh(refreshToken).finally(() => {
    inFlightRefresh = null;
  });
  return inFlightRefresh;
}

const NO_REFRESH_PATHS = new Set([
  "/api/v1/auth/login",
  "/api/v1/auth/register",
  "/api/v1/auth/refresh",
  "/api/v1/auth/logout",
]);

async function parseErrorDetail(res: Response): Promise<string> {
  let detail = `HTTP ${res.status}`;
  try {
    const errBody = await res.json();
    if (errBody?.detail) {
      detail =
        typeof errBody.detail === "string"
          ? errBody.detail
          : JSON.stringify(errBody.detail);
    } else if (errBody?.error?.message) {
      detail = String(errBody.error.message);
    }
  } catch {
    // keep HTTP status
  }
  return detail;
}

async function fetchWithAuthRetry(
  path: string,
  options: RequestInit = {},
  explicitAccessToken?: string,
  skipAuthHeader = false
): Promise<Response> {
  const send = async (tokenOverride?: string | null) => {
    const headers = new Headers(options.headers);
    const isFormData =
      typeof FormData !== "undefined" && options.body instanceof FormData;
    if (!isFormData && !headers.has("Content-Type") && options.body !== undefined) {
      headers.set("Content-Type", "application/json");
    }
    if (!skipAuthHeader) {
      const token =
        tokenOverride !== undefined
          ? tokenOverride
          : (explicitAccessToken ?? getStoredTokens().accessToken);
      if (token) {
        headers.set("Authorization", `Bearer ${token}`);
      }
    }
    return fetch(`${getApiBaseUrl()}${path}`, {
      ...options,
      headers,
      cache: "no-store",
    });
  };

  let res = await send();

  if (
    res.status === 401 &&
    !skipAuthHeader &&
    !NO_REFRESH_PATHS.has(path) &&
    getStoredTokens().refreshToken
  ) {
    const refreshed = await refreshAuthSingleFlight();
    if (refreshed?.access_token) {
      res = await send(refreshed.access_token);
    }
  }

  return res;
}

async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
  explicitAccessToken?: string,
  skipAuthHeader = false
): Promise<T> {
  const res = await fetchWithAuthRetry(
    path,
    options,
    explicitAccessToken,
    skipAuthHeader
  );

  if (!res.ok) {
    const detail = await parseErrorDetail(res);
    throw new ApiError(res.status, detail);
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export interface StreamHandlers {
  onStart?: (event: SseStartEvent["nira"]) => void;
  onChunk?: (chunk: SseChunkPayload) => void;
  onError?: (err: SseErrorPayload["error"]) => void;
  onDone?: () => void;
}

export async function streamChatCompletion(
  payload: ChatCompletionRequest,
  handlers: StreamHandlers,
  options?: {
    signal?: AbortSignal;
    idempotencyKey?: string;
    accessToken?: string;
  }
): Promise<void> {
  const idempotencyKey =
    options?.idempotencyKey ??
    (typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2)}`);

  const res = await fetchWithAuthRetry(
    "/api/v1/chat/completions",
    {
      method: "POST",
      signal: options?.signal,
      headers: {
        Accept: "text/event-stream",
        "Idempotency-Key": idempotencyKey,
      },
      body: JSON.stringify({ ...payload, stream: true }),
    },
    options?.accessToken
  );

  if (!res.ok) {
    const detail = await parseErrorDetail(res);
    throw new ApiError(res.status, detail);
  }

  const contentType = res.headers.get("content-type") ?? "";
  if (contentType.includes("application/json")) {
    const json = (await res.json()) as ChatCompletionResponse;
    handlers.onStart?.({
      model_id: json.nira.model_id,
      runtime: json.nira.runtime,
      runtime_model_id: json.nira.runtime_model_id,
      selection_mode: json.nira.selection_mode,
      conversation_id: json.nira.conversation_id,
      execution_id: json.nira.execution_id,
      request_id: json.nira.request_id,
      artifact_ids: json.nira.artifact_ids,
      routing: json.nira.routing,
    });
    const content = json.choices?.[0]?.message?.content ?? "";
    handlers.onChunk?.({
      id: json.id,
      object: "chat.completion.chunk",
      model: json.model,
      choices: [
        {
          index: 0,
          delta: { content },
          finish_reason: json.choices?.[0]?.finish_reason ?? "stop",
        },
      ],
      nira: {
        model_id: json.nira.model_id,
        runtime: json.nira.runtime,
        done: true,
        execution_id: json.nira.execution_id,
        request_id: json.nira.request_id,
        message_id: json.nira.message_id,
        artifact_ids: json.nira.artifact_ids,
        measurement_quality: json.nira.measurement_quality,
        external_operation_id: json.nira.external_operation_id,
        context_meta: json.nira.context_meta,
        metrics: json.nira.metrics,
      },
    });
    handlers.onDone?.();
    return;
  }

  if (!res.body) {
    throw new Error("Streaming response body is empty");
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let doneNotified = false;

  const processFrame = (rawFrame: string) => {
    const lines = rawFrame.split("\n");
    let eventName = "message";
    const dataLines: string[] = [];

    for (const rawLine of lines) {
      const line = rawLine.trimEnd();
      if (!line || line.startsWith(":")) continue;
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }

    if (dataLines.length === 0) return;
    const dataStr = dataLines.join("\n").trim();
    if (!dataStr) return;

    if (dataStr === "[DONE]") {
      if (!doneNotified) {
        doneNotified = true;
        handlers.onDone?.();
      }
      return;
    }

    let parsed: unknown;
    try {
      parsed = JSON.parse(dataStr);
    } catch {
      return;
    }

    if (eventName === "error") {
      const errObj = parsed as Partial<SseErrorPayload>;
      handlers.onError?.(
        errObj.error ?? {
          type: "StreamError",
          message: "Streaming error occurred",
          request_id: null,
        }
      );
      return;
    }

    const obj = parsed as Record<string, unknown>;
    if (obj.event === "start" && obj.nira && typeof obj.nira === "object") {
      handlers.onStart?.(obj.nira as SseStartEvent["nira"]);
      return;
    }

    if ("error" in obj && obj.error && typeof obj.error === "object") {
      const errObj = obj as unknown as SseErrorPayload;
      handlers.onError?.(errObj.error);
      return;
    }

    handlers.onChunk?.(parsed as SseChunkPayload);
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");

      let separatorIdx = buffer.indexOf("\n\n");
      while (separatorIdx !== -1) {
        const frame = buffer.slice(0, separatorIdx);
        buffer = buffer.slice(separatorIdx + 2);
        processFrame(frame);
        separatorIdx = buffer.indexOf("\n\n");
      }
    }
    buffer += decoder.decode().replace(/\r\n/g, "\n");
    if (buffer.trim()) {
      processFrame(buffer);
    }
    if (!doneNotified) {
      doneNotified = true;
      handlers.onDone?.();
    }
  } finally {
    reader.releaseLock();
  }
}

export const niraApi = {
  // System & Observability
  getSystemLive: () =>
    apiRequest<{ status: string; environment: string }>(
      "/api/v1/system/live",
      {},
      undefined,
      true
    ),
  getSystemHealth: (accessToken?: string) =>
    apiRequest<SystemHealthResponse>("/api/v1/system/health", {}, accessToken),
  getSystemQueues: (accessToken?: string) =>
    apiRequest<QueueLaneInfo[]>("/api/v1/system/queues", {}, accessToken),

  // Auth & Account
  register: (email: string, password: string) =>
    apiRequest<TokenResponse>(
      "/api/v1/auth/register",
      {
        method: "POST",
        body: JSON.stringify({ email, password }),
      },
      undefined,
      true
    ),
  login: (email: string, password: string) =>
    apiRequest<TokenResponse>(
      "/api/v1/auth/login",
      {
        method: "POST",
        body: JSON.stringify({ email, password }),
      },
      undefined,
      true
    ),
  refresh: (refreshToken: string) =>
    apiRequest<TokenResponse>(
      "/api/v1/auth/refresh",
      {
        method: "POST",
        body: JSON.stringify({ refresh_token: refreshToken }),
      },
      undefined,
      true
    ),
  logout: (refreshToken: string, accessToken?: string) =>
    apiRequest<void>(
      "/api/v1/auth/logout",
      {
        method: "POST",
        body: JSON.stringify({ refresh_token: refreshToken }),
      },
      accessToken
    ),
  me: (accessToken?: string) =>
    apiRequest<UserMeResponse>("/api/v1/auth/me", {}, accessToken),
  listSessions: (accessToken?: string) =>
    apiRequest<SessionSummary[]>("/api/v1/auth/sessions", {}, accessToken),
  revokeSession: (sessionId: string, accessToken?: string) =>
    apiRequest<void>(
      `/api/v1/auth/sessions/${encodeURIComponent(sessionId)}`,
      { method: "DELETE" },
      accessToken
    ),
  listApiKeys: (accessToken?: string) =>
    apiRequest<ApiKeySummary[]>("/api/v1/auth/api-keys", {}, accessToken),
  createApiKey: (payload: CreateApiKeyRequest, accessToken?: string) =>
    apiRequest<ApiKeyCreated>(
      "/api/v1/auth/api-keys",
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
      accessToken
    ),
  revokeApiKey: (keyId: string, accessToken?: string) =>
    apiRequest<void>(
      `/api/v1/auth/api-keys/${encodeURIComponent(keyId)}`,
      { method: "DELETE" },
      accessToken
    ),

  // Models & Router
  listModels: (params?: {
    enabled_only?: boolean;
    routable_only?: boolean;
    refresh_health?: boolean;
  }) => {
    const qs = new URLSearchParams();
    if (params?.enabled_only) qs.set("enabled_only", "true");
    if (params?.routable_only) qs.set("routable_only", "true");
    if (params?.refresh_health) qs.set("refresh_health", "true");
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<ModelPublicResponse[]>(`/api/v1/models${suffix}`);
  },
  getModelsHealth: () =>
    apiRequest<ModelsHealthResponse>("/api/v1/models/health"),
  discoverModels: (payload?: ModelDiscoverRequest) =>
    apiRequest<ModelDiscoveryResponse>("/api/v1/models/discover", {
      method: "POST",
      body: JSON.stringify(payload ?? {}),
    }),
  onboardDiscoveredModel: (payload: ModelDiscoverOnboardRequest) =>
    apiRequest<DiscoveredModelItem>("/api/v1/models/discover/onboard", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  submitRoutingFeedback: (payload: RoutingFeedbackCreateRequest) =>
    apiRequest<RoutingFeedbackResponse>("/api/v1/router/feedback", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getModel: (modelId: string) =>
    apiRequest<ModelPublicResponse>(
      `/api/v1/models/${encodeURIComponent(modelId)}`
    ),
  updateModel: (modelId: string, payload: ModelUpdateRequest) =>
    apiRequest<ModelPublicResponse>(
      `/api/v1/models/${encodeURIComponent(modelId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    ),
  deleteModel: (modelId: string, hardDelete = false) =>
    apiRequest<{ model_id: string; action: string }>(
      `/api/v1/models/${encodeURIComponent(modelId)}?hard_delete=${hardDelete}`,
      { method: "DELETE" }
    ),
  getRouterHealth: (probe = false) =>
    apiRequest<DecisionEngineHealth>(
      `/api/v1/router/health?probe=${probe ? "true" : "false"}`
    ),
  previewRoute: (payload: {
    message: string;
    conversation_id?: string | null;
    stream?: boolean;
  }) =>
    apiRequest<RoutingDecision>("/api/v1/router/preview", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Conversations & Messages
  listConversations: (params?: {
    include_archived?: boolean;
    limit?: number;
    offset?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.include_archived) qs.set("include_archived", "true");
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<Conversation[]>(`/api/v1/conversations${suffix}`);
  },
  createConversation: (payload: ConversationCreateRequest = {}) =>
    apiRequest<ConversationDetail>("/api/v1/conversations", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getConversation: (conversationId: string) =>
    apiRequest<ConversationDetail>(
      `/api/v1/conversations/${encodeURIComponent(conversationId)}`
    ),
  updateConversation: (
    conversationId: string,
    payload: ConversationUpdateRequest
  ) =>
    apiRequest<ConversationDetail>(
      `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    ),
  deleteConversation: (conversationId: string) =>
    apiRequest<void>(
      `/api/v1/conversations/${encodeURIComponent(conversationId)}`,
      { method: "DELETE" }
    ),
  getConversationMessages: (conversationId: string) =>
    apiRequest<ChatMessageRecord[]>(
      `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages`
    ),

  // Files & Artifacts
  uploadFile: (
    file: File,
    options?: {
      conversation_id?: string | null;
      artifact_type?: string;
      summary?: string;
    }
  ) => {
    const formData = new FormData();
    formData.append("file", file);
    if (options?.conversation_id) {
      formData.append("conversation_id", options.conversation_id);
    }
    if (options?.artifact_type) {
      formData.append("artifact_type", options.artifact_type);
    }
    if (options?.summary) {
      formData.append("summary", options.summary);
    }
    return apiRequest<FileRecord>("/api/v1/files", {
      method: "POST",
      body: formData,
    });
  },
  listFiles: (params?: {
    include_deleted?: boolean;
    conversation_id?: string;
    artifact_type?: string;
    limit?: number;
    offset?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.include_deleted) qs.set("include_deleted", "true");
    if (params?.conversation_id) qs.set("conversation_id", params.conversation_id);
    if (params?.artifact_type) qs.set("artifact_type", params.artifact_type);
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<FileRecord[]>(`/api/v1/files${suffix}`);
  },
  getFile: (fileId: string) =>
    apiRequest<FileRecord>(`/api/v1/files/${encodeURIComponent(fileId)}`),
  downloadFileBlob: async (
    fileId: string
  ): Promise<{ blob: Blob; filename: string | null }> => {
    const res = await fetchWithAuthRetry(
      `/api/v1/files/${encodeURIComponent(fileId)}/download`,
      { method: "GET" }
    );
    if (!res.ok) {
      const detail = await parseErrorDetail(res);
      throw new ApiError(res.status, detail);
    }
    const disposition = res.headers.get("content-disposition");
    let filename: string | null = null;
    if (disposition) {
      const match = /filename\*?=(?:UTF-8'')?["']?([^"';]+)["']?/i.exec(
        disposition
      );
      if (match?.[1]) {
        filename = decodeURIComponent(match[1]);
      }
    }
    const blob = await res.blob();
    return { blob, filename };
  },
  deleteFile: (fileId: string) =>
    apiRequest<void>(`/api/v1/files/${encodeURIComponent(fileId)}`, {
      method: "DELETE",
    }),
  restoreFile: (fileId: string) =>
    apiRequest<FileRecord>(
      `/api/v1/files/${encodeURIComponent(fileId)}/restore`,
      { method: "POST" }
    ),

  // Chat (non-streaming convenience)
  createChatCompletion: (
    payload: ChatCompletionRequest,
    idempotencyKey?: string
  ) =>
    apiRequest<ChatCompletionResponse>("/api/v1/chat/completions", {
      method: "POST",
      headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : undefined,
      body: JSON.stringify(payload),
    }),

  // Technical Usage
  getUsageSummary: (params?: {
    from_date?: string;
    to_date?: string;
    model_id?: string;
  }) => {
    const qs = new URLSearchParams();
    if (params?.from_date) qs.set("from_date", params.from_date);
    if (params?.to_date) qs.set("to_date", params.to_date);
    if (params?.model_id) qs.set("model_id", params.model_id);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<UsageSummaryResponse>(`/api/v1/usage/summary${suffix}`);
  },
  getUsageOperations: (params?: {
    limit?: number;
    offset?: number;
    conversation_id?: string;
    status?: string;
  }) => {
    const qs = new URLSearchParams();
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.offset !== undefined) qs.set("offset", String(params.offset));
    if (params?.conversation_id) qs.set("conversation_id", params.conversation_id);
    if (params?.status) qs.set("status", params.status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<OperationUsageListResponse>(
      `/api/v1/usage/operations${suffix}`
    );
  },

  // Admin Governance & Operations
  listAdminUsers: (params?: { limit?: number; offset?: number }) => {
    const qs = new URLSearchParams();
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<AdminUserSummary[]>(`/api/v1/admin/users${suffix}`);
  },
  updateAdminUser: (userId: string, payload: AdminUserUpdateRequest) =>
    apiRequest<AdminUserSummary>(
      `/api/v1/admin/users/${encodeURIComponent(userId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    ),
  listAdminOperations: (params?: { limit?: number; status?: string }) => {
    const qs = new URLSearchParams();
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.status) qs.set("status", params.status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<AdminOperationsResponse>(
      `/api/v1/admin/operations${suffix}`
    );
  },
  flushOutbox: (params?: { limit?: number; ignore_backoff?: boolean }) => {
    const qs = new URLSearchParams();
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.ignore_backoff) qs.set("ignore_backoff", "true");
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<OutboxFlushResponse>(
      `/api/v1/admin/operations/outbox/flush${suffix}`,
      { method: "POST" }
    );
  },
  getRetentionPolicies: () =>
    apiRequest<RetentionPolicy[]>("/api/v1/admin/retention-policies"),
  updateRetentionPolicies: (policies: RetentionPolicyUpsertItem[]) =>
    apiRequest<RetentionPolicy[]>("/api/v1/admin/retention-policies", {
      method: "PUT",
      body: JSON.stringify(policies),
    }),

  // Embeddings & Async Media/Audio Tasks (Wave 1)
  createEmbeddings: (payload: EmbeddingsRequest) =>
    apiRequest<EmbeddingsResponse>("/api/v1/embeddings", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  submitImageTask: (payload: TaskImageCreateRequest) =>
    apiRequest<TaskResponse>("/api/v1/tasks/media/image", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  submitVideoTask: (payload: TaskVideoCreateRequest) =>
    apiRequest<TaskResponse>("/api/v1/tasks/media/video", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  submitTranscribeTask: (payload: TaskAudioTranscribeRequest) =>
    apiRequest<TaskResponse>("/api/v1/tasks/audio/transcribe", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  submitSpeechTask: (payload: TaskAudioSpeechRequest) =>
    apiRequest<TaskResponse>("/api/v1/tasks/audio/speech", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  listTasks: (params?: {
    limit?: number;
    offset?: number;
    status?: string;
    task_type?: string;
  }) => {
    const qs = new URLSearchParams();
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.offset !== undefined) qs.set("offset", String(params.offset));
    if (params?.status) qs.set("status", params.status);
    if (params?.task_type) qs.set("task_type", params.task_type);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<TaskListResponse>(`/api/v1/tasks${suffix}`);
  },
  getTask: (taskId: string) =>
    apiRequest<TaskResponse>(`/api/v1/tasks/${encodeURIComponent(taskId)}`),
  cancelTask: (taskId: string) =>
    apiRequest<TaskResponse>(`/api/v1/tasks/${encodeURIComponent(taskId)}/cancel`, {
      method: "POST",
    }),
};
