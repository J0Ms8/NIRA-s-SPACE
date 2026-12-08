"use client";

import { useCallback, useEffect, useState } from "react";
import { RequireAdmin, useAuth } from "@/context/AuthContext";
import { ApiError, niraApi } from "@/lib/api";
import type { AdminUserSummary } from "@/types/api";

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function AdminUsersContent() {
  const { user: currentUser } = useAuth();
  const [users, setUsers] = useState<AdminUserSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyUserId, setBusyUserId] = useState<string | null>(null);
  const [externalIdDrafts, setExternalIdDrafts] = useState<Record<string, string>>({});
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const loadUsers = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const list = await niraApi.listAdminUsers();
      setUsers(list);
      const drafts: Record<string, string> = {};
      for (const u of list) {
        drafts[u.id] = u.external_user_id ?? "";
      }
      setExternalIdDrafts(drafts);
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Failed to load users");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadUsers();
  }, [loadUsers]);

  async function handlePatchUser(
    userId: string,
    payload: { is_active?: boolean; role?: string; external_user_id?: string | null },
    successLabel: string
  ) {
    setBusyUserId(userId);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const updated = await niraApi.updateAdminUser(userId, payload);
      setUsers((prev) => prev.map((u) => (u.id === userId ? updated : u)));
      setExternalIdDrafts((prev) => ({
        ...prev,
        [userId]: updated.external_user_id ?? "",
      }));
      setStatusMsg(successLabel);
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Failed to update user");
    } finally {
      setBusyUserId(null);
    }
  }

  return (
    <div className="max-w-6xl space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800 pb-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-zinc-100">
            Users & Role Governance
          </h1>
          <p className="mt-1 text-sm text-zinc-400">
            Manage user activation, role assignments, and external platform identity mapping.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadUsers()}
          disabled={loading}
          className="rounded-lg border border-zinc-700 bg-zinc-900 px-4 py-2 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
        >
          {loading ? "Loading..." : "Refresh Users"}
        </button>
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

      <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
            <tr>
              <th className="px-4 py-3">User</th>
              <th className="px-4 py-3">Role</th>
              <th className="px-4 py-3">Status</th>
              <th className="px-4 py-3">External User ID</th>
              <th className="px-4 py-3">Created</th>
              <th className="px-4 py-3">Controls</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-800/80">
            {users.map((u) => {
              const isBusy = busyUserId === u.id;
              const isSelf = currentUser?.id === u.id;
              const draftExt = externalIdDrafts[u.id] ?? "";
              const extChanged = draftExt !== (u.external_user_id ?? "");
              return (
                <tr key={u.id}>
                  <td className="px-4 py-3">
                    <p className="font-medium text-zinc-100">
                      {u.email}
                      {isSelf && (
                        <span className="ml-2 rounded border border-cyan-800/60 bg-cyan-950/60 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                          you
                        </span>
                      )}
                    </p>
                    <p className="font-mono text-[11px] text-zinc-500">{u.id}</p>
                  </td>
                  <td className="px-4 py-3">
                    <select
                      aria-label={`Role for ${u.email}`}
                      disabled={isBusy}
                      value={u.role}
                      onChange={(e) =>
                        void handlePatchUser(
                          u.id,
                          { role: e.target.value },
                          `Updated role for ${u.email} to ${e.target.value}.`
                        )
                      }
                      className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-zinc-100"
                    >
                      <option value="user">user</option>
                      <option value="admin">admin</option>
                    </select>
                  </td>
                  <td className="px-4 py-3">
                    <span
                      className={`rounded border px-2 py-0.5 font-mono text-[11px] uppercase ${
                        u.is_active
                          ? "border-emerald-800/60 bg-emerald-950/60 text-emerald-300"
                          : "border-rose-800/60 bg-rose-950/60 text-rose-300"
                      }`}
                    >
                      {u.is_active ? "active" : "disabled"}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-2">
                      <input
                        type="text"
                        value={draftExt}
                        disabled={isBusy}
                        placeholder="external_user_id"
                        onChange={(e) =>
                          setExternalIdDrafts((prev) => ({
                            ...prev,
                            [u.id]: e.target.value,
                          }))
                        }
                        className="w-44 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1 font-mono text-xs text-zinc-100 placeholder:text-zinc-600 focus:border-cyan-500 focus:outline-none"
                      />
                      {extChanged && (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            void handlePatchUser(
                              u.id,
                              {
                                external_user_id: draftExt.trim()
                                  ? draftExt.trim()
                                  : null,
                              },
                              `Updated external_user_id for ${u.email}.`
                            )
                          }
                          className="rounded border border-cyan-700/60 bg-cyan-950/60 px-2 py-1 text-[11px] text-cyan-200 hover:bg-cyan-900/60"
                        >
                          Save
                        </button>
                      )}
                    </div>
                  </td>
                  <td className="px-4 py-3 text-xs text-zinc-400">
                    {formatDate(u.created_at)}
                  </td>
                  <td className="px-4 py-3">
                    <button
                      type="button"
                      disabled={isBusy || isSelf}
                      onClick={() =>
                        void handlePatchUser(
                          u.id,
                          { is_active: !u.is_active },
                          `${u.email} ${!u.is_active ? "activated" : "deactivated"}.`
                        )
                      }
                      className={`text-xs underline disabled:opacity-40 ${
                        u.is_active
                          ? "text-rose-300 hover:text-rose-200"
                          : "text-emerald-300 hover:text-emerald-200"
                      }`}
                    >
                      {u.is_active ? "Deactivate" : "Activate"}
                    </button>
                  </td>
                </tr>
              );
            })}
            {!loading && users.length === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-xs text-zinc-500">
                  No users found.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function AdminUsersPage() {
  return (
    <RequireAdmin>
      <AdminUsersContent />
    </RequireAdmin>
  );
}
