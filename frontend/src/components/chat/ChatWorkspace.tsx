"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, niraApi, streamChatCompletion } from "@/lib/api";
import { filterManualSelectableModels } from "@/lib/model-utils";
import { ComposerModelSelector } from "@/components/chat/ComposerModelSelector";
import { RoutingDecisionPanel } from "@/components/chat/RoutingDecisionPanel";
import niraIsotipo from "@/assets/nira-isotipo.png";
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
  const [showHistoryDrawer, setShowHistoryDrawer] = useState(false);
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

  const selectedManualModel =
    manualSelectableModels.find((m) => m.model_id === selectedModelId) ?? null;

  const conversationSidebarContent = (
    <>
      <div className="p-4 border-b border-[#252832] flex items-center justify-between gap-2">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-[#A8ADB7]">
          Conversations
        </h2>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => {
              setShowHistoryDrawer(false);
              void handleNewChat();
            }}
            className="nira-gold-cta rounded-lg px-2.5 py-1.5 text-xs font-semibold"
          >
            + New Chat
          </button>
          {showHistoryDrawer && (
            <button
              type="button"
              onClick={() => setShowHistoryDrawer(false)}
              aria-label="Close conversation history"
              className="xl:hidden rounded-lg border border-[#252832] bg-[#17191F] px-2 py-1 text-xs text-[#A8ADB7] hover:text-[#F4F5F7]"
            >
              ×
            </button>
          )}
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-2 space-y-1">
        {!conversationsSupported && (
          <div className="rounded-lg border border-amber-800/50 bg-amber-950/20 p-3 text-[11px] text-amber-200">
            Server conversation history endpoint not mounted — running in active turn mode.
          </div>
        )}

        {loadingInit && (
          <p className="p-3 text-xs text-[#A8ADB7]">Loading workspace...</p>
        )}

        {conversations.map((conv) => {
          const isActive = conv.id === activeConvId;
          const isRenaming = renamingConvId === conv.id;
          return (
            <div
              key={conv.id}
              className={`group rounded-lg border px-3 py-2 transition-colors ${
                isActive
                  ? "border-[#EAB04D]/45 bg-[#17191F]"
                  : "border-transparent hover:bg-[#17191F]/70"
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
                    className="w-full rounded border border-[#EAB04D] bg-[#08090C] px-2 py-1 text-xs text-[#F4F5F7] focus:outline-none"
                  />
                </form>
              ) : (
                <div className="flex items-start justify-between gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      setShowHistoryDrawer(false);
                      void loadConversation(conv.id);
                    }}
                    className="flex-1 text-left min-w-0"
                  >
                    <p
                      className={`truncate text-xs font-medium ${
                        isActive ? "text-[#FFD27A]" : "text-[#F4F5F7]"
                      }`}
                    >
                      {conv.title || "Untitled conversation"}
                    </p>
                    <p className="mt-0.5 font-mono text-[10px] text-[#A8ADB7]/80">
                      {conv.default_mode}
                      {conv.default_model_id ? ` · ${conv.default_model_id}` : ""}
                    </p>
                  </button>
                  <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
                    <button
                      type="button"
                      title="Rename"
                      onClick={() => {
                        setRenamingConvId(conv.id);
                        setRenameDraft(conv.title ?? "");
                      }}
                      className="rounded px-1 py-0.5 text-[10px] text-[#A8ADB7] hover:bg-[#252832] hover:text-[#F4F5F7]"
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
    </>
  );

  return (
    <div className="flex flex-1 min-h-0 overflow-hidden bg-[#08090C] text-[#F4F5F7]">
      {/* Desktop Conversation History Sidebar */}
      <section className="hidden xl:flex w-72 shrink-0 border-r border-[#252832] bg-[#08090C] flex-col">
        {conversationSidebarContent}
      </section>

      {/* Tablet / Mobile Conversation History Drawer */}
      {showHistoryDrawer && (
        <div className="fixed inset-0 z-50 xl:hidden flex">
          <button
            type="button"
            aria-label="Close conversation drawer backdrop"
            onClick={() => setShowHistoryDrawer(false)}
            className="fixed inset-0 bg-black/70 backdrop-blur-xs"
          />
          <aside className="relative z-10 w-80 max-w-[85vw] h-full border-r border-[#252832] bg-[#08090C] flex flex-col shadow-2xl">
            {conversationSidebarContent}
          </aside>
        </div>
      )}

      {/* Main Chat Panel */}
      <section className="flex-1 min-w-0 flex flex-col nira-nocturnal-canvas">
        {/* Top Controls Bar (Mode + Routing Status + Context Controls; Model Selector relocated to bottom composer) */}
        <header className="border-b border-[#252832] bg-[#08090C]/90 px-4 sm:px-6 py-2.5 flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-2.5 min-w-0">
            <button
              type="button"
              onClick={() => setShowHistoryDrawer(true)}
              className="xl:hidden rounded-lg border border-[#252832] bg-[#17191F] px-2.5 py-1.5 text-xs font-medium text-[#F4F5F7] hover:border-[#EAB04D]/50 transition-colors"
            >
              History
            </button>

            <div className="inline-flex rounded-xl border border-[#252832] bg-[#17191F] p-0.5">
              <button
                type="button"
                onClick={() => setMode("auto")}
                className={`rounded-lg px-3 py-1 text-xs font-medium transition-colors ${
                  mode === "auto"
                    ? "bg-[#EAB04D] text-[#08090C] font-semibold"
                    : "text-[#A8ADB7] hover:text-[#F4F5F7]"
                }`}
              >
                Auto (nira-auto)
              </button>
              <button
                type="button"
                onClick={() => setMode("manual")}
                className={`rounded-lg px-3 py-1 text-xs font-medium transition-colors ${
                  mode === "manual"
                    ? "bg-[#EAB04D] text-[#08090C] font-semibold"
                    : "text-[#A8ADB7] hover:text-[#F4F5F7]"
                }`}
              >
                Manual
              </button>
            </div>

            {mode === "auto" ? (
              <span className="hidden md:inline-flex items-center gap-2 text-xs text-[#A8ADB7] truncate">
                <span className="h-1.5 w-1.5 rounded-full bg-[#EAB04D] shrink-0" />
                Intelligent routing via Laya + capability verification
              </span>
            ) : selectedManualModel ? (
              <span className="hidden sm:inline-flex items-center gap-1.5 text-xs text-[#A8ADB7] truncate">
                <span>Manual:</span>
                <span className="rounded border border-[#252832] bg-[#17191F] px-2 py-0.5 font-mono text-[11px] text-[#FFD27A] truncate max-w-[180px]">
                  {selectedManualModel.name}
                </span>
              </span>
            ) : (
              <span className="rounded-lg border border-amber-800/60 bg-amber-950/30 px-2.5 py-1 text-[11px] text-amber-200">
                No routable manual models available
              </span>
            )}
          </div>

          <div className="flex items-center gap-3">
            <label className="flex items-center gap-1.5 text-xs text-[#A8ADB7] hover:text-[#F4F5F7] cursor-pointer">
              <input
                type="checkbox"
                checked={useServerContext}
                onChange={(e) => setUseServerContext(e.target.checked)}
                className="rounded border-[#252832] bg-[#17191F] accent-[#EAB04D]"
              />
              <span>Server Context</span>
            </label>

            {activeConvDetail &&
              (Boolean(activeConvDetail.summary_text) ||
                Object.keys(activeConvDetail.structured_memory ?? {}).length >
                  0) && (
                <button
                  type="button"
                  onClick={() => setShowMemoryDrawer((v) => !v)}
                  className="rounded-lg border border-[#252832] bg-[#17191F] px-2.5 py-1 text-xs text-[#F4F5F7] hover:border-[#EAB04D]/50 transition-colors"
                >
                  {showMemoryDrawer ? "Hide Memory" : "Server Memory"}
                </button>
              )}
          </div>
        </header>

        {/* Server Summary & Structured Memory Drawer */}
        {showMemoryDrawer && activeConvDetail && (
          <div className="border-b border-[#252832] bg-[#17191F]/80 px-4 sm:px-6 py-3 space-y-2 text-xs">
            {activeConvDetail.summary_text && (
              <div>
                <p className="font-semibold uppercase text-[10px] text-[#A8ADB7]">
                  Conversation Summary
                </p>
                <p className="mt-1 text-[#F4F5F7]">
                  {activeConvDetail.summary_text}
                </p>
              </div>
            )}
            {Object.keys(activeConvDetail.structured_memory ?? {}).length > 0 && (
              <div>
                <p className="font-semibold uppercase text-[10px] text-[#A8ADB7]">
                  Structured Memory
                </p>
                <pre className="mt-1 max-h-32 overflow-auto rounded border border-[#252832] bg-[#08090C] p-2 font-mono text-[11px] text-[#FFD27A]">
                  {JSON.stringify(activeConvDetail.structured_memory, null, 2)}
                </pre>
              </div>
            )}
          </div>
        )}

        {bannerError && (
          <div className="mx-4 sm:mx-6 mt-3 rounded-xl border border-rose-800/70 bg-rose-950/40 px-4 py-2.5 text-xs text-rose-200">
            {bannerError}
          </div>
        )}

        {/* Message Timeline */}
        <div className="flex-1 overflow-y-auto px-4 sm:px-6 py-5 sm:py-6 space-y-5">
          {loadingMessages && (
            <div className="text-xs text-[#A8ADB7]">Loading messages...</div>
          )}

          {!loadingMessages && turns.length === 0 && (
            <div className="mx-auto max-w-xl rounded-2xl border border-[#252832] bg-[#17191F]/85 p-7 sm:p-8 text-center space-y-3 mt-4 sm:mt-10 shadow-[0_16px_48px_rgba(0,0,0,0.45)]">
              <div className="inline-flex items-center justify-center rounded-xl border border-[#252832] bg-[#08090C]/70 p-3">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={niraIsotipo.src}
                  width={niraIsotipo.width}
                  height={niraIsotipo.height}
                  alt="NIRA SPACE isotipo"
                  className="h-9 w-auto object-contain"
                />
              </div>
              <h2 className="text-lg font-semibold tracking-wide text-[#F4F5F7]">
                NIRA SPACE Workspace
              </h2>
              <p className="text-sm leading-5 text-[#A8ADB7]">
                Start a conversation using{" "}
                <span className="font-mono text-[#FFD27A]">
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
                      ? "border-[#EAB04D]/35 bg-[#17191F]"
                      : "border-[#252832] bg-[#17191F]/70"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#A8ADB7]">
                    <span className="font-semibold uppercase tracking-wider text-[#F4F5F7]">
                      {turn.role}
                    </span>
                    <div className="flex flex-wrap items-center gap-1.5 font-mono">
                      {turn.selectionMode && (
                        <span className="rounded border border-[#252832] bg-[#08090C]/70 px-1.5 py-0.5 text-[10px] uppercase text-[#F4F5F7]">
                          {turn.selectionMode}
                        </span>
                      )}
                      {turn.modelId && (
                        <span className="rounded border border-[#EAB04D]/40 bg-[#EAB04D]/12 px-1.5 py-0.5 text-[10px] text-[#FFD27A]">
                          {turn.modelId}
                        </span>
                      )}
                      {turn.runtime && (
                        <span className="rounded border border-[#252832] bg-[#08090C]/70 px-1.5 py-0.5 text-[10px] text-[#A8ADB7]">
                          {turn.runtime}
                        </span>
                      )}
                    </div>
                  </div>

                  {turn.routing && (
                    <RoutingDecisionPanel
                      decision={turn.routing}
                      conversationId={activeConvId}
                      messageId={turn.localId}
                      executionId={turn.executionId ?? null}
                      requestId={turn.requestId ?? null}
                    />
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
                            className="inline-flex items-center gap-2 rounded-lg border border-[#252832] bg-[#08090C]/80 px-2.5 py-1 text-[11px]"
                          >
                            <span className="rounded bg-[#252832] px-1.5 py-0.5 font-mono text-[10px] text-[#EAB04D]">
                              {art.modality || art.artifact_type}
                            </span>
                            <span className="text-[#F4F5F7]">{label}</span>
                            {fId && (
                              <button
                                type="button"
                                onClick={() =>
                                  void handleDownloadArtifact(fId, label)
                                }
                                className="text-[#FFD27A] hover:text-[#EAB04D] underline"
                              >
                                Download
                              </button>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}

                  <div className="whitespace-pre-wrap text-sm leading-relaxed text-[#F4F5F7]">
                    {turn.content ||
                      (turn.isStreaming ? (
                        <span className="text-[#A8ADB7] animate-pulse">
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
                      <div className="border-t border-[#252832] pt-2 flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-[10px] text-[#A8ADB7]">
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
          <div className="mx-auto w-full max-w-4xl px-4 sm:px-6 mb-2">
            <RoutingDecisionPanel
              decision={previewDecision}
              defaultExpanded={true}
              enableFeedback={false}
            />
          </div>
        )}

        {/* Unified Bottom Composer */}
        <form
          onSubmit={(e) => void handleSend(e)}
          className="border-t border-[#252832]/80 bg-[#08090C]/90 px-4 py-3 sm:px-6 sm:py-4"
        >
          <div className="mx-auto w-full max-w-4xl space-y-2.5">
            {showVaultPicker && (
              <div className="rounded-xl border border-[#252832] bg-[#17191F] p-3 space-y-2 shadow-xl">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-semibold text-[#F4F5F7]">
                    Attach from Files Vault
                  </span>
                  <button
                    type="button"
                    onClick={() => setShowVaultPicker(false)}
                    className="text-[#A8ADB7] hover:text-[#F4F5F7]"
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
                        className={`w-full flex items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors ${
                          selected
                            ? "bg-[#252832] text-[#FFD27A] border border-[#EAB04D]/45"
                            : "hover:bg-[#252832]/60 text-[#F4F5F7]"
                        }`}
                      >
                        <span className="truncate">{vf.original_filename}</span>
                        <span className="font-mono text-[10px] text-[#A8ADB7]">
                          {vf.artifact_type ?? vf.mime_type}
                        </span>
                      </button>
                    );
                  })}
                  {vaultFiles.length === 0 && (
                    <p className="text-xs text-[#A8ADB7]">
                      No files in vault yet.
                    </p>
                  )}
                </div>
              </div>
            )}

            <div className="nira-composer-shell relative rounded-2xl">
              {attachedFiles.length > 0 && (
                <div className="flex flex-wrap gap-2 px-3.5 pt-3">
                  {attachedFiles.map((f) => (
                    <span
                      key={f.id}
                      className="inline-flex items-center gap-2 rounded-lg border border-[#EAB04D]/35 bg-[#252832] px-2.5 py-1 text-xs text-[#F4F5F7]"
                    >
                      <span className="truncate max-w-[180px]">
                        {f.original_filename}
                      </span>
                      <span className="font-mono text-[10px] text-[#FFD27A]">
                        {formatBytes(f.size_bytes)}
                      </span>
                      <button
                        type="button"
                        aria-label={`Remove ${f.original_filename}`}
                        onClick={() =>
                          setAttachedFiles((prev) =>
                            prev.filter((item) => item.id !== f.id)
                          )
                        }
                        className="text-[#A8ADB7] hover:text-[#F4F5F7]"
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              )}

              <textarea
                rows={2}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    void handleSend();
                  }
                }}
                placeholder="Ask NIRA anything... (Enter to send, Shift+Enter for newline)"
                className="w-full min-h-[68px] resize-none bg-transparent px-4 pt-3.5 pb-2 text-sm leading-6 text-[#F4F5F7] placeholder:text-[#A8ADB7]/65 focus:outline-none"
              />

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[#252832]/80 px-3 py-2.5">
                <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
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
                    className="inline-flex items-center gap-1.5 rounded-xl border border-[#252832] bg-[#08090C]/70 px-2.5 py-1.5 text-xs text-[#F4F5F7] hover:border-[#EAB04D]/50 hover:bg-[#252832] disabled:opacity-50 transition-colors"
                  >
                    <span>{uploadingFile ? "Uploading..." : "+ File"}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setShowVaultPicker((v) => !v)}
                    className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 text-xs transition-colors ${
                      showVaultPicker
                        ? "border-[#EAB04D]/55 bg-[#252832] text-[#FFD27A]"
                        : "border-[#252832] bg-[#08090C]/70 text-[#F4F5F7] hover:border-[#EAB04D]/50 hover:bg-[#252832]"
                    }`}
                  >
                    <span>
                      Vault
                      {attachedFiles.length > 0
                        ? ` (${attachedFiles.length})`
                        : ""}
                    </span>
                  </button>
                  {mode === "auto" && (
                    <button
                      type="button"
                      disabled={!prompt.trim() || previewingRoute}
                      onClick={() => void handlePreviewRoute()}
                      className="rounded-xl border border-[#252832] bg-[#08090C]/70 px-2.5 py-1.5 text-xs text-[#A8ADB7] hover:border-[#EAB04D]/45 hover:text-[#F4F5F7] disabled:opacity-45 transition-colors"
                    >
                      {previewingRoute ? "Previewing..." : "Preview Route"}
                    </button>
                  )}
                </div>

                <div className="flex items-center gap-2 ml-auto">
                  {streaming && (
                    <span className="hidden sm:inline-flex items-center gap-1.5 text-[11px] text-[#FFD27A]">
                      <span className="h-1.5 w-1.5 rounded-full bg-[#EAB04D] animate-pulse" />
                      Streaming
                    </span>
                  )}

                  <ComposerModelSelector
                    mode={mode}
                    selectedModelId={selectedModelId}
                    models={manualSelectableModels}
                    disabled={streaming}
                    onSelectAuto={() => setMode("auto")}
                    onSelectModel={(modelId) => {
                      setMode("manual");
                      setSelectedModelId(modelId);
                    }}
                  />

                  {streaming ? (
                    <button
                      type="button"
                      onClick={handleStopStream}
                      className="rounded-xl border border-rose-700 bg-rose-950/60 px-3.5 py-1.5 text-xs font-semibold text-rose-200 hover:bg-rose-900/60 transition-colors"
                    >
                      Stop
                    </button>
                  ) : (
                    <button
                      type="submit"
                      disabled={
                        !prompt.trim() ||
                        (mode === "manual" && !selectedModelId)
                      }
                      className="nira-gold-cta rounded-xl px-4 py-1.5 text-xs font-semibold disabled:opacity-40 disabled:cursor-not-allowed"
                    >
                      Send
                    </button>
                  )}
                </div>
              </div>
            </div>
          </div>
        </form>
      </section>
    </div>
  );
}
