"""Mandatory Phase 3 Spanish Router Benchmark comparing A, B, C, and D systems."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import psutil

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.config.model_profiles import load_model_profiles  # noqa: E402
from app.config.settings import Settings  # noqa: E402
from app.core.decision.benchmark import (  # noqa: E402
    compute_accuracy,
    compute_confusion_matrix,
    compute_ece,
    compute_macro_f1_precision_recall,
    compute_percentiles,
)
from app.core.decision.laya_adapter import LayaDecisionAdapter  # noqa: E402
from app.core.decision.policy_engine import (  # noqa: E402
    DecisionPolicyEngine,
    map_intent_to_route,
)
from app.core.decision.schemas import DecisionState  # noqa: E402
from app.core.decision.taxonomy import (  # noqa: E402
    build_stage1_questions,
    build_stage2_questions,
    detect_input_language,
    sanitize_decision_text,
)
from app.core.router.classifier import DeterministicClassifier  # noqa: E402
from app.core.router.context import ConversationContextAnalyzer  # noqa: E402
from app.core.router.schemas import IntentCategory  # noqa: E402
from app.inference.schemas import ChatMessage  # noqa: E402

BENCH_DIR = Path(__file__).resolve().parent


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _check_nvidia_vram_used_mib() -> list[dict[str, Any]]:
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5,
        )
        gpus = []
        for line in out.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) == 4:
                gpus.append(
                    {
                        "index": int(parts[0]),
                        "name": parts[1],
                        "vram_used_mib": int(parts[2]),
                        "vram_total_mib": int(parts[3]),
                    }
                )
        return gpus
    except Exception:
        return []


def _simulate_registry_compatibility(
    req_caps: list[str], req_mods: list[str], dev_models: list[dict[str, Any]]
) -> tuple[bool, str | None]:
    # Mirror ModelRegistryService capability aliasing: "chat" is satisfied by "text"
    for m in dev_models:
        caps = set(m["capabilities"])
        if "text" in caps:
            caps.add("chat")
        mods = set(m["modalities"]["input"])
        if all(c in caps for c in req_caps) and all(md in mods for md in req_mods):
            return True, m["id"]
    return False, None


async def eval_system_a_deterministic(
    rows: list[dict[str, Any]], dev_models: list[dict[str, Any]]
) -> dict[str, Any]:
    clf = DeterministicClassifier()
    ctx_analyzer = ConversationContextAnalyzer()
    y_true_route, y_pred_route = [], []
    y_true_intent, y_pred_intent = [], []
    latencies: list[float] = []
    abstain_count = 0
    compat_ok = 0
    reg_breakdown = {"conversational": [0, 0], "technical": [0, 0]}

    for r in rows:
        t0 = time.perf_counter()
        prior = [(t[0], t[1]) for t in r.get("prior_turns", [])]
        ctx = ctx_analyzer.analyze(
            current_message=r["user_message"],
            prior_turns=prior,
            prior_intent_infer_fn=clf.infer_basic_intent,
        )
        ans = clf.classify(
            message=r["user_message"],
            messages=[ChatMessage(role="user", content=r["user_message"])],
            attachments=r.get("attachments", []),
            stream=False,
            tools=None,
            response_format=None,
            context_summary=ctx,
        )
        lat_ms = (time.perf_counter() - t0) * 1000
        latencies.append(lat_ms)
        if ans.ambiguous:
            abstain_count += 1
        pred_route = map_intent_to_route(ans.intent)
        y_true_route.append(r["expected_route"])
        y_pred_route.append(pred_route)
        y_true_intent.append(r["expected_intent"])
        y_pred_intent.append(ans.intent.value)
        reg = r["register"]
        reg_breakdown[reg][1] += 1
        if pred_route == r["expected_route"]:
            reg_breakdown[reg][0] += 1
        ok, _ = _simulate_registry_compatibility(
            ans.required_capabilities, ans.modality, dev_models
        )
        if (
            ok
            or not _simulate_registry_compatibility(
                r["expected_capabilities"], r["expected_modality"], dev_models
            )[0]
        ):
            compat_ok += 1

    f1_route = compute_macro_f1_precision_recall(y_true_route, y_pred_route)
    return {
        "system": "A_deterministic",
        "count": len(rows),
        "route_accuracy": compute_accuracy(y_true_route, y_pred_route),
        "intent_accuracy": compute_accuracy(y_true_intent, y_pred_intent),
        **f1_route,
        "ece": None,
        "abstention_rate": round(abstain_count / len(rows), 4),
        "fallback_rate": 0.0,
        "compatible_selection_pct": round(100.0 * compat_ok / len(rows), 2),
        "latency": compute_percentiles(latencies),
        "register_route_accuracy": {
            k: round(v[0] / v[1], 4) if v[1] else 0.0 for k, v in reg_breakdown.items()
        },
        "route_confusion_matrix": compute_confusion_matrix(y_true_route, y_pred_route),
    }


async def eval_system_b_laya(
    rows: list[dict[str, Any]],
    adapter: LayaDecisionAdapter,
    *,
    criteria_lang: str,
    dev_models: list[dict[str, Any]],
    policy: DecisionPolicyEngine,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    s1_q = build_stage1_questions(criteria_lang=criteria_lang)
    y_true_route, y_pred_route = [], []
    y_true_intent, y_pred_intent = [], []
    confs, corrects = [], []
    latencies: list[float] = []
    abstain_count = 0
    compat_ok = 0
    errors: list[dict[str, Any]] = []
    reg_breakdown = {"conversational": [0, 0], "technical": [0, 0]}

    for r in rows:
        msg = sanitize_decision_text(r["user_message"])
        lang = detect_input_language(msg)
        state = DecisionState(
            message=msg,
            language=lang,
            available_capabilities=["chat", "web_research", "vision", "document_generation"],
        )
        t0 = time.perf_counter()
        s1 = await adapter.evaluate(state, s1_q, lang=lang)
        dom = s1.choices["domain"].choice
        s2_q = build_stage2_questions(domain=dom)
        s2 = await adapter.evaluate(state, s2_q, lang=lang) if s2_q else None
        lat_ms = (time.perf_counter() - t0) * 1000
        latencies.append(lat_ms)

        intent, pol = policy.evaluate_policy(state=state, stage1=s1, stage2=s2, candidates=[])
        pred_intent = intent or IntentCategory.GENERAL_CHAT
        pred_route = map_intent_to_route(pred_intent)
        if not pol.confidence_passed or not pol.margin_passed or pol.needs_clarification:
            abstain_count += 1

        conf = (
            s2.choices["intent"].top1_prob
            if s2 and "intent" in s2.choices
            else s1.choices["domain"].top1_prob
        )
        confs.append(conf)
        corrects.append(pred_route == r["expected_route"])

        y_true_route.append(r["expected_route"])
        y_pred_route.append(pred_route)
        y_true_intent.append(r["expected_intent"])
        y_pred_intent.append(pred_intent.value)
        reg = r["register"]
        reg_breakdown[reg][1] += 1
        if pred_route == r["expected_route"]:
            reg_breakdown[reg][0] += 1
        else:
            if len(errors) < 25:
                errors.append(
                    {
                        "id": r["id"],
                        "message": r["user_message"][:90],
                        "expected_route": r["expected_route"],
                        "pred_route": pred_route,
                        "expected_intent": r["expected_intent"],
                        "pred_intent": pred_intent.value,
                        "conf": conf,
                    }
                )
        # Compatible check (all text outputs compatible on local chat models)
        ok, _ = _simulate_registry_compatibility(["chat"], ["text"], dev_models)
        if ok:
            compat_ok += 1

    f1_route = compute_macro_f1_precision_recall(y_true_route, y_pred_route)
    metrics = {
        "system": f"B_laya_{criteria_lang}",
        "count": len(rows),
        "route_accuracy": compute_accuracy(y_true_route, y_pred_route),
        "intent_accuracy": compute_accuracy(y_true_intent, y_pred_intent),
        **f1_route,
        "ece": compute_ece(confs, corrects),
        "abstention_rate": round(abstain_count / len(rows), 4),
        "fallback_rate": 0.0,
        "compatible_selection_pct": round(100.0 * compat_ok / len(rows), 2),
        "latency": compute_percentiles(latencies),
        "register_route_accuracy": {
            k: round(v[0] / v[1], 4) if v[1] else 0.0 for k, v in reg_breakdown.items()
        },
        "route_confusion_matrix": compute_confusion_matrix(y_true_route, y_pred_route),
    }
    return metrics, errors


async def eval_system_c_qwen_ollama(
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate qwen2.5:0.5b via Ollama if local Ollama is reachable."""
    try:
        async with httpx.AsyncClient(base_url="http://127.0.0.1:11434", timeout=15.0) as client:
            tags_r = await client.get("/api/tags")
            names = [m["name"] for m in tags_r.json().get("models", [])]
            if "qwen2.5:0.5b" not in names:
                return {
                    "system": "C_qwen2.5_0.5b",
                    "status": "unavailable",
                    "reason": "qwen2.5:0.5b not found",
                }

            y_true_route, y_pred_route = [], []
            y_true_intent, y_pred_intent = [], []
            latencies: list[float] = []
            errors = 0
            sys_prompt = (
                'Return ONLY JSON with keys {"intent", "route"}. '
                "route must be one of: general_chat, reasoning, coding, web_research, "
                "multimodal, nira_prime. intent must be a valid NIRA intent slug like "
                "general_chat, factual_question, explanation, math_reasoning, "
                "logical_reasoning, code_generation, code_debugging, web_research, "
                "vision_analysis, audio_transcription, video_analysis, "
                "document_analysis, document_generation, multi_step_agent, planning."
            )
            for r in rows:
                t0 = time.perf_counter()
                try:
                    resp = await client.post(
                        "/api/chat",
                        json={
                            "model": "qwen2.5:0.5b",
                            "format": "json",
                            "stream": False,
                            "options": {"temperature": 0.0, "num_predict": 48},
                            "messages": [
                                {"role": "system", "content": sys_prompt},
                                {"role": "user", "content": r["user_message"][:400]},
                            ],
                        },
                    )
                    parsed = json.loads(resp.json()["message"]["content"])
                    pred_route = str(parsed.get("route", "general_chat")).strip()
                    pred_intent = str(parsed.get("intent", "general_chat")).strip()
                except Exception:
                    errors += 1
                    pred_route = "general_chat"
                    pred_intent = "general_chat"
                latencies.append((time.perf_counter() - t0) * 1000)
                y_true_route.append(r["expected_route"])
                y_pred_route.append(pred_route)
                y_true_intent.append(r["expected_intent"])
                y_pred_intent.append(pred_intent)

            f1_route = compute_macro_f1_precision_recall(y_true_route, y_pred_route)
            return {
                "system": "C_qwen2.5_0.5b",
                "status": "measured",
                "count": len(rows),
                "parse_errors": errors,
                "route_accuracy": compute_accuracy(y_true_route, y_pred_route),
                "intent_accuracy": compute_accuracy(y_true_intent, y_pred_intent),
                **f1_route,
                "ece": None,
                "latency": compute_percentiles(latencies),
            }
    except Exception as exc:
        return {"system": "C_qwen2.5_0.5b", "status": "unavailable", "reason": str(exc)}


