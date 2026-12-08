"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { RequireAuth, useAuth } from "@/context/AuthContext";
import { ApiError, niraApi } from "@/lib/api";
import type { ApiKeyCreated, ApiKeySummary, SessionSummary } from "@/types/api";

const STANDARD_SCOPES = [
  "chat:invoke",
  "models:read",
  "router:invoke",
  "files:read",
  "files:write",
  "usage:read",
  "auth:keys",
];

const ADMIN_EXTRA_SCOPES = ["system:read", "models:write", "admin"];

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function AccountContent() {
  const router = useRouter();
  const { user, isAdmin, logout, refreshAuth } = useAuth();

  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [keys, setKeys] = useState<ApiKeySummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const [newKeyName, setNewKeyName] = useState("workspace-client");
  const [rateLimitRpm, setRateLimitRpm] = useState<number>(120);
  const [expiresInDays, setExpiresInDays] = useState<string>("90");
  const [selectedScopes, setSelectedScopes] = useState<string[]>([
    "chat:invoke",
    "models:read",
  ]);
  const [creatingKey, setCreatingKey] = useState(false);
  const [createdKey, setCreatedKey] = useState<ApiKeyCreated | null>(null);
  const [copiedSecret, setCopiedSecret] = useState(false);

  const availableScopes = isAdmin
    ? [...STANDARD_SCOPES, ...ADMIN_EXTRA_SCOPES]
    : STANDARD_SCOPES;

  const loadAccountData = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    const errors: string[] = [];

    const [sessionsRes, keysRes] = await Promise.allSettled([
      niraApi.listSessions(),
      niraApi.listApiKeys(),
    ]);

    if (sessionsRes.status === "fulfilled") {
      setSessions(sessionsRes.value);
    } else {
      const err = sessionsRes.reason;
      errors.push(
        `Sessions: ${err instanceof ApiError ? err.detail : "unavailable"}`
      );
    }

    if (keysRes.status === "fulfilled") {
      setKeys(keysRes.value);
    } else {
      const err = keysRes.reason;
      errors.push(
        `API Keys: ${err instanceof ApiError ? err.detail : "unavailable"}`
      );
    }

    if (errors.length > 0) {
      setErrorMsg(errors.join(" · "));
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    void loadAccountData();
  }, [loadAccountData]);

  function toggleScope(scope: string) {
    setSelectedScopes((prev) =>
      prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope]
    );
  }

  async function handleCreateKey(e: React.FormEvent) {
    e.preventDefault();
    if (selectedScopes.length === 0) {
      setErrorMsg("Select at least one scope for the API key.");
      return;
    }
    setCreatingKey(true);
    setErrorMsg(null);
    setStatusMsg(null);
    setCopiedSecret(false);
    try {
      const daysNum = expiresInDays.trim() ? Number(expiresInDays) : undefined;
      const created = await niraApi.createApiKey({
        name: newKeyName.trim(),
        scopes: selectedScopes,
        rate_limit_rpm: rateLimitRpm,
        expires_in_days: daysNum && daysNum > 0 ? daysNum : undefined,
      });
      setCreatedKey(created);
      setStatusMsg(`API key "${created.name}" created.`);
      await loadAccountData();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to create API key");
    } finally {
      setCreatingKey(false);
    }
  }

  async function handleRevokeKey(keyId: string) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await niraApi.revokeApiKey(keyId);
      setStatusMsg("API key revoked.");
      await loadAccountData();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to revoke API key");
    }
  }

  async function handleRevokeSession(sessionId: string) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await niraApi.revokeSession(sessionId);
      setStatusMsg("Session revoked.");
      await loadAccountData();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to revoke session");
    }
  }

  async function handleCopySecret() {
    if (!createdKey) return;
    try {
      await navigator.clipboard.writeText(createdKey.api_key);
      setCopiedSecret(true);
    } catch {
      setCopiedSecret(false);
    }
  }

  async function handleSignOut() {
    await logout();
    router.replace("/auth");
  }

  return (
    <div className="max-w-5xl space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800 pb-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-zinc-100">
            Account & Security
          </h1>
          <p className="mt-1 text-sm text-zinc-400">
            Identity profile, active refresh sessions, and scoped API keys.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              void refreshAuth();
              void loadAccountData();
            }}
            className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-2 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
          >
            Refresh
          </button>
          <button
            type="button"
            onClick={() => void handleSignOut()}
            className="rounded-lg border border-rose-800/70 bg-rose-950/30 px-3 py-2 text-xs font-medium text-rose-200 hover:bg-rose-900/40"
          >
            Sign Out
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

      {/* Profile Summary */}
      <section className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-6 space-y-4">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
          Profile
        </h2>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <p className="text-xs text-zinc-500">Email</p>
            <p className="mt-1 font-mono text-sm text-zinc-100 break-all">
              {user?.email ?? "—"}
            </p>
          </div>
          <div>
            <p className="text-xs text-zinc-500">Role</p>
            <p className="mt-1">
              <span
                className={`inline-block rounded border px-2 py-0.5 font-mono text-xs uppercase ${
                  user?.role === "admin"
                    ? "border-amber-700/60 bg-amber-950/60 text-amber-300"
                    : "border-cyan-800/60 bg-cyan-950/60 text-cyan-300"
                }`}
              >
                {user?.role ?? "—"}
              </span>
            </p>
          </div>
          <div>
            <p className="text-xs text-zinc-500">External User ID</p>
            <p className="mt-1 font-mono text-xs text-zinc-200 break-all">
              {user?.external_user_id ?? "Not linked"}
            </p>
          </div>
          <div>
            <p className="text-xs text-zinc-500">Status & Created</p>
            <p className="mt-1 text-xs text-zinc-200">
              <span className={user?.is_active ? "text-emerald-400" : "text-rose-400"}>
                {user?.is_active ? "active" : "inactive"}
              </span>{" "}
              · {formatDate(user?.created_at)}
            </p>
          </div>
        </div>

        <div>
          <p className="text-xs text-zinc-500 mb-1.5">Effective Scopes</p>
          <div className="flex flex-wrap gap-1.5">
            {(user?.scopes && user.scopes.length > 0 ? user.scopes : ["*"]).map(
              (scope) => (
                <span
                  key={scope}
                  className="rounded border border-zinc-700 bg-zinc-950 px-2 py-0.5 font-mono text-[11px] text-cyan-300"
                >
                  {scope}
                </span>
              )
            )}
          </div>
        </div>
      </section>

      {/* Active Sessions */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
            Active & Recent Sessions
          </h2>
          {loading && <span className="text-xs text-zinc-500">Loading...</span>}
        </div>
        <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
              <tr>
                <th className="px-4 py-3">IP Address</th>
                <th className="px-4 py-3">User Agent</th>
                <th className="px-4 py-3">Created</th>
                <th className="px-4 py-3">Expires</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/80">
              {sessions.map((s) => (
                <tr key={s.id}>
                  <td className="px-4 py-3 font-mono text-xs text-zinc-200">
                    {s.ip_address ?? "—"}
                    {s.is_current && (
                      <span className="ml-2 rounded border border-cyan-800/60 bg-cyan-950/60 px-1.5 py-0.5 text-[10px] text-cyan-300">
                        current
                      </span>
                    )}
                  </td>
                  <td
                    className="px-4 py-3 max-w-xs truncate text-xs text-zinc-400"
                    title={s.user_agent ?? undefined}
                  >
                    {s.user_agent ?? "—"}
                  </td>
                  <td className="px-4 py-3 text-xs text-zinc-400">
                    {formatDate(s.created_at)}
                  </td>
                  <td className="px-4 py-3 text-xs text-zinc-400">
                    {formatDate(s.expires_at)}
                  </td>
                  <td className="px-4 py-3 font-mono text-xs">
                    {s.revoked_at ? (
                      <span className="text-rose-400">revoked</span>
                    ) : (
                      <span className="text-emerald-400">active</span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    {!s.revoked_at && (
                      <button
                        type="button"
                        onClick={() => void handleRevokeSession(s.id)}
                        className="text-xs text-rose-300 hover:text-rose-200 underline"
                      >
                        Revoke
                      </button>
                    )}
                  </td>
                </tr>
              ))}
              {!loading && sessions.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-xs text-zinc-500">
                    No active sessions returned.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* API Keys Management */}
      <section className="space-y-4">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
          API Keys
        </h2>

        <form
          onSubmit={(e) => void handleCreateKey(e)}
          className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-5 space-y-4"
        >
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div>
              <label className="block text-xs uppercase text-zinc-400">
                Key Name
              </label>
              <input
                type="text"
                required
                minLength={2}
                value={newKeyName}
                onChange={(e) => setNewKeyName(e.target.value)}
                className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-xs uppercase text-zinc-400">
                Rate Limit (RPM)
              </label>
              <input
                type="number"
                min={1}
                max={6000}
                value={rateLimitRpm}
                onChange={(e) => setRateLimitRpm(Number(e.target.value) || 120)}
                className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-xs uppercase text-zinc-400">
                Expires In (Days, optional)
              </label>
              <input
                type="number"
                min={1}
                max={3650}
                value={expiresInDays}
                onChange={(e) => setExpiresInDays(e.target.value)}
                placeholder="Never"
                className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>
          </div>

          <div>
            <p className="text-xs uppercase text-zinc-400 mb-2">Scopes</p>
            <div className="flex flex-wrap gap-2">
              {availableScopes.map((scope) => {
                const checked = selectedScopes.includes(scope);
                return (
                  <label
                    key={scope}
                    className={`cursor-pointer rounded-lg border px-2.5 py-1 font-mono text-xs transition-colors ${
                      checked
                        ? "border-cyan-600 bg-cyan-950/60 text-cyan-200"
                        : "border-zinc-700 bg-zinc-950 text-zinc-400 hover:border-zinc-600"
                    }`}
                  >
                    <input
                      type="checkbox"
                      className="sr-only"
                      checked={checked}
                      onChange={() => toggleScope(scope)}
                    />
                    {scope}
                  </label>
                );
              })}
            </div>
          </div>

          <button
            type="submit"
            disabled={creatingKey}
            className="rounded-lg bg-cyan-500 px-4 py-2 text-sm font-semibold text-zinc-950 hover:bg-cyan-400 disabled:opacity-50"
          >
            {creatingKey ? "Generating..." : "Create API Key"}
          </button>
        </form>

        {createdKey && (
          <div className="rounded-xl border border-amber-700/70 bg-amber-950/30 p-4 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <p className="text-xs font-semibold uppercase text-amber-300">
                One-Time Plaintext Secret — Copy Now (Shown Once)
              </p>
              <button
                type="button"
                onClick={() => void handleCopySecret()}
                className="rounded border border-amber-700/60 bg-amber-950/70 px-2.5 py-1 text-xs text-amber-200 hover:bg-amber-900/60"
              >
                {copiedSecret ? "Copied" : "Copy Key"}
              </button>
            </div>
            <p className="font-mono text-xs break-all text-zinc-100 select-all">
              {createdKey.api_key}
            </p>
          </div>
        )}

        <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
              <tr>
                <th className="px-4 py-3">Name</th>
                <th className="px-4 py-3">Prefix</th>
                <th className="px-4 py-3">Scopes</th>
                <th className="px-4 py-3">RPM</th>
                <th className="px-4 py-3">Last Used</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/80">
              {keys.map((k) => (
                <tr key={k.id}>
                  <td className="px-4 py-3 text-zinc-100">{k.name}</td>
                  <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                    {k.key_prefix}…
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex flex-wrap gap-1">
                      {k.scopes.map((s) => (
                        <span
                          key={s}
                          className="rounded border border-zinc-700 bg-zinc-950 px-1.5 py-0.5 font-mono text-[10px] text-zinc-300"
                        >
                          {s}
                        </span>
                      ))}
                    </div>
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                    {k.rate_limit_rpm}
                  </td>
                  <td className="px-4 py-3 text-xs text-zinc-400">
                    {formatDate(k.last_used_at)}
                  </td>
                  <td className="px-4 py-3 font-mono text-xs">
                    {k.revoked_at ? (
                      <span className="text-rose-400">revoked</span>
                    ) : (
                      <span className="text-emerald-400">active</span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    {!k.revoked_at && (
                      <button
                        type="button"
                        onClick={() => void handleRevokeKey(k.id)}
                        className="text-xs text-rose-300 hover:text-rose-200 underline"
                      >
                        Revoke
                      </button>
                    )}
                  </td>
                </tr>
              ))}
              {!loading && keys.length === 0 && (
                <tr>
                  <td colSpan={7} className="px-4 py-6 text-center text-xs text-zinc-500">
                    No API keys issued yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

export default function AccountPage() {
  return (
    <RequireAuth>
      <AccountContent />
    </RequireAuth>
  );
}
