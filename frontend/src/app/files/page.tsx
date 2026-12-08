"use client";

import { useCallback, useEffect, useState } from "react";
import { RequireAuth } from "@/context/AuthContext";
import { ApiError, niraApi } from "@/lib/api";
import type { Conversation, FileRecord } from "@/types/api";

const ARTIFACT_TYPES = [
  "upload",
  "context_document",
  "reference",
  "image_input",
  "audio_input",
  "video_input",
];

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function FilesVaultContent() {
  const [files, setFiles] = useState<FileRecord[]>([]);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [busyFileId, setBusyFileId] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [conversationId, setConversationId] = useState<string>("");
  const [artifactType, setArtifactType] = useState<string>("upload");

  const loadFiles = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    const [filesRes, convsRes] = await Promise.allSettled([
      niraApi.listFiles({ include_deleted: includeDeleted }),
      niraApi.listConversations(),
    ]);

    if (filesRes.status === "fulfilled") {
      setFiles(filesRes.value);
    } else {
      const err = filesRes.reason;
      setErrorMsg(
        err instanceof ApiError
          ? err.detail
          : "Failed to load files from backend"
      );
    }

    if (convsRes.status === "fulfilled") {
      setConversations(convsRes.value);
    }
    setLoading(false);
  }, [includeDeleted]);

  useEffect(() => {
    void loadFiles();
  }, [loadFiles]);

  async function handleUpload(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedFile) return;
    setUploading(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const uploaded = await niraApi.uploadFile(selectedFile, {
        conversation_id: conversationId || undefined,
        artifact_type: artifactType || undefined,
      });
      setStatusMsg(`Uploaded "${uploaded.original_filename}".`);
      setSelectedFile(null);
      await loadFiles();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "File upload failed");
    } finally {
      setUploading(false);
    }
  }

  async function handleDownload(file: FileRecord) {
    setBusyFileId(file.id);
    setErrorMsg(null);
    try {
      const { blob, filename } = await niraApi.downloadFileBlob(file.id);
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename ?? file.original_filename ?? `file-${file.id}`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Download failed");
    } finally {
      setBusyFileId(null);
    }
  }

  async function handleSoftDelete(fileId: string) {
    setBusyFileId(fileId);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await niraApi.deleteFile(fileId);
      setStatusMsg("File soft-deleted.");
      await loadFiles();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Soft delete failed");
    } finally {
      setBusyFileId(null);
    }
  }

  async function handleRestore(fileId: string) {
    setBusyFileId(fileId);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await niraApi.restoreFile(fileId);
      setStatusMsg("File restored.");
      await loadFiles();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Restore failed");
    } finally {
      setBusyFileId(null);
    }
  }

  return (
    <div className="max-w-6xl space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-800 pb-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-zinc-100">
            Files & Artifacts Vault
          </h1>
          <p className="mt-1 text-sm text-zinc-400">
            Upload, inspect retention lifecycle, download securely, soft-delete, or restore artifacts.
          </p>
        </div>
        <div className="flex items-center gap-3">
          <label className="flex items-center gap-2 text-xs text-zinc-300 cursor-pointer">
            <input
              type="checkbox"
              checked={includeDeleted}
              onChange={(e) => setIncludeDeleted(e.target.checked)}
              className="rounded border-zinc-700 bg-zinc-950 text-cyan-500 focus:ring-cyan-500"
            />
            Include soft-deleted
          </label>
          <button
            type="button"
            onClick={() => void loadFiles()}
            disabled={loading}
            className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-2 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
          >
            {loading ? "Loading..." : "Refresh"}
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

      {/* Upload Form */}
      <form
        onSubmit={(e) => void handleUpload(e)}
        className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-5 space-y-4"
      >
        <h2 className="text-sm font-semibold uppercase tracking-wider text-zinc-400">
          Upload New File / Artifact
        </h2>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          <div>
            <label className="block text-xs uppercase text-zinc-400">File</label>
            <input
              type="file"
              required
              onChange={(e) => setSelectedFile(e.target.files?.[0] ?? null)}
              className="mt-1.5 block w-full text-xs text-zinc-300 file:mr-3 file:rounded-lg file:border file:border-zinc-700 file:bg-zinc-950 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-zinc-200 hover:file:bg-zinc-800"
            />
          </div>
          <div>
            <label className="block text-xs uppercase text-zinc-400">
              Artifact Type
            </label>
            <select
              value={artifactType}
              onChange={(e) => setArtifactType(e.target.value)}
              className="mt-1.5 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 focus:border-cyan-500 focus:outline-none"
            >
              {ARTIFACT_TYPES.map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-xs uppercase text-zinc-400">
              Conversation (Optional)
            </label>
            <select
              value={conversationId}
              onChange={(e) => setConversationId(e.target.value)}
              className="mt-1.5 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 focus:border-cyan-500 focus:outline-none"
            >
              <option value="">Vault-wide (unattached)</option>
              {conversations.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.title || c.id.slice(0, 8)}
                </option>
              ))}
            </select>
          </div>
        </div>
        <button
          type="submit"
          disabled={!selectedFile || uploading}
          className="rounded-lg bg-cyan-500 px-4 py-2 text-sm font-semibold text-zinc-950 hover:bg-cyan-400 disabled:opacity-50"
        >
          {uploading ? "Uploading..." : "Upload File"}
        </button>
      </form>

      {/* Files Table */}
      <div className="overflow-x-auto rounded-xl border border-zinc-800 bg-zinc-900/40">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-zinc-800 bg-zinc-900/80 text-xs uppercase text-zinc-400">
            <tr>
              <th className="px-4 py-3">File</th>
              <th className="px-4 py-3">Artifact & Retention</th>
              <th className="px-4 py-3">Size</th>
              <th className="px-4 py-3">Expires At</th>
              <th className="px-4 py-3">State</th>
              <th className="px-4 py-3">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-800/80">
            {files.map((f) => {
              const isDeleted = Boolean(f.deleted_at);
              const isBusy = busyFileId === f.id;
              return (
                <tr key={f.id} className={isDeleted ? "opacity-75 bg-zinc-950/50" : ""}>
                  <td className="px-4 py-3">
                    <p className="font-medium text-zinc-100">{f.original_filename}</p>
                    <p className="font-mono text-[11px] text-zinc-500">
                      {f.mime_type}
                      {f.modality ? ` · ${f.modality}` : ""}
                    </p>
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex flex-wrap gap-1.5">
                      <span className="rounded border border-cyan-800/60 bg-cyan-950/60 px-1.5 py-0.5 font-mono text-[11px] text-cyan-300">
                        {f.artifact_type ?? f.kind ?? "upload"}
                      </span>
                      <span className="rounded border border-zinc-700 bg-zinc-950 px-1.5 py-0.5 font-mono text-[11px] text-zinc-300">
                        {f.retention_policy ?? "default"}
                      </span>
                    </div>
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-zinc-300">
                    {formatBytes(f.size_bytes)}
                  </td>
                  <td className="px-4 py-3 text-xs text-zinc-400">
                    {formatDate(f.expires_at)}
                  </td>
                  <td className="px-4 py-3">
                    {isDeleted ? (
                      <span className="rounded border border-rose-800/60 bg-rose-950/60 px-2 py-0.5 font-mono text-[11px] text-rose-300">
                        soft-deleted
                      </span>
                    ) : (
                      <span className="rounded border border-emerald-800/60 bg-emerald-950/60 px-2 py-0.5 font-mono text-[11px] text-emerald-300">
                        {f.processing_status ?? "active"}
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-3 text-xs">
                      {!isDeleted && (
                        <>
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void handleDownload(f)}
                            className="text-cyan-300 hover:text-cyan-200 underline disabled:opacity-50"
                          >
                            Download
                          </button>
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void handleSoftDelete(f.id)}
                            className="text-rose-300 hover:text-rose-200 underline disabled:opacity-50"
                          >
                            Soft Delete
                          </button>
                        </>
                      )}
                      {isDeleted && (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleRestore(f.id)}
                          className="text-emerald-300 hover:text-emerald-200 underline disabled:opacity-50"
                        >
                          Restore
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
            {!loading && files.length === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-xs text-zinc-500">
                  No files in vault.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function FilesPage() {
  return (
    <RequireAuth>
      <FilesVaultContent />
    </RequireAuth>
  );
}
