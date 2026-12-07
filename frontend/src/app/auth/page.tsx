"use client";

import { useState } from "react";
import { niraApi } from "@/lib/api";
import type { ApiKeyCreated, ApiKeySummary, TokenResponse, UserMeResponse } from "@/types/api";

export default function AuthAndKeysPage() {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [tokens, setTokens] = useState<TokenResponse | null>(null);
  const [me, setMe] = useState<UserMeResponse | null>(null);
  const [keys, setKeys] = useState<ApiKeySummary[]>([]);
  const [newKeyName, setNewKeyName] = useState("local-integration");
  const [createdKey, setCreatedKey] = useState<ApiKeyCreated | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  async function refreshSessionData(accessToken: string) {
    const [profile, apiKeys] = await Promise.all([
      niraApi.me(accessToken),
      niraApi.listApiKeys(accessToken),
    ]);
    setMe(profile);
    setKeys(apiKeys);
  }

  async function handleAuthSubmit(e: React.FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res =
        mode === "register"
          ? await niraApi.register(email, password)
          : await niraApi.login(email, password);
      if (typeof window !== "undefined") {
        window.sessionStorage.setItem("nira_access_token", res.access_token);
      }
      setTokens(res);
      await refreshSessionData(res.access_token);
      setStatusMsg(`Authenticated as ${res.email} (${res.role})`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Authentication failed");
    }
  }

  async function handleCreateKey(e: React.FormEvent) {
    e.preventDefault();
    if (!tokens) return;
    setErrorMsg(null);
    try {
      const created = await niraApi.createApiKey(tokens.access_token, newKeyName);
      setCreatedKey(created);
      await refreshSessionData(tokens.access_token);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to create API key");
    }
  }

  async function handleRevoke(keyId: string) {
    if (!tokens) return;
    setErrorMsg(null);
    try {
      await niraApi.revokeApiKey(tokens.access_token, keyId);
      await refreshSessionData(tokens.access_token);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to revoke API key");
    }
  }

  async function handleLogout() {
    if (!tokens) return;
    await niraApi.logout(tokens.refresh_token, tokens.access_token);
    if (typeof window !== "undefined") {
      window.sessionStorage.removeItem("nira_access_token");
    }
    setTokens(null);
    setMe(null);
    setKeys([]);
    setCreatedKey(null);
    setStatusMsg("Signed out");
  }

  return (
    <div className="max-w-4xl space-y-8">
      <div className="border-b border-zinc-800 pb-6">
        <h1 className="text-2xl font-semibold tracking-tight text-zinc-100">
          Authentication & API Keys
        </h1>
        <p className="mt-1 text-sm text-zinc-400">
          Session management, Argon2 user accounts, and scoped API keys for external integrations.
        </p>
      </div>

      {errorMsg && (
        <div className="rounded-xl border border-rose-800/70 bg-rose-950/40 p-3 text-sm text-rose-200">
          {errorMsg}
        </div>
      )}
      {statusMsg && (
        <div className="rounded-xl border border-emerald-800/70 bg-emerald-950/40 p-3 text-sm text-emerald-200">
          {statusMsg}
        </div>
      )}

      {!tokens ? (
        <form
          onSubmit={handleAuthSubmit}
          className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-6 space-y-4 max-w-md"
        >
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => setMode("login")}
              className={`rounded-lg px-3 py-1.5 text-sm font-medium ${
                mode === "login"
                  ? "bg-cyan-500 text-zinc-950"
                  : "bg-zinc-800 text-zinc-300"
              }`}
            >
              Login
            </button>
            <button
              type="button"
              onClick={() => setMode("register")}
              className={`rounded-lg px-3 py-1.5 text-sm font-medium ${
                mode === "register"
                  ? "bg-cyan-500 text-zinc-950"
                  : "bg-zinc-800 text-zinc-300"
              }`}
            >
              Register
            </button>
          </div>

          <div>
            <label className="block text-xs uppercase text-zinc-400">Email</label>
            <input
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 focus:border-cyan-500 focus:outline-none"
              placeholder="architect@example.com"
            />
          </div>

          <div>
            <label className="block text-xs uppercase text-zinc-400">Password</label>
            <input
              type="password"
              required
              minLength={8}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 focus:border-cyan-500 focus:outline-none"
              placeholder="Minimum 8 characters"
            />
          </div>

          <button
            type="submit"
            className="w-full rounded-lg bg-cyan-500 px-4 py-2 text-sm font-semibold text-zinc-950 hover:bg-cyan-400"
          >
            {mode === "register" ? "Create Account" : "Sign In"}
          </button>
        </form>
      ) : (
        <div className="space-y-6">
          <div className="flex items-center justify-between rounded-xl border border-zinc-800 bg-zinc-900/60 p-5">
            <div>
              <p className="text-xs uppercase text-zinc-500">Signed-in Actor</p>
              <p className="mt-1 font-mono text-sm text-zinc-100">
                {me?.email} · role: <span className="text-cyan-300">{me?.role}</span>
              </p>
            </div>
            <button
              onClick={() => void handleLogout()}
              className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-sm text-zinc-200 hover:bg-zinc-800"
            >
              Sign Out
            </button>
          </div>

          <form
            onSubmit={handleCreateKey}
            className="flex flex-wrap items-end gap-3 rounded-xl border border-zinc-800 bg-zinc-900/60 p-5"
          >
            <div className="flex-1 min-w-[220px]">
              <label className="block text-xs uppercase text-zinc-400">New API Key Name</label>
              <input
                type="text"
                required
                value={newKeyName}
                onChange={(e) => setNewKeyName(e.target.value)}
                className="mt-1 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100"
              />
            </div>
            <button
              type="submit"
              className="rounded-lg bg-cyan-500 px-4 py-2 text-sm font-semibold text-zinc-950 hover:bg-cyan-400"
            >
              Generate API Key
            </button>
          </form>

          {createdKey && (
            <div className="rounded-xl border border-amber-700/60 bg-amber-950/30 p-4 space-y-1">
              <p className="text-xs font-semibold uppercase text-amber-300">
                Copy now — shown once
              </p>
              <p className="font-mono text-xs break-all text-zinc-100">{createdKey.api_key}</p>
            </div>
          )}

          <div className="overflow-hidden rounded-xl border border-zinc-800 bg-zinc-900/40">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
                <tr>
                  <th className="px-4 py-3">Name</th>
                  <th className="px-4 py-3">Prefix</th>
                  <th className="px-4 py-3">RPM Limit</th>
                  <th className="px-4 py-3">Status</th>
                  <th className="px-4 py-3">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/80">
                {keys.map((k) => (
                  <tr key={k.id}>
                    <td className="px-4 py-3 text-zinc-100">{k.name}</td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-300">{k.key_prefix}…</td>
                    <td className="px-4 py-3 font-mono text-xs text-zinc-300">{k.rate_limit_rpm}</td>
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
                          onClick={() => void handleRevoke(k.id)}
                          className="text-xs text-rose-300 hover:text-rose-200 underline"
                        >
                          Revoke
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
                {keys.length === 0 && (
                  <tr>
                    <td colSpan={5} className="px-4 py-6 text-center text-xs text-zinc-500">
                      No API keys issued yet.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
