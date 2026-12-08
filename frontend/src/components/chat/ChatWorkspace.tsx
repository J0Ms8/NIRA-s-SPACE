"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, niraApi, streamChatCompletion } from "@/lib/api";
import { filterManualSelectableModels } from "@/lib/model-utils";
import { RoutingDecisionPanel } from "@/components/chat/RoutingDecisionPanel";
import type {
  ChatMessageRecord,
  Conversation,
  ConversationDetail,
  FileRecord,
  InferenceMetrics,
  MessageArtifactBadge,
  MetricProvenance,
  ModelPublicResponse,
  RoutingDecision,
  TokenUsage,
} from "@/types/api";

interface LocalTurn {
  localId: string;
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  createdAt: string;
  modelId?: string | null;
  runtime?: string | null;
  selectionMode?: "auto" | "explicit" | string | null;
  routing?: RoutingDecision | null;
  metrics?: InferenceMetrics | null;
  tokenUsage?: TokenUsage | null;
  latencyMs?: number | null;
  measurementQuality?: MetricProvenance | string | null;
  executionId?: string | null;
  requestId?: string | null;
  externalOperationId?: string | null;
  contextMeta?: Record<string, unknown> | null;
  artifacts?: MessageArtifactBadge[];
  artifactIds?: string[];
  isStreaming?: boolean;
  errorText?: string | null;
}