async def eval_system_d_hybrid(
    rows: list[dict[str, Any]],
    adapter: LayaDecisionAdapter,
    *,
    criteria_lang: str,
    dev_models: list[dict[str, Any]],
    policy: DecisionPolicyEngine,
) -> dict[str, Any]:
    clf = DeterministicClassifier()
    ctx_analyzer = ConversationContextAnalyzer()
    s1_q = build_stage1_questions(criteria_lang=criteria_lang)

    y_true_route, y_pred_route = [], []
    y_true_intent, y_pred_intent = [], []
    confs, corrects = [], []
    latencies: list[float] = []
    abstain_count = 0
    fallback_count = 0
    compat_ok = 0
    reg_breakdown = {"conversational": [0, 0], "technical": [0, 0]}

    for r in rows:
        t0 = time.perf_counter()
        msg = sanitize_decision_text(r["user_message"])
        lang = detect_input_language(msg)
        prior = [(t[0], t[1]) for t in r.get("prior_turns", [])]
        ctx = ctx_analyzer.analyze(
            current_message=msg,
            prior_turns=prior,
            prior_intent_infer_fn=clf.infer_basic_intent,
        )
        det = clf.classify(
            message=msg,
            messages=[ChatMessage(role="user", content=msg)],
            attachments=r.get("attachments", []),
            stream=False,
            tools=None,
            response_format=None,
            context_summary=ctx,
        )

        # Follow-ups and strong deterministic cues (multimodal, topic-shift, explicit rules)
        # protect route quality while Laya remains experimental on open/ambiguous turns.
        if ctx.is_follow_up and ctx.inherited_intent is not None:
            pred_intent = ctx.inherited_intent
            pred_route = map_intent_to_route(pred_intent)
            req_caps = det.required_capabilities
            req_mods = det.modality
            conf = 1.0
        elif r.get("attachments") or (
            det.classification_method == "deterministic"
            and not det.ambiguous
            and det.intent != IntentCategory.GENERAL_CHAT
        ):
            pred_intent = det.intent
            pred_route = map_intent_to_route(pred_intent)
            req_caps = det.required_capabilities
            req_mods = det.modality
            conf = 1.0
        else:
            state = DecisionState(message=msg, language=lang, available_capabilities=["chat"])
            s1 = await adapter.evaluate(state, s1_q, lang=lang)
            dom = s1.choices["domain"].choice
            s2_q = build_stage2_questions(domain=dom)
            s2 = await adapter.evaluate(state, s2_q, lang=lang) if s2_q else None
            laya_intent, pol = policy.evaluate_policy(
                state=state, stage1=s1, stage2=s2, candidates=[]
            )
            laya_route = map_intent_to_route(laya_intent) if laya_intent else "general_chat"
            if (
                pol.outcome == "accepted"
                and laya_intent is not None
                and laya_route != "unsupported"
            ):
                pred_intent = laya_intent
                conf = (
                    s2.choices["intent"].top1_prob
                    if s2 and "intent" in s2.choices
                    else s1.choices["domain"].top1_prob
                )
            else:
                fallback_count += 1
                if det.ambiguous:
                    abstain_count += 1
                pred_intent = det.intent
                conf = s1.choices["domain"].top1_prob
            pred_route = map_intent_to_route(pred_intent)
            req_caps = det.required_capabilities
            req_mods = det.modality

        latencies.append((time.perf_counter() - t0) * 1000)
        confs.append(conf)
        corrects.append(pred_route == r["expected_route"])
        y_true_route.append(r["expected_route"])
        y_pred_route.append(pred_route)
        y_true_intent.append(r["expected_intent"])
        y_pred_intent.append(pred_intent.value)
        reg = r["register"]
        reg_breakdown[reg][1] += 1
        if pred_route == r["expected_route"]:
            reg_breakdown[reg][0] += 1

        ok, _ = _simulate_registry_compatibility(req_caps, req_mods, dev_models)
        expected_ok, _ = _simulate_registry_compatibility(
            r["expected_capabilities"], r["expected_modality"], dev_models
        )
        if ok or not expected_ok:
            compat_ok += 1

    f1_route = compute_macro_f1_precision_recall(y_true_route, y_pred_route)
    return {
        "system": "D_full_hybrid",
        "count": len(rows),
        "route_accuracy": compute_accuracy(y_true_route, y_pred_route),
        "intent_accuracy": compute_accuracy(y_true_intent, y_pred_intent),
        **f1_route,
        "ece": compute_ece(confs, corrects),
        "abstention_rate": round(abstain_count / len(rows), 4),
        "fallback_rate": round(fallback_count / len(rows), 4),
        "compatible_selection_pct": round(100.0 * compat_ok / len(rows), 2),
        "latency": compute_percentiles(latencies),
        "register_route_accuracy": {
            k: round(v[0] / v[1], 4) if v[1] else 0.0 for k, v in reg_breakdown.items()
        },
        "route_confusion_matrix": compute_confusion_matrix(y_true_route, y_pred_route),
    }


