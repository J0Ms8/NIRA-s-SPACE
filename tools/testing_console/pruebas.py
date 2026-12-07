import json
from typing import Any

import streamlit as st

from client import (
    AuthCredentials,
    ConsoleApiError,
    ExecutionRecord,
    MetricReading,
    NiraConsoleClient,
    is_localhost_url,
)

st.set_page_config(
    page_title="NIRA Testing Console",
    page_icon="N",
    layout="wide",
    initial_sidebar_state="expanded",
)


def _init_state() -> None:
    defaults: dict[str, Any] = {
        "backend_url": "http://127.0.0.1:8000",
        "auth": None,
        "models_cache": [],
        "models_health": None,
        "router_health": None,
        "system_health": None,
        "router_available": False,
        "last_router_decision": None,
        "chat_history": [],
        "execution_records": [],
        "comparison_results": [],
        "pending_router_warning": False,
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def _fmt_metric(reading: MetricReading) -> str:
    unit_suffix = f" {reading.unit}" if reading.unit else ""
    val = "—" if reading.value is None else f"{reading.value}{unit_suffix}"
    return f"{val} [{reading.source.upper()}]"


def _model_lookup_map(models: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {m["model_id"]: m for m in models if "model_id" in m}


def _render_execution_monitor(
    placeholder: Any,
    record: ExecutionRecord | None,
    model_map: dict[str, dict[str, Any]],
) -> None:
    with placeholder.container(border=True):
        st.markdown("**Execution Monitor (Live)**")
        if record is None:
            st.caption("No inference execution yet in this session.")
            return

        resolved_meta = model_map.get(record.resolved_model_id or "", {})
        resolved_name = record.resolved_runtime_model_id or resolved_meta.get("model_name") or "—"
        status_icon = {"running": "🟡", "success": "🟢", "error": "🔴"}.get(record.status, "⚪")

        st.markdown(
            f"**Status:** {status_icon} `{record.status}` · "
            f"**Request ID:** `{record.request_id or 'unavailable'}`"
        )
        st.markdown(
            f"**Requested:** `{record.requested_model}` → "
            f"**Resolved:** `{record.resolved_model_id or '—'}` (`{resolved_name}`)"
        )
        st.markdown(
            f"**Runtime:** `{record.runtime or '—'}` · **Mode:** `{record.selection_mode or '—'}`"
        )
        st.markdown(
            f"- **Latency:** {_fmt_metric(record.latency_ms)}\n"
            f"- **TTFT:** {_fmt_metric(record.ttft_ms)}\n"
            f"- **Tokens (in / out / total):** "
            f"{_fmt_metric(record.prompt_tokens)} / "
            f"{_fmt_metric(record.completion_tokens)} / "
            f"{_fmt_metric(record.total_tokens)}"
        )

        if record.error:
            st.error(f"Error: {record.error}")

        with st.expander(f"Execution Events ({len(record.events)})", expanded=False):
            for ev in record.events:
                st.text(f"[{ev.timestamp}] {ev.event} — {ev.detail}")


def _render_router_monitor(router_available: bool, decision: dict[str, Any] | None) -> None:
    with st.container(border=True):
        st.markdown("**Decision Monitor (Laya + Policy + Registry)**")
        if not router_available:
            st.info(
                "Router automático no detectado (`/api/v1/router/preview`). "
                "No se simulan decisiones de enrutamiento."
            )
            return
        if decision is None:
            st.caption(
                "Decision Engine conectado. Usa `Auto (Laya Decision Engine)` o `Preview Route` "
                "para inspeccionar Laya, Policy Engine y Model Registry por separado."
            )
            return

        supported = decision.get("execution_supported", True)
        status_badge = "🟢 SUPPORTED" if supported else "🟠 UNSUPPORTED"
        fb = decision.get("fallback") or {}
        dec_fb = decision.get("decision_fallback") or {}
        fb_used = bool(fb.get("occurred") or dec_fb.get("fallback_used"))
        if fb.get("occurred"):
            fb_text = (
                f"YES (`{fb.get('original_model_id')}` → `{fb.get('fallback_model_id')}`: "
                f"{fb.get('reason')})"
            )
        elif dec_fb.get("fallback_used"):
            fb_text = f"YES (Decision fallback: {dec_fb.get('fallback_reason')})"
        else:
            fb_text = "No"

        laya_dec = decision.get("laya_decisions") or {}
        policy = decision.get("policy_outcome") or {}
        checkpoint = laya_dec.get("checkpoint") or "—"
        lat_ms = decision.get("decision_latency_ms")
        lat_src = decision.get("decision_latency_source", "unavailable")
        lat_str = (
            f"{lat_ms} ms [{lat_src.upper()}]"
            if lat_ms is not None
            else f"— [{lat_src.upper()}]"
        )

        st.markdown(
            f"**Status:** `{status_badge}` · **Mode:** `{decision.get('routing_mode', 'auto')}` · "
            f"**Lang:** `{decision.get('input_language', '—')}` · **Decision Latency:** `{lat_str}`"
        )
        if decision.get("message_preview"):
            st.caption(f"Texto analizado: `{decision['message_preview']}`")

        # 1. Laya Recommendation
        st.markdown("##### 1. Laya Recommendation")
        choices = laya_dec.get("choices") or {}
        scores = laya_dec.get("scores") or {}
        nouls = laya_dec.get("nouls") or {}
        conf_val = decision.get("classification_confidence")
        conf_str = f"{conf_val:.4f}" if isinstance(conf_val, (int, float)) else "—"
        st.markdown(
            f"- **Checkpoint:** `{checkpoint}` (`{laya_dec.get('device', 'cpu')}`) · "
            f"**Method:** `{decision.get('classification_method')}` · "
            f"**Confidence:** `{conf_str}`\n"
            f"- **Intent:** `{decision.get('intent')}` (`{decision.get('task_type')}`) · "
            f"**Modality:** `{', '.join(decision.get('modality', []))}` · "
            f"**Complexity:** `{decision.get('complexity')}`"
        )
        if choices or scores or nouls:
            with st.expander("Laya Primitives (choice / score / noul)", expanded=False):
                if choices:
                    st.markdown("**Choice distributions:**")
                    st.json(choices)
                if scores:
                    st.markdown("**Score outputs:**")
                    st.json(scores)
                if nouls:
                    st.markdown("**Noul outputs:**")
                    st.json(nouls)

        # 2. Policy Decision
        st.markdown("##### 2. Policy Decision")
        thresholds = policy.get("thresholds_applied") or {}
        thresh_str = (
            f"conf>={thresholds.get('choice_min_confidence', '—')}, "
            f"margin>={thresholds.get('choice_min_margin', '—')}, "
            f"noul>={thresholds.get('noul_default_threshold', '—')}"
            if thresholds
            else "—"
        )
        route_val = decision.get("selected_route") or policy.get("selected_route") or "—"
        st.markdown(
            f"- **Outcome:** `{policy.get('outcome', '—')}` · **Route:** `{route_val}`\n"
            f"- **Thresholds:** `{thresh_str}`\n"
            f"- **Fallback:** {fb_text}"
        )

        # 3. Model Registry Resolution (distinct from Execution Monitor)
        st.markdown("##### 3. Model Registry Resolution")
        cand_list = decision.get("candidate_models") or []
        cand_names = (
            ", ".join(c.get("model_id", "?") for c in cand_list if c.get("routable")) or "—"
        )
        rt_model = decision.get("selected_runtime_model_id") or "—"
        rt_name = decision.get("runtime") or "—"
        st.markdown(
            f"- **Routable Candidates:** `{cand_names}`\n"
            f"- **Required Caps:** `{', '.join(decision.get('required_capabilities', []))}`\n"
            f"- **Resolved Model (Registry):** `{decision.get('selected_model') or 'None'}` "
            f"(`{rt_model}` on `{rt_name}`)"
        )
        if fb_used:
            st.caption("Fallback trace active — check policy & registry details above.")
        st.caption(f"Motivo: {decision.get('selection_reason', '')}")
        if not supported and decision.get("unsupported_reason"):
            st.warning(decision["unsupported_reason"])


def _refresh_models(
    client: NiraConsoleClient, auth: AuthCredentials, *, probe_health: bool
) -> None:
    if probe_health:
        health = client.get_models_health(auth)
        st.session_state["models_health"] = health
        st.session_state["models_cache"] = health.get("models", [])
    else:
        st.session_state["models_cache"] = client.list_models(auth)


def _execute_chat(
    client: NiraConsoleClient,
    auth: AuthCredentials,
    *,
    requested_model: str,
    messages: list[dict[str, Any]],
    stream: bool,
    temperature: float,
    max_tokens: int,
    stream_text_box: Any | None = None,
    monitor_box: Any | None = None,
    model_map: dict[str, dict[str, Any]] | None = None,
) -> ExecutionRecord:
    lookup = model_map or {}
    if not stream:
        rec = client.chat_completion(
            auth,
            model=requested_model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if monitor_box is not None:
            _render_execution_monitor(monitor_box, rec, lookup)
        return rec

    final_record: ExecutionRecord | None = None
    for update in client.stream_chat(
        auth,
        model=requested_model,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
    ):
        final_record = update.record
        if stream_text_box is not None:
            if update.accumulated_text:
                stream_text_box.markdown(update.accumulated_text)
            elif update.stage == "start":
                stream_text_box.caption("Streaming started...")
        if monitor_box is not None:
            _render_execution_monitor(monitor_box, final_record, lookup)
    assert final_record is not None
    return final_record


def _render_chat_and_observability(
    client: NiraConsoleClient,
    auth: AuthCredentials,
    models: list[dict[str, Any]],
    model_map: dict[str, dict[str, Any]],
) -> None:
    st.title("NIRA SPACE — Chat & Observability")

    with st.expander("Model Selector (`GET /api/v1/models`)", expanded=True):
        b1, b2, _ = st.columns([1, 1.3, 4])
        if b1.button("Refresh List", width="stretch"):
            try:
                _refresh_models(client, auth, probe_health=False)
                st.rerun()
            except ConsoleApiError as exc:
                st.error(str(exc))
        if b2.button("Probe Runtime Health", width="stretch"):
            try:
                _refresh_models(client, auth, probe_health=True)
                st.rerun()
            except ConsoleApiError as exc:
                st.error(str(exc))

        if models:
            table_rows = [
                {
                    "Name": m.get("name"),
                    "ID": m.get("model_id"),
                    "Model": m.get("model_name"),
                    "Runtime": m.get("runtime"),
                    "Status": m.get("status"),
                    "Available": m.get("runtime_available"),
                    "Active": m.get("is_active"),
                    "Health": m.get("health_status"),
                    "Routable": m.get("routable"),
                    "VRAM (GB)": m.get("estimated_vram_gb"),
                    "Capabilities": ", ".join(m.get("capabilities", [])),
                }
                for m in models
            ]
            st.dataframe(table_rows, width="stretch", hide_index=True)
        else:
            st.warning("No models returned by /api/v1/models.")

    col_chat, col_obs = st.columns([1.45, 1.0], gap="medium")

    with col_chat:
        st.subheader("Chat de pruebas")
        mode = st.radio(
            "Routing Mode",
            ["Auto (Laya Decision Engine)", "Manual (Explicit Model)"],
            horizontal=True,
        )

        selected_model_id: str | None = None
        if mode.startswith("Manual"):
            options = [m["model_id"] for m in models]
            if options:
                selected_model_id = st.selectbox(
                    "Model",
                    options=options,
                    format_func=lambda mid: (
                        f"{mid} ({model_map[mid]['model_name']} · "
                        f"{model_map[mid].get('health_status')})"
                    ),
                )
            else:
                st.warning("No registered models available to select.")
        else:
            st.text_input(
                "Model",
                value="nira-auto (Laya Decision Engine + Policy + Registry)",
                disabled=True,
            )
            selected_model_id = "nira-auto"
            if not st.session_state["router_available"]:
                st.info(
                    "El modo Auto requiere Phase 3 (`/api/v1/router/preview`). "
                    "Mientras tanto, selecciona `Manual (Explicit Model)` arriba para chatear "
                    "con tus modelos locales."
                )
            else:
                with st.expander("Router Preview (Sin ejecutar generación)", expanded=False):
                    preview_txt = st.text_input(
                        "Prompt a analizar",
                        key="router_preview_input",
                        placeholder="Ej: Resuelve esta integral o Analiza esta imagen",
                    )
                    if st.button("Preview Route", width="stretch") and preview_txt.strip():
                            try:
                                dec = client.preview_router(
                                    auth,
                                    {
                                        "message": preview_txt.strip(),
                                        "stream": True,
                                    },
                                )
                                st.session_state["last_router_decision"] = dec
                                st.rerun()
                            except ConsoleApiError as exc:
                                st.error(str(exc))

        c_t, c_m, c_s, c_clr = st.columns([1.2, 1.2, 1.3, 0.9])
        temperature = c_t.slider("Temp", min_value=0.0, max_value=1.5, value=0.2, step=0.1)
        max_tokens = c_m.number_input(
            "Max Tokens", min_value=16, max_value=8192, value=128, step=32
        )
        use_stream = c_s.toggle("Stream SSE", value=True)
        if c_clr.button("Clear Chat", width="stretch"):
            st.session_state["chat_history"] = []
            st.rerun()

        chat_container = st.container(border=True)
        with chat_container:
            if not st.session_state["chat_history"]:
                st.caption("Envía un mensaje abajo para probar el modelo seleccionado.")
            for msg in st.session_state["chat_history"]:
                with st.chat_message(msg["role"]):
                    st.markdown(msg["content"])
                    if msg.get("meta"):
                        st.caption(msg["meta"])
            live_user_slot = st.empty()
            live_assistant_slot = st.empty()

    with col_obs:
        router_placeholder = st.empty()
        with router_placeholder:
            _render_router_monitor(
                st.session_state["router_available"],
                st.session_state["last_router_decision"],
            )
        latest = (
            st.session_state["execution_records"][0]
            if st.session_state["execution_records"]
            else None
        )
        monitor_placeholder = st.empty()
        _render_execution_monitor(monitor_placeholder, latest, model_map)

        if st.session_state["execution_records"]:
            st.markdown("**Session Execution History**")
            hist_rows = [
                {
                    "Requested": r.requested_model,
                    "Resolved": r.resolved_model_id,
                    "Runtime": r.runtime,
                    "Status": r.status,
                    "Latency": _fmt_metric(r.latency_ms),
                    "TTFT": _fmt_metric(r.ttft_ms),
                    "Tokens": _fmt_metric(r.total_tokens),
                    "ReqID": (r.request_id or "")[:8],
                }
                for r in st.session_state["execution_records"][:15]
            ]
            st.dataframe(hist_rows, width="stretch", hide_index=True)

    # Top-level chat_input (never nested inside st.columns or st.tabs)
    prompt = st.chat_input("Escribe un mensaje para probar NIRA SPACE...")
    if prompt:
        if mode.startswith("Auto") and not st.session_state["router_available"]:
            st.warning(
                "Auto mode with Phase 3 Router is pending implementation "
                "(`/api/v1/router/preview` not found). "
                "Switch to `Manual (Explicit Model)` to test models now."
            )
        elif selected_model_id:
            if mode.startswith("Auto"):
                prior_msgs = [
                    {"role": m["role"], "content": m["content"]}
                    for m in st.session_state["chat_history"]
                ]
                try:
                    preview_dec = client.preview_router(
                        auth,
                        {
                            "message": prompt,
                            "messages": prior_msgs + [{"role": "user", "content": prompt}],
                            "stream": use_stream,
                            "max_tokens": int(max_tokens),
                        },
                    )
                    st.session_state["last_router_decision"] = preview_dec
                    with router_placeholder:
                        _render_router_monitor(True, preview_dec)
                    if not preview_dec.get("execution_supported", True):
                        st.warning(
                            preview_dec.get("unsupported_reason")
                            or "La solicitud requiere capacidades no disponibles actualmente."
                        )
                        return
                except ConsoleApiError as exc:
                    st.error(f"Router preview error: {exc}")
                    return

            st.session_state["chat_history"].append({"role": "user", "content": prompt})
            with live_user_slot.chat_message("user"):
                st.markdown(prompt)

            api_messages = [
                {"role": m["role"], "content": m["content"]}
                for m in st.session_state["chat_history"]
            ]
            with live_assistant_slot.chat_message("assistant"):
                stream_box = st.empty()
                rec = _execute_chat(
                    client,
                    auth,
                    requested_model=selected_model_id,
                    messages=api_messages,
                    stream=use_stream,
                    temperature=float(temperature),
                    max_tokens=int(max_tokens),
                    stream_text_box=stream_box,
                    monitor_box=monitor_placeholder,
                    model_map=model_map,
                )
                if rec.routing_decision is not None:
                    st.session_state["last_router_decision"] = rec.routing_decision
                    with router_placeholder:
                        _render_router_monitor(True, rec.routing_decision)
                if rec.status == "error":
                    stream_box.error(rec.error or "Inference failed")
                else:
                    stream_box.markdown(rec.content)

                resolved_info = model_map.get(rec.resolved_model_id or "", {})
                resolved_model_name = (
                    rec.resolved_runtime_model_id or resolved_info.get("model_name") or "—"
                )
                meta_line = (
                    f"Requested: `{rec.requested_model}` → "
                    f"Resolved: `{rec.resolved_model_id}` "
                    f"(`{resolved_model_name}`) | Runtime: `{rec.runtime}` | "
                    f"Latency: {_fmt_metric(rec.latency_ms)} | "
                    f"TTFT: {_fmt_metric(rec.ttft_ms)} | "
                    f"ReqID: `{rec.request_id}`"
                )
                st.caption(meta_line)

            st.session_state["chat_history"].append(
                {
                    "role": "assistant",
                    "content": rec.content if rec.status == "success" else f"Error: {rec.error}",
                    "meta": meta_line,
                }
            )
            st.session_state["execution_records"].insert(0, rec)


def _render_runtime_status(client: NiraConsoleClient, auth: AuthCredentials) -> None:
    st.title("NIRA SPACE — Runtime & Infrastructure Status")
    c_ref, c_probe, _ = st.columns([1.4, 1.8, 3])
    if c_ref.button("Refresh Runtime & System Probes"):
        try:
            st.session_state["system_health"] = client.get_system_health(auth)
            st.session_state["models_health"] = client.get_models_health(auth)
            if st.session_state.get("router_available"):
                st.session_state["router_health"] = client.get_router_health(auth, probe=False)
        except ConsoleApiError as exc:
            st.error(str(exc))
    if c_probe.button("Probe Laya Decision Reference"):
        try:
            st.session_state["router_health"] = client.get_router_health(auth, probe=True)
        except ConsoleApiError as exc:
            st.error(str(exc))

    rh = st.session_state.get("router_health")
    if rh:
        st.subheader("Decision Engine Status (`/api/v1/router/health`)")
        ref_lat = rh.get("reference_latency_ms") or {}
        st.markdown(
            f"- **Status:** `{rh.get('status')}` · **Loaded:** `{rh.get('model_loaded')}` · "
            f"**Device:** `{rh.get('device')}`\n"
            f"- **Checkpoint:** `{rh.get('checkpoint')}` (`rev={rh.get('revision') or '—'}`)\n"
            f"- **Reference Latency:** `{ref_lat.get('value') or '—'} ms` "
            f"[{str(ref_lat.get('source', 'unavailable')).upper()}] · "
            f"**Fallback Order:** `{', '.join(rh.get('fallback_order', []))}`"
        )

    sh = st.session_state.get("system_health") or {}
    if sh:
        gpus = sh.get("gpus") or []
        st.subheader("Local GPU Telemetry (Real Probe)")
        if not gpus:
            st.caption(
                f"Status: `{sh.get('gpu_probe_status', 'unavailable')}` — "
                f"{sh.get('gpu_probe_note', 'No GPU data')}"
            )
        else:
            for gpu in gpus:
                vtot = gpu.get("vram_total_mib", {})
                vused = gpu.get("vram_used_mib", {})
                st.markdown(
                    f"- **GPU #{gpu['index']} {gpu['name']}** — "
                    f"VRAM `{vused.get('value')}/{vtot.get('value')} MiB` "
                    f"[{vtot.get('source', 'unavailable').upper()}], "
                    f"Driver `{gpu.get('driver_version')}`"
                )

        st.subheader("Auxiliary Services")
        services = sh.get("services") or {}
        svc_rows = [
            {
                "Service": name,
                "Status": info.get("status"),
                "Provenance": info.get("source"),
                "Latency (ms)": (info.get("latency_ms") or {}).get("value"),
                "Detail": info.get("detail"),
            }
            for name, info in services.items()
        ]
        if svc_rows:
            st.dataframe(svc_rows, width="stretch", hide_index=True)

        st.subheader("Separated Queue Lanes")
        if sh.get("queue_lanes"):
            q_rows = [
                {
                    "Lane": q.get("lane_type"),
                    "Key Pattern": q.get("key_pattern"),
                    "Depth": (q.get("depth") or {}).get("value"),
                    "Provenance": (q.get("depth") or {}).get("source"),
                    "Purpose": q.get("purpose"),
                }
                for q in sh["queue_lanes"]
            ]
            st.dataframe(q_rows, width="stretch", hide_index=True)

    mh = st.session_state.get("models_health")
    if mh and mh.get("runtimes"):
        st.subheader("Inference Runtimes (`/api/v1/models/health`)")
        st.code(json.dumps(mh["runtimes"], indent=2), language="json")


def _render_model_comparison(
    client: NiraConsoleClient,
    auth: AuthCredentials,
    models: list[dict[str, Any]],
    model_map: dict[str, dict[str, Any]],
) -> None:
    st.title("NIRA SPACE — Model Comparison (Sequential)")
    st.caption("Executes Model A then Model B sequentially to respect the local 8 GB VRAM budget.")
    if not models:
        st.warning("Need registered models from /api/v1/models to compare.")
        return

    options = [m["model_id"] for m in models]
    cc1, cc2 = st.columns(2)
    model_a = cc1.selectbox("Model A", options=options, index=0, key="cmp_a")
    model_b = cc2.selectbox("Model B", options=options, index=min(1, len(options) - 1), key="cmp_b")

    vram_a = float(model_map[model_a].get("estimated_vram_gb", 0.0))
    vram_b = float(model_map[model_b].get("estimated_vram_gb", 0.0))
    if vram_a + vram_b > 7.5:
        st.warning(
            f"Combined estimated VRAM ({vram_a + vram_b:.1f} GB) exceeds "
            "7.5 GB usable laptop VRAM; sequential execution runs one model at a time."
        )

    cmp_prompt = st.text_area(
        "Shared Comparison Prompt",
        value="Explain the difference between TCP and UDP in two concise sentences.",
    )
    cmp_temp = st.slider("Comparison Temperature", 0.0, 1.5, 0.0, 0.1)
    cmp_max_tok = st.number_input("Comparison Max Tokens", 16, 2048, 96, 16)

    if st.button("Run Sequential Comparison", type="primary"):
        msgs = [{"role": "user", "content": cmp_prompt}]
        with st.spinner(f"1/2 Running {model_a}..."):
            rec_a = client.chat_completion(
                auth,
                model=model_a,
                messages=msgs,
                temperature=float(cmp_temp),
                max_tokens=int(cmp_max_tok),
            )
        with st.spinner(f"2/2 Running {model_b}..."):
            rec_b = client.chat_completion(
                auth,
                model=model_b,
                messages=msgs,
                temperature=float(cmp_temp),
                max_tokens=int(cmp_max_tok),
            )
        st.session_state["comparison_results"] = [rec_a, rec_b]
        st.session_state["execution_records"].insert(0, rec_b)
        st.session_state["execution_records"].insert(0, rec_a)

    if len(st.session_state["comparison_results"]) == 2:
        rec_a, rec_b = st.session_state["comparison_results"]
        cmp_table = [
            {
                "Requested": r.requested_model,
                "Resolved": r.resolved_model_id,
                "Model Name": r.resolved_runtime_model_id
                or model_map.get(r.resolved_model_id or "", {}).get("model_name"),
                "Runtime": r.runtime,
                "Status": r.status,
                "Latency": _fmt_metric(r.latency_ms),
                "TTFT": _fmt_metric(r.ttft_ms),
                "Tokens": _fmt_metric(r.total_tokens),
            }
            for r in (rec_a, rec_b)
        ]
        st.dataframe(cmp_table, width="stretch", hide_index=True)

        rcol1, rcol2 = st.columns(2)
        for col, rec in ((rcol1, rec_a), (rcol2, rec_b)):
            with col.container(border=True):
                st.markdown(f"**{rec.requested_model}** → `{rec.resolved_model_id}`")
                if rec.error:
                    st.error(rec.error)
                else:
                    st.markdown(rec.content)


def main() -> None:
    _init_state()

    client: NiraConsoleClient | None = None
    try:
        with st.sidebar:
            st.title("NIRA Testing Console")
            st.caption("Dev-only HTTP observability & manual/auto testing tool")

            url_input = st.text_input("Backend API URL", value=st.session_state["backend_url"])
            st.session_state["backend_url"] = url_input.strip()
            if not is_localhost_url(st.session_state["backend_url"]):
                st.error(
                    "Security guard: Testing Console only permits localhost/127.0.0.1 backend URLs."
                )
                st.stop()

            client = NiraConsoleClient(base_url=st.session_state["backend_url"])

            if st.button("Check Backend & Router", width="stretch"):
                try:
                    st.session_state["system_health"] = client.get_system_health(
                        st.session_state.get("auth")
                    )
                    st.session_state["router_available"] = client.check_router_endpoint_available()
                except ConsoleApiError as exc:
                    st.error(str(exc))

            if st.session_state["system_health"] is None:
                try:
                    st.session_state["system_health"] = client.get_system_health(
                        st.session_state.get("auth")
                    )
                    st.session_state["router_available"] = client.check_router_endpoint_available()
                except ConsoleApiError as exc:
                    st.session_state["system_health"] = {
                        "status": "unavailable",
                        "error": str(exc),
                    }

            sys_health = st.session_state["system_health"] or {}
            if sys_health.get("environment") == "production":
                st.error(
                    "BLOCKED: Connected backend reports ENVIRONMENT=production. "
                    "NIRA Testing Console is restricted to development environments."
                )
                st.stop()

            st.markdown(
                f"**Backend:** `{sys_health.get('status', 'unavailable')}` · "
                f"**Profile:** `{sys_health.get('active_model_profile', '—')}`"
            )
            if "error" in sys_health:
                st.warning(sys_health["error"])

            st.divider()
            section = st.radio(
                "Console Section",
                ["Chat & Observability", "Runtime Status", "Model Comparison"],
            )

            st.divider()
            st.subheader("Authentication (In-Memory)")
            auth: AuthCredentials | None = st.session_state["auth"]
            if auth is None:
                auth_mode = st.radio("Method", ["Login", "Register", "API Key"], horizontal=True)
                if auth_mode in ("Login", "Register"):
                    with st.form("auth_credentials_form"):
                        email = st.text_input("Email", key="auth_email")
                        password = st.text_input("Password", type="password", key="auth_pw")
                        submitted = st.form_submit_button(auth_mode, width="stretch")
                    if submitted:
                        try:
                            tok = (
                                client.register(email, password)
                                if auth_mode == "Register"
                                else client.login(email, password)
                            )
                            new_auth = AuthCredentials(
                                auth_type="jwt",
                                secret=tok["access_token"],
                                email=tok["email"],
                                role=tok["role"],
                            )
                            _refresh_models(client, new_auth, probe_health=True)
                            st.session_state["auth"] = new_auth
                            st.rerun()
                        except ConsoleApiError as exc:
                            st.error(str(exc))
                else:
                    with st.form("auth_apikey_form"):
                        api_key = st.text_input("X-API-Key", type="password", key="auth_apikey")
                        key_submitted = st.form_submit_button(
                            "Authenticate API Key", width="stretch"
                        )
                    if key_submitted:
                        try:
                            cand = AuthCredentials(auth_type="api_key", secret=api_key.strip())
                            profile = client.me(cand)
                            cand.email = profile.get("email")
                            cand.role = profile.get("role")
                            _refresh_models(client, cand, probe_health=True)
                            st.session_state["auth"] = cand
                            st.rerun()
                        except ConsoleApiError as exc:
                            st.error(str(exc))
            else:
                st.success(f"{auth.email or 'Authenticated'} ({auth.role or auth.auth_type})")
                if st.button("Sign Out", width="stretch"):
                    st.session_state["auth"] = None
                    st.session_state["models_cache"] = []
                    st.session_state["models_health"] = None
                    st.rerun()

        auth = st.session_state["auth"]
        if auth is None:
            st.title("NIRA Testing Console")
            st.info(
                "Inicia sesión o regístrate en la barra lateral (JWT o API Key) para consultar "
                "modelos y comenzar a chatear."
            )
            return

        if not st.session_state["models_cache"]:
            try:
                _refresh_models(client, auth, probe_health=True)
            except ConsoleApiError as exc:
                st.error(f"Could not fetch models: {exc}")

        models: list[dict[str, Any]] = st.session_state["models_cache"]
        model_map = _model_lookup_map(models)

        if section == "Chat & Observability":
            _render_chat_and_observability(client, auth, models, model_map)
        elif section == "Runtime Status":
            _render_runtime_status(client, auth)
        else:
            _render_model_comparison(client, auth, models, model_map)
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    main()
