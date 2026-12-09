"use client";

import { useState } from "react";
import { ApiError, niraApi } from "@/lib/api";
import type { FeedbackCategory, RoutingDecision } from "@/types/api";

const FEEDBACK_CATEGORIES: { value: FeedbackCategory; label: string }[] = [
  { value: "incorrect_task_classification", label: "Incorrect task classification" },
  { value: "incorrect_capability_requirements", label: "Incorrect capability requirements" },
  { value: "wrong_engine", label: "Wrong engine" },
  { value: "wrong_model", label: "Wrong model" },
  { value: "missing_tool", label: "Missing tool" },
  { value: "other", label: "Other" },
];

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function RoutingDecisionPanel({
  decision,
  defaultExpanded = false,
  conversationId = null,
  messageId = null,
  executionId = null,
  requestId = null,
  enableFeedback = true,
}: {
  decision: RoutingDecision;
  defaultExpanded?: boolean;
  conversationId?: string | null;
  messageId?: string | null;
  executionId?: string | null;
  requestId?: string | null;
  enableFeedback?: boolean;
}) {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const [showFeedbackForm, setShowFeedbackForm] = useState(false);
  const [feedbackCategory, setFeedbackCategory] = useState<FeedbackCategory>(
    "incorrect_task_classification"
  );
  const [suggestedCategory, setSuggestedCategory] = useState("");
  const [suggestedEngine, setSuggestedEngine] = useState("");
  const [userComment, setUserComment] = useState("");
  const [submittingFeedback, setSubmittingFeedback] = useState(false);
  const [feedbackSubmittedId, setFeedbackSubmittedId] = useState<string | null>(null);
  const [feedbackError, setFeedbackError] = useState<string | null>(null);

  const reqAnalysis = decision.request_analysis;
  const rationale = decision.selection_rationale;
  const effectiveConvId = conversationId ?? decision.conversation_id ?? null;
  const effectiveReqId = requestId ?? decision.request_id ?? null;
  const effectiveMsgId = messageId && UUID_REGEX.test(messageId) ? messageId : null;
  const canReport =
    enableFeedback && Boolean(effectiveConvId || effectiveMsgId || effectiveReqId);

  async function handleSubmitFeedback(e: React.FormEvent) {
    e.preventDefault();
    if (!canReport || submittingFeedback) return;
    setSubmittingFeedback(true);
    setFeedbackError(null);
    try {
      const idemKey =
        `fb-${effectiveMsgId ?? effectiveReqId ?? effectiveConvId}-${feedbackCategory}-${decision.selected_model ?? "none"}`;
      const res = await niraApi.submitRoutingFeedback({
        conversation_id: effectiveConvId,
        message_id: effectiveMsgId,
        request_id: effectiveReqId,
        execution_id: executionId,
        idempotency_key: idemKey.slice(0, 128),
        model_id: decision.selected_model,
        engine_id: decision.runtime,
        decision_engine_version:
          reqAnalysis?.decision_engine_version ?? decision.decision_engine,
        original_request_analysis: {
          intent: decision.intent,
          task_type: decision.task_type,
          complexity: decision.complexity,
          required_capabilities: decision.required_capabilities,
          request_analysis: reqAnalysis ?? null,
        },
        feedback_category: feedbackCategory,
        suggested_correction: {
          suggested_category: suggestedCategory.trim() || null,
          suggested_engine: suggestedEngine.trim() || null,
        },
        user_comment: userComment.trim() || null,
      });
      setFeedbackSubmittedId(res.feedback_id);
      setShowFeedbackForm(false);
    } catch (err) {
      setFeedbackError(
        err instanceof ApiError ? err.detail : "Could not submit routing feedback"
      );
    } finally {
      setSubmittingFeedback(false);
    }
  }

  return (
    <div className="rounded-xl border border-[#EAB04D]/30 bg-[#17191F]/90 text-xs">
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        className="w-full flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-left hover:bg-[#252832]/50 transition-colors rounded-xl"
      >
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded border border-[#EAB04D]/45 bg-[#EAB04D]/12 px-1.5 py-0.5 font-mono text-[10px] uppercase text-[#FFD27A]">
            nira-auto
          </span>
          <span className="font-mono text-[#F4F5F7]">
            {decision.selected_model ?? "unresolved"}
          </span>
          {decision.runtime && (
            <span className="font-mono text-[11px] text-[#A8ADB7]">
              ({decision.runtime})
            </span>
          )}
          <span className="rounded border border-[#252832] bg-[#08090C]/70 px-1.5 py-0.5 font-mono text-[10px] text-[#F4F5F7]">
            {decision.intent}
          </span>
          <span className="rounded border border-[#252832] bg-[#08090C]/70 px-1.5 py-0.5 font-mono text-[10px] text-[#A8ADB7]">
            {decision.complexity}
          </span>
          {decision.fallback?.occurred && (
            <span className="rounded border border-amber-700/60 bg-amber-950/60 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
              fallback
            </span>
          )}
        </div>
        <span className="text-[11px] text-[#EAB04D]">
          {expanded ? "Hide reason" : "Why this model?"}
        </span>
      </button>

      {expanded && (
        <div className="border-t border-[#252832] px-3 py-3 space-y-3 text-[#A8ADB7]">
          {/* Section A1: Request Analysis (Estimated requirements from user prompt) */}
          <div className="rounded-lg border border-[#252832] bg-[#08090C]/75 p-2.5 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold uppercase tracking-wider text-[10px] text-[#FFD27A]">
                A1 · Request Analysis (Estimated Requirements)
              </span>
              <span className="font-mono text-[10px] text-[#A8ADB7]">
                {reqAnalysis?.decision_engine_version ?? decision.decision_engine} (
                {decision.classification_method})
              </span>
            </div>

            {reqAnalysis && Object.keys(reqAnalysis.capabilities).length > 0 && (
              <div className="space-y-1.5">
                {Object.entries(reqAnalysis.capabilities).map(([cap, score]) => {
                  const pct = Math.max(0, Math.min(100, Math.round(Number(score) * 100)));
                  return (
                    <div key={cap} className="space-y-0.5">
                      <div className="flex items-center justify-between font-mono text-[10px]">
                        <span className="text-[#F4F5F7]">{cap}</span>
                        <span className="text-[#EAB04D]">{Number(score).toFixed(2)}</span>
                      </div>
                      <div className="h-1.5 w-full rounded-full bg-[#252832] overflow-hidden">
                        <div
                          className="h-full rounded-full bg-[#EAB04D]"
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2 text-[11px]">
              <div>
                <span className="text-[#A8ADB7]/75">Modalities (In → Out):</span>{" "}
                <span className="font-mono text-[#F4F5F7]">
                  {(reqAnalysis?.input_modalities ?? decision.modality).join(", ")} →{" "}
                  {(reqAnalysis?.output_modalities ?? ["text"]).join(", ")}
                </span>
              </div>
              <div>
                <span className="text-[#A8ADB7]/75">Required Engines:</span>{" "}
                <span className="font-mono text-[#F4F5F7]">
                  {(reqAnalysis?.required_engines ?? ["language"]).join(", ")}
                </span>
              </div>
              <div>
                <span className="text-[#A8ADB7]/75">Tools Needed:</span>{" "}
                <span className="font-mono text-[#F4F5F7]">
                  {reqAnalysis?.required_tools?.length
                    ? reqAnalysis.required_tools.join(", ")
                    : "none"}
                </span>
              </div>
              <div>
                <span className="text-[#A8ADB7]/75">Decision Latency:</span>{" "}
                <span className="font-mono text-[#F4F5F7]">
                  {decision.decision_latency_ms !== null
                    ? `${decision.decision_latency_ms.toFixed(1)} ms`
                    : "—"}
                </span>{" "}
                <span className="text-[#A8ADB7]/75">
                  ({decision.decision_latency_source})
                </span>
              </div>
            </div>
          </div>

          {/* Section A2: Selection Rationale (Verified match + concrete rejection evidence) */}
          <div className="rounded-lg border border-[#252832] bg-[#08090C]/75 p-2.5 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold uppercase tracking-wider text-[10px] text-[#FFD27A]">
                A2 · Selection Rationale (Verified Model Evidence)
              </span>
              {rationale?.runtime_status && (
                <span className="font-mono text-[10px] text-[#A8ADB7]">
                  {rationale.runtime_status}
                </span>
              )}
            </div>

            <p className="text-xs text-[#F4F5F7]">
              {rationale?.summary ?? decision.selection_reason}
            </p>

            {!decision.execution_supported && decision.unsupported_reason && (
              <div className="rounded border border-rose-800/60 bg-rose-950/40 px-2.5 py-1.5 text-rose-200">
                Unsupported: {decision.unsupported_reason}
              </div>
            )}

            {decision.fallback?.occurred && (
              <div className="rounded border border-amber-800/60 bg-amber-950/30 px-2.5 py-1.5 text-amber-200">
                Fallback:{" "}
                <code className="font-mono">
                  {decision.fallback.original_model_id ?? "—"}
                </code>{" "}
                →{" "}
                <code className="font-mono">
                  {decision.fallback.fallback_model_id ?? "—"}
                </code>
                {decision.fallback.reason ? ` (${decision.fallback.reason})` : ""}
              </div>
            )}

            {(rationale?.matched_verified_capabilities?.length ??
              decision.required_capabilities.length) > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] text-[#A8ADB7]/75">
                  Matched Verified Capabilities:
                </span>
                {(
                  rationale?.matched_verified_capabilities ??
                  decision.required_capabilities
                ).map((cap) => (
                  <span
                    key={cap}
                    className="rounded border border-[#EAB04D]/35 bg-[#EAB04D]/10 px-1.5 py-0.5 font-mono text-[10px] text-[#FFD27A]"
                  >
                    {cap}
                  </span>
                ))}
              </div>
            )}

            {rationale?.hardware_constraints_applied && (
              <div className="text-[11px]">
                <span className="text-[#A8ADB7]/75">Constraints Applied:</span>{" "}
                <span className="font-mono text-[#F4F5F7]">
                  {rationale.hardware_constraints_applied}
                </span>
              </div>
            )}

            {rationale && rationale.rejected_candidates.length > 0 && (
              <div className="space-y-1 pt-1">
                <div className="text-[10px] uppercase tracking-wider text-[#A8ADB7]/80">
                  Rejected Candidates
                </div>
                <ul className="space-y-1">
                  {rationale.rejected_candidates.slice(0, 5).map((rej) => (
                    <li
                      key={rej.model_id}
                      className="rounded border border-[#252832] bg-[#17191F]/80 px-2 py-1 text-[10px]"
                    >
                      <span className="font-mono text-[#F4F5F7]">{rej.model_id}</span>:{" "}
                      <span className="text-[#A8ADB7]">{rej.reason}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>

          {/* Section B: User Routing Feedback ("¿Cometimos un error?") */}
          {canReport && (
            <div className="pt-1 border-t border-[#252832]">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[11px] text-[#A8ADB7]">
                  {feedbackSubmittedId
                    ? `Reporte guardado en revisión pendiente (${feedbackSubmittedId.slice(0, 8)}…)`
                    : "¿Cometimos un error?"}
                </span>
                {!feedbackSubmittedId && (
                  <button
                    type="button"
                    onClick={() => setShowFeedbackForm((prev) => !prev)}
                    className="rounded-lg border border-[#EAB04D]/40 px-2.5 py-1 text-[11px] font-medium text-[#FFD27A] hover:bg-[#EAB04D]/15 transition-colors"
                  >
                    {showFeedbackForm ? "Cerrar reporte" : "Reportar selección"}
                  </button>
                )}
              </div>

              {feedbackError && (
                <p className="mt-1.5 text-[11px] text-rose-300">{feedbackError}</p>
              )}

              {showFeedbackForm && (
                <form
                  onSubmit={(e) => void handleSubmitFeedback(e)}
                  className="mt-2.5 rounded-lg border border-[#252832] bg-[#08090C]/85 p-3 space-y-2.5"
                >
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                    <div>
                      <label className="block text-[10px] uppercase text-[#A8ADB7]">
                        Categoría del error
                      </label>
                      <select
                        value={feedbackCategory}
                        onChange={(e) =>
                          setFeedbackCategory(e.target.value as FeedbackCategory)
                        }
                        className="mt-1 w-full rounded border border-[#252832] bg-[#17191F] px-2 py-1.5 text-[11px] text-[#F4F5F7]"
                      >
                        {FEEDBACK_CATEGORIES.map((c) => (
                          <option key={c.value} value={c.value}>
                            {c.label}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="block text-[10px] uppercase text-[#A8ADB7]">
                        Categoría sugerida (opc.)
                      </label>
                      <input
                        type="text"
                        value={suggestedCategory}
                        onChange={(e) => setSuggestedCategory(e.target.value)}
                        placeholder="ej. code_debugging"
                        className="mt-1 w-full rounded border border-[#252832] bg-[#17191F] px-2 py-1.5 text-[11px] text-[#F4F5F7]"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] uppercase text-[#A8ADB7]">
                        Engine sugerido (opc.)
                      </label>
                      <input
                        type="text"
                        value={suggestedEngine}
                        onChange={(e) => setSuggestedEngine(e.target.value)}
                        placeholder="ej. vision / vllm"
                        className="mt-1 w-full rounded border border-[#252832] bg-[#17191F] px-2 py-1.5 text-[11px] text-[#F4F5F7]"
                      />
                    </div>
                  </div>
                  <div>
                    <label className="block text-[10px] uppercase text-[#A8ADB7]">
                      Explicación (opcional)
                    </label>
                    <textarea
                      rows={2}
                      value={userComment}
                      onChange={(e) => setUserComment(e.target.value)}
                      placeholder="Describe brevemente qué esperabas que detectara o seleccionara el router..."
                      className="mt-1 w-full rounded border border-[#252832] bg-[#17191F] px-2 py-1.5 text-[11px] text-[#F4F5F7]"
                    />
                  </div>
                  <div className="flex justify-end">
                    <button
                      type="submit"
                      disabled={submittingFeedback}
                      className="rounded-lg bg-[#EAB04D] px-3 py-1.5 text-[11px] font-semibold text-[#08090C] hover:bg-[#FFD27A] disabled:opacity-50"
                    >
                      {submittingFeedback ? "Enviando…" : "Enviar reporte (pending)"}
                    </button>
                  </div>
                </form>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