async def main() -> None:
    dev_rows = _load_jsonl(BENCH_DIR / "dataset_dev.jsonl")
    eval_rows = _load_jsonl(BENCH_DIR / "dataset_eval.jsonl")
    cfg = Settings()
    profiles = load_model_profiles(cfg.active_models_config_path)
    dev_models = [
        {
            "id": m.id,
            "capabilities": list(m.capabilities),
            "modalities": {"input": list(m.modalities.input)},
        }
        for m in profiles.profiles["dev-minimal"].models
    ]

    proc = psutil.Process()
    ram_before_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
    vram_before = _check_nvidia_vram_used_mib()

    adapter = LayaDecisionAdapter(
        enabled=True,
        checkpoint="convaiinnovations/laya-multilingual",
        device="cpu",
        experimental_mode=True,
    )
    t_init = time.perf_counter()
    await adapter.initialize()
    init_ms = round((time.perf_counter() - t_init) * 1000, 2)
    ram_after_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
    vram_after = _check_nvidia_vram_used_mib()

    policy = DecisionPolicyEngine()

    # Dev A/B check: English criteria vs Spanish criteria
    dev_laya_en, _ = await eval_system_b_laya(
        dev_rows, adapter, criteria_lang="en", dev_models=dev_models, policy=policy
    )
    dev_laya_es, _ = await eval_system_b_laya(
        dev_rows, adapter, criteria_lang="es", dev_models=dev_models, policy=policy
    )
    best_criteria_lang = (
        "en" if dev_laya_en["route_accuracy"] >= dev_laya_es["route_accuracy"] else "es"
    )

    # Full 210 held-out eval comparison
    sys_a = await eval_system_a_deterministic(eval_rows, dev_models)
    sys_b, laya_errors = await eval_system_b_laya(
        eval_rows, adapter, criteria_lang=best_criteria_lang, dev_models=dev_models, policy=policy
    )
    sys_c = await eval_system_c_qwen_ollama(eval_rows)
    sys_d = await eval_system_d_hybrid(
        eval_rows, adapter, criteria_lang=best_criteria_lang, dev_models=dev_models, policy=policy
    )

    # Concurrency & throughput test on CPU (8 concurrent evaluations)
    sample_state = DecisionState(
        message="Escribe una función en Python para validar esquemas JSON.",
        language="es",
        available_capabilities=["chat"],
    )
    s1_q = build_stage1_questions(criteria_lang=best_criteria_lang)
    t_conc = time.perf_counter()
    await asyncio.gather(*[adapter.evaluate(sample_state, s1_q, lang="es") for _ in range(8)])
    conc_sec = time.perf_counter() - t_conc

    await adapter.close()

    report = {
        "checkpoint": adapter.checkpoint,
        "revision": adapter.resolved_revision,
        "laya_version": adapter._laya_version,
        "device": adapter.device,
        "dev_dataset_size": len(dev_rows),
        "eval_dataset_size": len(eval_rows),
        "resources": {
            "init_time_ms": init_ms,
            "ram_before_load_mb": ram_before_mb,
            "ram_after_load_mb": ram_after_mb,
            "ram_delta_mb": round(ram_after_mb - ram_before_mb, 2),
            "cpu_count": psutil.cpu_count(logical=True),
            "vram_before": vram_before,
            "vram_after": vram_after,
            "concurrent_8_requests_sec": round(conc_sec, 3),
            "throughput_req_per_sec": round(8.0 / conc_sec, 2),
        },
        "dev_ab_english_vs_spanish_labels": {
            "en": dev_laya_en,
            "es": dev_laya_es,
            "selected_best_criteria_lang": best_criteria_lang,
        },
        "eval_results": {
            "A_deterministic": sys_a,
            "B_laya_multilingual": sys_b,
            "C_qwen2_5_0_5b": sys_c,
            "D_full_hybrid": sys_d,
        },
        "laya_sample_errors": laya_errors,
    }
    (BENCH_DIR / "results_latest.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "init_ms": init_ms,
                "ram_delta_mb": report["resources"]["ram_delta_mb"],
                "best_criteria_lang": best_criteria_lang,
                "A_route_acc": sys_a["route_accuracy"],
                "B_route_acc": sys_b["route_accuracy"],
                "B_ece": sys_b["ece"],
                "B_p50_ms": sys_b["latency"]["p50_ms"],
                "C_status": sys_c.get("status"),
                "C_route_acc": sys_c.get("route_accuracy"),
                "D_route_acc": sys_d["route_accuracy"],
                "D_ece": sys_d["ece"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
