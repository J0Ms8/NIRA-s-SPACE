import type {
  ApiKeyCreated,
  ApiKeySummary,
  QueueLaneInfo,
  SystemHealthResponse,
  TokenResponse,
  UserMeResponse,
} from "@/types/api";

export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/$/, "") ?? "http://localhost:8000";

async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
  accessToken?: string
): Promise<T> {
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && options.body) {
    headers.set("Content-Type", "application/json");
  }
  if (accessToken) {
    headers.set("Authorization", `Bearer ${accessToken}`);
  }

  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers,
    cache: "no-store",
  });

  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const errBody = await res.json();
      if (errBody?.detail) {
        detail = typeof errBody.detail === "string" ? errBody.detail : JSON.stringify(errBody.detail);
      }
    } catch {
      // keep status text
    }
    throw new Error(detail);
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export const niraApi = {
  getSystemLive: () =>
    apiRequest<{ status: string; environment: string }>("/api/v1/system/live"),
  getSystemHealth: (accessToken?: string) =>
    apiRequest<SystemHealthResponse>("/api/v1/system/health", {}, accessToken),
  getSystemQueues: (accessToken?: string) =>
    apiRequest<QueueLaneInfo[]>("/api/v1/system/queues", {}, accessToken),
  register: (email: string, password: string) =>
    apiRequest<TokenResponse>("/api/v1/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  login: (email: string, password: string) =>
    apiRequest<TokenResponse>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  logout: (refreshToken: string, accessToken: string) =>
    apiRequest<void>(
      "/api/v1/auth/logout",
      {
        method: "POST",
        body: JSON.stringify({ refresh_token: refreshToken }),
      },
      accessToken
    ),
  me: (accessToken: string) =>
    apiRequest<UserMeResponse>("/api/v1/auth/me", {}, accessToken),
  listApiKeys: (accessToken: string) =>
    apiRequest<ApiKeySummary[]>("/api/v1/auth/api-keys", {}, accessToken),
  createApiKey: (accessToken: string, name: string, rateLimitRpm = 120) =>
    apiRequest<ApiKeyCreated>(
      "/api/v1/auth/api-keys",
      {
        method: "POST",
        body: JSON.stringify({ name, rate_limit_rpm: rateLimitRpm }),
      },
      accessToken
    ),
  revokeApiKey: (accessToken: string, keyId: string) =>
    apiRequest<void>(
      `/api/v1/auth/api-keys/${keyId}`,
      { method: "DELETE" },
      accessToken
    ),
};