function recordToTurn(msg: ChatMessageRecord): LocalTurn {
  return {
    localId: msg.id,
    role: msg.role,
    content: msg.content,
    createdAt: msg.created_at,
    modelId: msg.model_used_id,
    runtime: msg.routing_decision?.runtime ?? null,
    selectionMode:
      msg.routing_decision?.routing_mode ??
      (msg.routing_decision ? "auto" : null),
    routing: msg.routing_decision ?? null,
    metrics: null,
    tokenUsage: msg.token_usage ?? null,
    latencyMs: msg.latency_ms ?? null,
    measurementQuality: msg.token_usage?.source ?? null,
    executionId: msg.execution_id ?? null,
    requestId: msg.routing_decision?.request_id ?? null,
    externalOperationId: null,
    contextMeta: msg.context_meta ?? null,
    artifacts: msg.artifacts ?? [],
    artifactIds: msg.artifact_ids ?? [],
  };
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function ChatWorkspace() {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [activeConvDetail, setActiveConvDetail] =
    useState<ConversationDetail | null>(null);
  const [turns, setTurns] = useState<LocalTurn[]>([]);
  const [models, setModels] = useState<ModelPublicResponse[]>([]);
  const [vaultFiles, setVaultFiles] = useState<FileRecord[]>([]);

  const [mode, setMode] = useState<"auto" | "manual">("auto");
  const [selectedModelId, setSelectedModelId] = useState<string>("");
  const [useServerContext, setUseServerContext] = useState<boolean>(true);
  const [prompt, setPrompt] = useState<string>("");
  const [attachedFiles, setAttachedFiles] = useState<FileRecord[]>([]);

  const [showVaultPicker, setShowVaultPicker] = useState(false);
  const [showMemoryDrawer, setShowMemoryDrawer] = useState(false);
  const [previewDecision, setPreviewDecision] = useState<RoutingDecision | null>(
    null
  );
  const [previewingRoute, setPreviewingRoute] = useState(false);

  const [renamingConvId, setRenamingConvId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState<string>("");

  const [loadingInit, setLoadingInit] = useState(true);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [uploadingFile, setUploadingFile] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [conversationsSupported, setConversationsSupported] = useState(true);

  const abortRef = useRef<AbortController | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const manualSelectableModels = useMemo(
    () => filterManualSelectableModels(models),
    [models]
  );

  const vaultFileMap = useMemo(() => {
    const map = new Map<string, FileRecord>();
    for (const f of vaultFiles) {
      map.set(f.id, f);
    }
    return map;
  }, [vaultFiles]);

  useEffect(() => {
    if (
      mode === "manual" &&
      manualSelectableModels.length > 0 &&
      !manualSelectableModels.some((m) => m.model_id === selectedModelId)
    ) {
      setSelectedModelId(manualSelectableModels[0].model_id);
    }
  }, [mode, manualSelectableModels, selectedModelId]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns.length, streaming]);

  const loadConversation = useCallback(async (convId: string) => {
    setActiveConvId(convId);
    setLoadingMessages(true);
    setBannerError(null);
    setPreviewDecision(null);
    try {
      const [detail, msgs] = await Promise.all([
        niraApi.getConversation(convId),
        niraApi.getConversationMessages(convId),
      ]);
      setActiveConvDetail(detail);
      setTurns(msgs.map(recordToTurn));
      const normalizedMode = (detail.default_mode || "auto").toLowerCase();
      if (normalizedMode === "manual" && detail.default_model_id) {
        setMode("manual");
        setSelectedModelId(detail.default_model_id);
      } else {
        setMode("auto");
      }
    } catch (err) {
      setBannerError(
        err instanceof ApiError ? err.detail : "Failed to load conversation"
      );
    } finally {
      setLoadingMessages(false);
    }
  }, []);

  const refreshSidebarData = useCallback(async () => {
    const [convsRes, modelsRes, filesRes] = await Promise.allSettled([
      niraApi.listConversations(),
      niraApi.listModels({ routable_only: true }),
      niraApi.listFiles({ include_deleted: false }),
    ]);

    if (convsRes.status === "fulfilled") {
      setConversations(convsRes.value);
      setConversationsSupported(true);
    } else if (
      convsRes.reason instanceof ApiError &&
      convsRes.reason.status === 404
    ) {
      setConversationsSupported(false);
    }

    if (modelsRes.status === "fulfilled") {
      setModels(modelsRes.value);
    } else {
      const err = modelsRes.reason;
      setBannerError(
        `Models catalog: ${err instanceof ApiError ? err.detail : "unavailable"}`
      );
    }

    if (filesRes.status === "fulfilled") {
      setVaultFiles(filesRes.value);
    }
  }, []);

  useEffect(() => {
    let mounted = true;
    (async () => {
      setLoadingInit(true);
      await refreshSidebarData();
      if (mounted) {
        setLoadingInit(false);
      }
    })();
    return () => {
      mounted = false;
    };
  }, [refreshSidebarData]);

  async function handleNewChat() {
    setBannerError(null);
    setPreviewDecision(null);
    setAttachedFiles([]);
    if (!conversationsSupported) {
      setActiveConvId(null);
      setActiveConvDetail(null);
      setTurns([]);
      return;
    }
    try {
      const created = await niraApi.createConversation({
        default_mode: mode.toUpperCase(),
        default_model_id: mode === "manual" ? selectedModelId || null : null,
      });
      setConversations((prev) => [created, ...prev]);
      setActiveConvId(created.id);
      setActiveConvDetail(created);
      setTurns([]);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setConversationsSupported(false);
        setActiveConvId(null);
        setActiveConvDetail(null);
        setTurns([]);
      } else {
        setBannerError(
          err instanceof ApiError ? err.detail : "Failed to create conversation"
        );
      }
    }
  }

  async function handleRenameSubmit(convId: string) {
    const trimmed = renameDraft.trim();
    if (!trimmed) {
      setRenamingConvId(null);
      return;
    }
    try {
      const updated = await niraApi.updateConversation(convId, {
        title: trimmed,
      });
      setConversations((prev) =>
        prev.map((c) => (c.id === convId ? { ...c, title: updated.title } : c))
      );
      if (activeConvDetail?.id === convId) {
        setActiveConvDetail(updated);
      }
    } catch (err) {
      setBannerError(
        err instanceof ApiError ? err.detail : "Failed to rename conversation"
      );
    } finally {
      setRenamingConvId(null);
    }
  }

  async function handleDeleteConversation(convId: string) {
    try {
      await niraApi.deleteConversation(convId);
      setConversations((prev) => prev.filter((c) => c.id !== convId));
      if (activeConvId === convId) {
        setActiveConvId(null);
        setActiveConvDetail(null);
        setTurns([]);
      }
    } catch (err) {
      setBannerError(
        err instanceof ApiError ? err.detail : "Failed to delete conversation"
      );
    }
  }

  async function handleUploadAttachment(file: File) {
    setUploadingFile(true);
    setBannerError(null);
    try {
      const uploaded = await niraApi.uploadFile(file, {
        conversation_id: activeConvId ?? undefined,
        artifact_type: "upload",
      });
      setVaultFiles((prev) => [uploaded, ...prev]);
      setAttachedFiles((prev) =>
        prev.some((f) => f.id === uploaded.id) ? prev : [...prev, uploaded]
      );
    } catch (err) {
      setBannerError(
        err instanceof ApiError ? err.detail : "Failed to upload attachment"
      );
    } finally {
      setUploadingFile(false);
    }
  }

  async function handleDownloadArtifact(fileId: string, fallbackName: string) {
    try {
      const { blob, filename } = await niraApi.downloadFileBlob(fileId);
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename ?? fallbackName;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setBannerError(err instanceof ApiError ? err.detail : "Download failed");
    }
  }

  async function handlePreviewRoute() {
    if (!prompt.trim() || mode !== "auto") return;
    setPreviewingRoute(true);
    setBannerError(null);
    try {
      const decision = await niraApi.previewRoute({
        message: prompt.trim(),
        conversation_id: activeConvId,
        stream: true,
      });
      setPreviewDecision(decision);
    } catch (err) {
      setBannerError(
        err instanceof ApiError ? err.detail : "Route preview failed"
      );
    } finally {
      setPreviewingRoute(false);
    }
  }

  async function handleSend(e?: React.FormEvent) {
    e?.preventDefault();
    const trimmed = prompt.trim();
    if (!trimmed || streaming) return;

    if (mode === "manual" && !selectedModelId) {
      setBannerError("No routable manual model selected.");
      return;
    }

    setBannerError(null);
    setPreviewDecision(null);

    let convId = activeConvId;
    if (!convId && conversationsSupported) {
      try {
        const created = await niraApi.createConversation({
          title: trimmed.slice(0, 60),
          default_mode: mode.toUpperCase(),
          default_model_id: mode === "manual" ? selectedModelId : null,
        });
        convId = created.id;
        setActiveConvId(created.id);
        setActiveConvDetail(created);
        setConversations((prev) => [created, ...prev]);
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) {
          setConversationsSupported(false);
        }
      }
    }

    const artifactIds = attachedFiles.map((f) => f.id);
    const userArtifacts: MessageArtifactBadge[] = attachedFiles.map((f) => ({
      id: f.id,
      file_id: f.id,
      original_filename: f.original_filename,
      filename: f.original_filename,
      mime_type: f.mime_type,
      modality: f.modality,
      artifact_type: f.artifact_type,
      role: "input_attachment",
      role_in_message: "input_attachment",
      size_bytes: f.size_bytes,
      source_model_id: f.source_model_id,
      summary: null,
    }));

    const userTurn: LocalTurn = {
      localId: `user-${Date.now()}`,
      role: "user",
      content: trimmed,
      createdAt: new Date().toISOString(),
      artifacts: userArtifacts,
      artifactIds,
    };

    const assistantTurnId = `assistant-${Date.now() + 1}`;
    const assistantPlaceholder: LocalTurn = {
      localId: assistantTurnId,
      role: "assistant",
      content: "",
      createdAt: new Date().toISOString(),
      isStreaming: true,
    };

    const historyMessages = useServerContext
      ? [{ role: "user" as const, content: trimmed }]
      : [
          ...turns
            .filter((t) => !t.errorText && t.content.trim())
            .map((t) => ({ role: t.role, content: t.content })),
          { role: "user" as const, content: trimmed },
        ];

    setTurns((prev) => [...prev, userTurn, assistantPlaceholder]);
    setPrompt("");
    setAttachedFiles([]);
    setStreaming(true);

    const controller = new AbortController();
    abortRef.current = controller;

    const targetModel = mode === "auto" ? "nira-auto" : selectedModelId;

    try {
      await streamChatCompletion(
        {
          model: targetModel,
          messages: historyMessages,
          stream: true,
          conversation_id: convId,
          artifact_ids: artifactIds.length > 0 ? artifactIds : undefined,
          use_server_context: useServerContext,
        },
        {
          onStart: (startMeta) => {
            if (startMeta.conversation_id && !convId) {
              convId = startMeta.conversation_id;
              setActiveConvId(startMeta.conversation_id);
            }
            setTurns((prev) =>
              prev.map((t) =>
                t.localId === assistantTurnId
                  ? {
                      ...t,
                      modelId: startMeta.model_id,
                      runtime: startMeta.runtime,
                      selectionMode: startMeta.selection_mode,
                      routing: startMeta.routing ?? null,
                      executionId: startMeta.execution_id ?? null,
                      requestId: startMeta.request_id ?? null,
                      artifactIds: startMeta.artifact_ids ?? [],
                    }
                  : t
              )
            );
          },
          onChunk: (chunk) => {
            const delta = chunk.choices?.[0]?.delta?.content ?? "";
            setTurns((prev) =>
              prev.map((t) => {
                if (t.localId !== assistantTurnId) return t;
                return {
                  ...t,
                  content: delta ? `${t.content}${delta}` : t.content,
                  metrics: chunk.nira?.metrics ?? t.metrics,
                  measurementQuality:
                    chunk.nira?.measurement_quality ??
                    chunk.nira?.metrics?.measurement_quality ??
                    t.measurementQuality,
                  executionId: chunk.nira?.execution_id ?? t.executionId,
                  requestId: chunk.nira?.request_id ?? t.requestId,
                  externalOperationId:
                    chunk.nira?.external_operation_id ?? t.externalOperationId,
                  contextMeta: chunk.nira?.context_meta ?? t.contextMeta,
                  artifactIds: chunk.nira?.artifact_ids ?? t.artifactIds,
                };
              })
            );
          },
          onError: (err) => {
            setTurns((prev) =>
              prev.map((t) =>
                t.localId === assistantTurnId
                  ? {
                      ...t,
                      isStreaming: false,
                      errorText: `${err.type}: ${err.message}${
                        err.request_id ? ` (req: ${err.request_id})` : ""
                      }`,
                    }
                  : t
              )
            );
          },
          onDone: () => {
            setTurns((prev) =>
              prev.map((t) =>
                t.localId === assistantTurnId ? { ...t, isStreaming: false } : t
              )
            );
          },
        },
        { signal: controller.signal }
      );
    } catch (err) {
      if ((err as Error)?.name === "AbortError") {
        setTurns((prev) =>
          prev.map((t) =>
            t.localId === assistantTurnId
              ? {
                  ...t,
                  isStreaming: false,
                  errorText: t.content
                    ? "Stream stopped by user."
                    : "Generation cancelled before output.",
                }
              : t
          )
        );
      } else {
        const msg =
          err instanceof ApiError ? err.detail : "Chat request failed";
        setTurns((prev) =>
          prev.map((t) =>
            t.localId === assistantTurnId
              ? { ...t, isStreaming: false, errorText: msg }
              : t
          )
        );
      }
    } finally {
      abortRef.current = null;
      setStreaming(false);
      if (convId && conversationsSupported) {
        try {
          const [detail, list] = await Promise.all([
            niraApi.getConversation(convId),
            niraApi.listConversations(),
          ]);
          setActiveConvDetail(detail);
          setConversations(list);
        } catch {
          // keep current turns if refresh fails
        }
      }
    }
  }

  function handleStopStream() {
    abortRef.current?.abort();
  }

  return (
    <div className="flex flex-1 min-h-0 overflow-hidden bg-zinc-950">
      {/* Left Conversation History Sidebar */}
      <section className="w-72 shrink-0 border-r border-zinc-800 bg-zinc-950/80 flex flex-col">
        <div className="p-4 border-b border-zinc-800 flex items-center justify-between gap-2">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
            Conversations
          </h2>
          <button
            type="button"
            onClick={() => void handleNewChat()}
            className="rounded-lg bg-cyan-500 px-2.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-cyan-400"
          >
            + New Chat
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-2 space-y-1">
          {!conversationsSupported && (
            <div className="rounded-lg border border-amber-800/50 bg-amber-950/20 p-3 text-[11px] text-amber-200">
              Server conversation history endpoint not mounted — running in active turn mode.
            </div>
          )}

          {loadingInit && (
            <p className="p-3 text-xs text-zinc-500">Loading workspace...</p>
          )}

          {conversations.map((conv) => {
            const isActive = conv.id === activeConvId;
            const isRenaming = renamingConvId === conv.id;
            return (
              <div
                key={conv.id}
                className={`group rounded-lg border px-3 py-2 transition-colors ${
                  isActive
                    ? "border-cyan-800/60 bg-cyan-950/30"
                    : "border-transparent hover:bg-zinc-900/70"
                }`}
              >
                {isRenaming ? (
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      void handleRenameSubmit(conv.id);
                    }}
                    className="flex items-center gap-1"
                  >
                    <input
                      type="text"
                      autoFocus
                      value={renameDraft}
                      onChange={(e) => setRenameDraft(e.target.value)}
                      onBlur={() => void handleRenameSubmit(conv.id)}
                      className="w-full rounded border border-cyan-600 bg-zinc-950 px-2 py-1 text-xs text-zinc-100 focus:outline-none"
                    />
                  </form>
                ) : (
                  <div className="flex items-start justify-between gap-2">
                    <button
                      type="button"
                      onClick={() => void loadConversation(conv.id)}
                      className="flex-1 text-left min-w-0"
                    >
                      <p className="truncate text-xs font-medium text-zinc-100">
                        {conv.title || "Untitled conversation"}
                      </p>
                      <p className="mt-0.5 font-mono text-[10px] text-zinc-500">
                        {conv.default_mode}
                        {conv.default_model_id ? ` · ${conv.default_model_id}` : ""}
                      </p>
                    </button>
                    <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity">
                      <button
                        type="button"
                        title="Rename"
                        onClick={() => {
                          setRenamingConvId(conv.id);
                          setRenameDraft(conv.title ?? "");
                        }}
                        className="rounded px-1 py-0.5 text-[10px] text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100"
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        title="Delete"
                        onClick={() => void handleDeleteConversation(conv.id)}
                        className="rounded px-1 py-0.5 text-[10px] text-rose-400 hover:bg-rose-950/60"
                      >
                        Del
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </section>

      {/* Main Chat Panel */}
      <section className="flex-1 min-w-0 flex flex-col">
        {/* Top Controls Bar */}
        <header className="border-b border-zinc-800 bg-zinc-950/90 px-6 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <div className="inline-flex rounded-lg border border-zinc-800 bg-zinc-900 p-0.5">
              <button
                type="button"
                onClick={() => setMode("auto")}
                className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                  mode === "auto"
                    ? "bg-cyan-500 text-zinc-950"
                    : "text-zinc-400 hover:text-zinc-200"
                }`}
              >
                Auto (nira-auto)
              </button>
              <button
                type="button"
                onClick={() => setMode("manual")}
                className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                  mode === "manual"
                    ? "bg-cyan-500 text-zinc-950"
                    : "text-zinc-400 hover:text-zinc-200"
                }`}
              >
                Manual
              </button>
            </div>

            {mode === "manual" ? (
              manualSelectableModels.length > 0 ? (
                <select
                  aria-label="Manual Model Selector"
                  value={selectedModelId}
                  onChange={(e) => setSelectedModelId(e.target.value)}
                  className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-100 focus:border-cyan-500 focus:outline-none"
                >
                  {manualSelectableModels.map((m) => (
                    <option key={m.model_id} value={m.model_id}>
                      {m.name} ({m.runtime})
                    </option>
                  ))}
                </select>
              ) : (
                <span className="rounded-lg border border-amber-800/60 bg-amber-950/30 px-3 py-1.5 text-xs text-amber-200">
                  No routable manual models available
                </span>
              )
            ) : (
              <span className="text-xs text-zinc-400">
                Intelligent routing via Laya + capability verification
              </span>
            )}
          </div>

          <div className="flex items-center gap-3">
            <label className="flex items-center gap-1.5 text-xs text-zinc-300 cursor-pointer">
              <input
                type="checkbox"
                checked={useServerContext}
                onChange={(e) => setUseServerContext(e.target.checked)}
                className="rounded border-zinc-700 bg-zinc-950 text-cyan-500"
              />
              Server Context
            </label>

            {activeConvDetail &&
              (Boolean(activeConvDetail.summary_text) ||
                Object.keys(activeConvDetail.structured_memory ?? {}).length >
                  0) && (
                <button
                  type="button"
                  onClick={() => setShowMemoryDrawer((v) => !v)}
                  className="rounded-lg border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-xs text-zinc-200 hover:bg-zinc-800"
                >
                  {showMemoryDrawer ? "Hide Memory" : "Server Memory"}
                </button>
              )}
          </div>
        </header>

        {/* Server Summary & Structured Memory Drawer */}
        {showMemoryDrawer && activeConvDetail && (
          <div className="border-b border-zinc-800 bg-zinc-900/50 px-6 py-3 space-y-2 text-xs">
            {activeConvDetail.summary_text && (
              <div>
                <p className="font-semibold uppercase text-[10px] text-zinc-400">
                  Conversation Summary
                </p>
                <p className="mt-1 text-zinc-200">{activeConvDetail.summary_text}</p>
              </div>
            )}
            {Object.keys(activeConvDetail.structured_memory ?? {}).length > 0 && (
              <div>
                <p className="font-semibold uppercase text-[10px] text-zinc-400">
                  Structured Memory
                </p>
                <pre className="mt-1 max-h-32 overflow-auto rounded bg-zinc-950 p-2 font-mono text-[11px] text-cyan-200">
                  {JSON.stringify(activeConvDetail.structured_memory, null, 2)}
                </pre>
              </div>
            )}
          </div>
        )}

        {bannerError && (
          <div className="mx-6 mt-3 rounded-xl border border-rose-800/70 bg-rose-950/40 px-4 py-2.5 text-xs text-rose-200">
            {bannerError}
          </div>
        )}

        {/* Message Timeline */}
        <div className="flex-1 overflow-y-auto px-6 py-6 space-y-5">
          {loadingMessages && (
            <div className="text-xs text-zinc-500">Loading messages...</div>
          )}

          {!loadingMessages && turns.length === 0 && (
            <div className="mx-auto max-w-xl rounded-2xl border border-zinc-800 bg-zinc-900/40 p-8 text-center space-y-2 mt-8">
              <h2 className="text-lg font-semibold text-zinc-100">
                NIRA SPACE Workspace
              </h2>
              <p className="text-sm text-zinc-400">
                Start a conversation using{" "}
                <span className="font-mono text-cyan-300">
                  {mode === "auto"
                    ? "nira-auto"
                    : selectedModelId || "manual model"}
                </span>
                . Attach files or vault artifacts for multimodal and document workflows.
              </p>
            </div>
          )}

          {turns.map((turn) => {
            const resolvedBadges: MessageArtifactBadge[] =
              turn.artifacts && turn.artifacts.length > 0
                ? turn.artifacts
                : (turn.artifactIds ?? []).map((aid) => {
                    const f = vaultFileMap.get(aid);
                    return {
                      id: aid,
                      file_id: aid,
                      original_filename: f?.original_filename ?? aid.slice(0, 8),
                      filename: f?.original_filename ?? aid.slice(0, 8),
                      mime_type: f?.mime_type ?? "application/octet-stream",
                      modality: f?.modality ?? "artifact",
                      artifact_type: f?.artifact_type ?? "upload",
                      role: "input_attachment",
                      role_in_message: "input_attachment",
                      size_bytes: f?.size_bytes ?? null,
                      source_model_id: f?.source_model_id ?? null,
                      summary: null,
                    };
                  });

            const usage = turn.metrics?.usage ?? turn.tokenUsage;
            const cachedTok =
              turn.metrics?.cached_tokens ?? usage?.cached_tokens ?? null;
            const reasoningTok =
              turn.metrics?.reasoning_tokens ?? usage?.reasoning_tokens ?? null;
            const quality =
              turn.measurementQuality ??
              turn.metrics?.measurement_quality ??
              usage?.source ??
              null;

            return (
              <div
                key={turn.localId}
                className={`flex flex-col ${
                  turn.role === "user" ? "items-end" : "items-start"
                }`}
              >
                <div
                  className={`max-w-3xl w-full rounded-2xl border px-4 py-3.5 space-y-3 ${
                    turn.role === "user"
                      ? "border-cyan-800/60 bg-cyan-950/30"
                      : "border-zinc-800 bg-zinc-900/60"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-400">
                    <span className="font-semibold uppercase tracking-wider text-zinc-300">
                      {turn.role}
                    </span>
                    <div className="flex flex-wrap items-center gap-1.5 font-mono">
                      {turn.selectionMode && (
                        <span className="rounded border border-zinc-700 bg-zinc-950 px-1.5 py-0.5 text-[10px] uppercase text-zinc-300">
                          {turn.selectionMode}
                        </span>
                      )}
                      {turn.modelId && (
                        <span className="rounded border border-cyan-800/60 bg-cyan-950/50 px-1.5 py-0.5 text-[10px] text-cyan-300">
                          {turn.modelId}
                        </span>
                      )}
                      {turn.runtime && (
                        <span className="rounded border border-zinc-700 bg-zinc-950 px-1.5 py-0.5 text-[10px] text-zinc-400">
                          {turn.runtime}
                        </span>
                      )}
                    </div>
                  </div>

                  {turn.routing && (
                    <RoutingDecisionPanel decision={turn.routing} />
                  )}

                  {resolvedBadges.length > 0 && (
                    <div className="flex flex-wrap gap-2">
                      {resolvedBadges.map((art, idx) => {
                        const fId = art.file_id || art.id;
                        const label =
                          art.original_filename ||
                          art.filename ||
                          `artifact-${idx + 1}`;
                        return (
                          <div
                            key={`${fId}-${idx}`}
                            className="inline-flex items-center gap-2 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1 text-[11px]"
                          >
                            <span className="rounded bg-zinc-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                              {art.modality || art.artifact_type}
                            </span>
                            <span className="text-zinc-200">{label}</span>
                            {fId && (
                              <button
                                type="button"
                                onClick={() =>
                                  void handleDownloadArtifact(fId, label)
                                }
                                className="text-cyan-300 hover:text-cyan-200 underline"
                              >
                                Download
                              </button>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}

                  <div className="whitespace-pre-wrap text-sm leading-relaxed text-zinc-100">
                    {turn.content ||
                      (turn.isStreaming ? (
                        <span className="text-zinc-500 animate-pulse">
                          Streaming response...
                        </span>
                      ) : null)}
                  </div>

                  {turn.errorText && (
                    <div className="rounded-lg border border-rose-800/60 bg-rose-950/40 px-3 py-2 text-xs text-rose-200">
                      {turn.errorText}
                    </div>
                  )}

                  {turn.role === "assistant" &&
                    (usage ||
                      turn.metrics ||
                      turn.latencyMs !== null ||
                      turn.executionId ||
                      turn.requestId ||
                      turn.externalOperationId) && (
                      <div className="border-t border-zinc-800/80 pt-2 flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-[10px] text-zinc-400">
                        {usage && (
                          <span>
                            tokens: P {usage.prompt_tokens ?? "—"} / C{" "}
                            {usage.completion_tokens ?? "—"} / T{" "}
                            {usage.total_tokens ?? "—"}
                            {cachedTok !== null && cachedTok !== undefined
                              ? ` / cached ${cachedTok}`
                              : ""}
                            {reasoningTok !== null && reasoningTok !== undefined
                              ? ` / rsn ${reasoningTok}`
                              : ""}
                            {quality ? ` (${quality})` : ""}
                          </span>
                        )}
                        {turn.metrics?.ttft_ms?.value !== null &&
                          turn.metrics?.ttft_ms?.value !== undefined && (
                            <span>
                              ttft: {turn.metrics.ttft_ms.value.toFixed(0)} ms
                            </span>
                          )}
                        {(turn.metrics?.total_latency_ms?.value ?? turn.latencyMs) !==
                          null &&
                          (turn.metrics?.total_latency_ms?.value ??
                            turn.latencyMs) !== undefined && (
                            <span>
                              latency:{" "}
                              {(
                                turn.metrics?.total_latency_ms?.value ??
                                turn.latencyMs ??
                                0
                              ).toFixed(0)}{" "}
                              ms
                            </span>
                          )}
                        {turn.contextMeta &&
                          typeof turn.contextMeta.history_messages_included ===
                            "number" && (
                            <span>
                              ctx: {turn.contextMeta.history_messages_included} msgs
                            </span>
                          )}
                        {turn.executionId && <span>exec: {turn.executionId}</span>}
                        {turn.requestId && <span>req: {turn.requestId}</span>}
                        {turn.externalOperationId && (
                          <span>ext_op: {turn.externalOperationId}</span>
                        )}
                      </div>
                    )}
                </div>
              </div>
            );
          })}
          <div ref={bottomRef} />
        </div>

        {/* Route Preview Box */}
        {previewDecision && (
          <div className="mx-6 mb-2">
            <RoutingDecisionPanel
              decision={previewDecision}
              defaultExpanded={true}
            />
          </div>
        )}

        {/* Composer */}
        <form
          onSubmit={(e) => void handleSend(e)}
          className="border-t border-zinc-800 bg-zinc-950 p-4 space-y-3"
        >
          {attachedFiles.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {attachedFiles.map((f) => (
                <span
                  key={f.id}
                  className="inline-flex items-center gap-2 rounded-lg border border-cyan-800/60 bg-cyan-950/30 px-2.5 py-1 text-xs text-cyan-200"
                >
                  <span className="truncate max-w-[200px]">
                    {f.original_filename}
                  </span>
                  <span className="font-mono text-[10px] text-cyan-400">
                    {formatBytes(f.size_bytes)}
                  </span>
                  <button
                    type="button"
                    onClick={() =>
                      setAttachedFiles((prev) =>
                        prev.filter((item) => item.id !== f.id)
                      )
                    }
                    className="text-zinc-400 hover:text-zinc-100"
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
          )}

          {showVaultPicker && (
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/90 p-3 space-y-2">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-zinc-300">
                  Attach from Files Vault
                </span>
                <button
                  type="button"
                  onClick={() => setShowVaultPicker(false)}
                  className="text-zinc-400 hover:text-zinc-200"
                >
                  Close
                </button>
              </div>
              <div className="max-h-36 overflow-y-auto space-y-1">
                {vaultFiles.map((vf) => {
                  const selected = attachedFiles.some((a) => a.id === vf.id);
                  return (
                    <button
                      key={vf.id}
                      type="button"
                      onClick={() => {
                        setAttachedFiles((prev) =>
                          selected
                            ? prev.filter((a) => a.id !== vf.id)
                            : [...prev, vf]
                        );
                      }}
                      className={`w-full flex items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-xs ${
                        selected
                          ? "bg-cyan-950/60 text-cyan-200 border border-cyan-800/60"
                          : "hover:bg-zinc-800 text-zinc-300"
                      }`}
                    >
                      <span className="truncate">{vf.original_filename}</span>
                      <span className="font-mono text-[10px] text-zinc-400">
                        {vf.artifact_type ?? vf.mime_type}
                      </span>
                    </button>
                  );
                })}
                {vaultFiles.length === 0 && (
                  <p className="text-xs text-zinc-500">
                    No files in vault yet.
                  </p>
                )}
              </div>
            </div>
          )}

          <div className="flex flex-col gap-2">
            <textarea
              rows={3}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void handleSend();
                }
              }}
              placeholder="Ask NIRA anything... (Enter to send, Shift+Enter for newline)"
              className="w-full resize-none rounded-xl border border-zinc-700 bg-zinc-900/70 px-4 py-3 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-cyan-500 focus:outline-none"
            />

            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <input
                  ref={fileInputRef}
                  type="file"
                  className="hidden"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file) {
                      void handleUploadAttachment(file);
                    }
                    e.target.value = "";
                  }}
                />
                <button
                  type="button"
                  disabled={uploadingFile}
                  onClick={() => fileInputRef.current?.click()}
                  className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
                >
                  {uploadingFile ? "Uploading..." : "Upload File"}
                </button>
                <button
                  type="button"
                  onClick={() => setShowVaultPicker((v) => !v)}
                  className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-200 hover:bg-zinc-800"
                >
                  Attach Vault File
                </button>
                {mode === "auto" && (
                  <button
                    type="button"
                    disabled={!prompt.trim() || previewingRoute}
                    onClick={() => void handlePreviewRoute()}
                    className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800 disabled:opacity-50"
                  >
                    {previewingRoute ? "Previewing..." : "Preview Route"}
                  </button>
                )}
              </div>

              <div className="flex items-center gap-2">
                {streaming ? (
                  <button
                    type="button"
                    onClick={handleStopStream}
                    className="rounded-lg border border-rose-700 bg-rose-950/60 px-4 py-2 text-xs font-semibold text-rose-200 hover:bg-rose-900/60"
                  >
                    Stop Stream
                  </button>
                ) : (
                  <button
                    type="submit"
                    disabled={
                      !prompt.trim() ||
                      (mode === "manual" && !selectedModelId)
                    }
                    className="rounded-lg bg-cyan-500 px-5 py-2 text-xs font-semibold text-zinc-950 hover:bg-cyan-400 disabled:opacity-50"
                  >
                    Send
                  </button>
                )}
              </div>
            </div>
          </div>
        </form>
      </section>
    </div>
  );
}
