import asyncio
import base64
import json
import math
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config.settings import Settings
from app.core.context.manager import DEFAULT_MAX_IMAGE_BYTES
from app.core.rag.service import RAG_VECTOR_DIMENSIONS, RagService, chunk_text
from app.gateway.auth.dependencies import AuthActor
from app.gateway.routes.embeddings import router as embeddings_router
from app.inference.errors import (
    CapabilityMismatchError,
    InvalidInferenceRequestError,
)
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.rerank_adapter import RerankAdapter
from app.inference.schemas import (
    ChatMessage,
    EmbeddingRequest,
    GenerationRequest,
    RerankRequest,
)
from app.inference.tei_adapter import TEIAdapter
from app.inference.vllm_adapter import VLLMAdapter
from app.main import create_app
from app.storage.db import Base
from app.storage.models import (
    DocumentChunk,
    Message,
    ModelRecordORM,
    OperationUsageRecord,
)


def _unit_vec(seed: int, dim: int = RAG_VECTOR_DIMENSIONS) -> list[float]:
    vec = [0.0] * dim
    vec[seed % dim] = 1.0
    vec[(seed * 7 + 3) % dim] = 0.25
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec]


def _make_text_vec(text: str, dim: int = RAG_VECTOR_DIMENSIONS) -> list[float]:
    lowered = text.lower()
    vec = [0.001] * dim
    if "h200" in lowered or "vram" in lowered or "nvlink" in lowered:
        vec[0] += 5.0
    if "qwen" in lowered or "vision" in lowered or "image" in lowered:
        vec[1] += 5.0
    if "postgres" in lowered or "pgvector" in lowered or "rag" in lowered:
        vec[2] += 5.0
    if "cooking" in lowered or "pasta" in lowered:
        vec[3] += 5.0
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec]


async def test_ollama_adapter_embed_legacy_fallback_and_vision_chat() -> None:
    captured_chat: list[dict[str, Any]] = []
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nmock-png").decode("ascii")
    jpeg_b64 = base64.b64encode(b"\xff\xd8\xff\xe0mock-jpeg").decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if request.url.path == "/api/embed":
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "embeddings": [_unit_vec(0), _unit_vec(1)],
                    "prompt_eval_count": 14,
                },
            )
        if request.url.path == "/api/chat":
            captured_chat.append(body)
            if body.get("stream"):
                ndjson = (
                    json.dumps({"message": {"content": "Saw "}, "done": False})
                    + "\n"
                    + json.dumps(
                        {
                            "message": {"content": "images"},
                            "done": True,
                            "done_reason": "stop",
                            "prompt_eval_count": 20,
                            "eval_count": 4,
                        }
                    )
                    + "\n"
                )
                return httpx.Response(200, text=ndjson)
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": "Vision reply"},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 18,
                    "eval_count": 3,
                },
            )
        return httpx.Response(404)

    client = httpx.AsyncClient(
        base_url="http://mock-ollama:11434",
        transport=httpx.MockTransport(handler),
    )
    adapter = OllamaAdapter("http://mock-ollama:11434", client=client)

    emb = await adapter.embed(
        EmbeddingRequest(
            model="mxbai-embed-large:latest",
            input=["first doc", "second doc"],
            dimensions=1024,
        )
    )
    assert emb.runtime == "ollama"
    assert len(emb.data) == 2
    assert len(emb.data[0].embedding) == 1024
    assert emb.usage.prompt_tokens == 14
    assert emb.usage.total_tokens == 14
    assert emb.usage.source == "measured"

    mm_msg = ChatMessage(
        role="user",
        content=[
            {"type": "text", "text": "Describe both images"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png_b64}"}},
            {"type": "image_base64", "data": jpeg_b64, "mime_type": "image/jpeg"},
        ],
    )
    chat_res = await adapter.chat(GenerationRequest(model="llava:7b", messages=[mm_msg]))
    assert chat_res.content == "Vision reply"
    assert captured_chat[0]["messages"][0]["content"] == "Describe both images"
    assert captured_chat[0]["messages"][0]["images"] == [png_b64, jpeg_b64]

    chunks = [
        c
        async for c in adapter.chat_stream(
            GenerationRequest(model="llava:7b", messages=[mm_msg])
        )
    ]
    assert "".join(c.delta for c in chunks) == "Saw images"
    assert captured_chat[1]["messages"][0]["images"] == [png_b64, jpeg_b64]

    # Legacy /api/embeddings fallback when /api/embed returns route-level 404
    def legacy_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(404, text="404 page not found")
        if request.url.path == "/api/embeddings":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={"embedding": _make_text_vec(body["prompt"]), "prompt_eval_count": 5},
            )
        return httpx.Response(404)

    legacy_adapter = OllamaAdapter(
        "http://mock-ollama:11434",
        client=httpx.AsyncClient(
            base_url="http://mock-ollama:11434",
            transport=httpx.MockTransport(legacy_handler),
        ),
    )
    leg_emb = await legacy_adapter.embed(
        EmbeddingRequest(model="mxbai-embed-large:latest", input=["one", "two"])
    )
    assert len(leg_emb.data) == 2
    assert leg_emb.usage.prompt_tokens == 10


async def test_vllm_adapter_embed_capabilities_and_multimodal_chat() -> None:
    captured_chat: list[dict[str, Any]] = []
    captured_embed: list[dict[str, Any]] = []
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nqwen-vlm").decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "Qwen/Qwen3.6-35B-A3B-FP8", "max_model_len": 262144},
                        {"id": "Qwen/Qwen3-Embedding-0.6B", "max_model_len": 32768},
                        {"id": "BAAI/bge-reranker-v2-m3", "max_model_len": 8192},
                        {"id": "Qwen/Qwen2.5-72B-Instruct", "max_model_len": 32768},
                    ]
                },
            )
        if request.url.path == "/v1/embeddings":
            body = json.loads(request.content.decode("utf-8"))
            captured_embed.append(body)
            return httpx.Response(
                200,
                json={
                    "id": "emb-vllm-1",
                    "model": body["model"],
                    "data": [
                        {"index": 1, "embedding": _unit_vec(1)},
                        {"index": 0, "embedding": _unit_vec(0)},
                    ],
                    "usage": {"prompt_tokens": 12, "total_tokens": 12},
                },
            )
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            captured_chat.append(body)
            if body.get("stream"):
                sse = (
                    "data: "
                    + json.dumps(
                        {
                            "id": "c1",
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"content": "Qwen3.6 "},
                                    "finish_reason": None,
                                }
                            ],
                        }
                    )
                    + "\n\n"
                    + "data: "
                    + json.dumps(
                        {
                            "id": "c1",
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"content": "Vision"},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 25,
                                "completion_tokens": 2,
                                "total_tokens": 27,
                            },
                        }
                    )
                    + "\n\n"
                    + "data: [DONE]\n\n"
                )
                return httpx.Response(200, text=sse)
            return httpx.Response(
                200,
                json={
                    "id": "c0",
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "Image analyzed"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 3, "total_tokens": 33},
                },
            )
        return httpx.Response(404)

    adapter = VLLMAdapter(
        "http://mock-vllm:8000",
        client=httpx.AsyncClient(
            base_url="http://mock-vllm:8000",
            transport=httpx.MockTransport(handler),
        ),
    )
    caps = adapter.get_capabilities()
    assert caps.supports_vision is True
    assert caps.supports_embeddings is True
    assert caps.supports_reranking is False

    models = await adapter.list_models()
    by_id = {m.runtime_model_id: m for m in models}
    assert by_id["Qwen/Qwen3.6-35B-A3B-FP8"].capabilities.vision is True
    assert by_id["Qwen/Qwen3.6-35B-A3B-FP8"].capabilities.chat is True
    assert by_id["Qwen/Qwen3-Embedding-0.6B"].capabilities.embeddings is True
    assert by_id["Qwen/Qwen3-Embedding-0.6B"].capabilities.chat is False
    assert by_id["BAAI/bge-reranker-v2-m3"].capabilities.reranking is True
    assert by_id["BAAI/bge-reranker-v2-m3"].capabilities.chat is False
    assert by_id["Qwen/Qwen2.5-72B-Instruct"].capabilities.vision is False

    emb = await adapter.embed(
        EmbeddingRequest(
            model="Qwen/Qwen3-Embedding-0.6B",
            input=["alpha", "beta"],
            dimensions=1024,
        )
    )
    assert captured_embed[0]["dimensions"] == 1024
    assert emb.data[0].index == 0
    assert emb.data[0].embedding == _unit_vec(0)
    assert emb.usage.prompt_tokens == 12

    mm_msg = ChatMessage(
        role="user",
        content=[
            {"type": "text", "text": "Inspect diagram"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png_b64}"}},
            {"type": "image_base64", "data": png_b64, "mime_type": "image/jpeg"},
        ],
    )
    chat_res = await adapter.chat(
        GenerationRequest(model="Qwen/Qwen3.6-35B-A3B-FP8", messages=[mm_msg])
    )
    assert chat_res.content == "Image analyzed"
    sent_blocks = captured_chat[0]["messages"][0]["content"]
    assert sent_blocks[1] == {
        "type": "image_url",
        "image_url": {"url": f"data:image/png;base64,{png_b64}"},
    }
    assert sent_blocks[2] == {
        "type": "image_url",
        "image_url": {"url": f"data:image/jpeg;base64,{png_b64}"},
    }

    stream_chunks = [
        c
        async for c in adapter.chat_stream(
            GenerationRequest(model="Qwen/Qwen3.6-35B-A3B-FP8", messages=[mm_msg])
        )
    ]
    assert "".join(c.delta for c in stream_chunks) == "Qwen3.6 Vision"
    assert captured_chat[1]["messages"][0]["content"][1]["type"] == "image_url"


async def test_tei_and_rerank_adapters_contracts_and_errors() -> None:
    def tei_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200)
        if request.url.path == "/info":
            return httpx.Response(
                200,
                json={
                    "model_id": "Qwen/Qwen3-Embedding-0.6B",
                    "model_dtype": "bfloat16",
                    "max_input_length": 32768,
                },
            )
        if request.url.path == "/embed":
            body = json.loads(request.content.decode("utf-8"))
            if body.get("inputs") == "bad-dim":
                return httpx.Response(200, json=[[0.1] * 512])
            inputs = body["inputs"] if isinstance(body["inputs"], list) else [body["inputs"]]
            return httpx.Response(200, json=[_make_text_vec(t) for t in inputs])
        return httpx.Response(404)

    tei = TEIAdapter(
        "http://rag-embed:8080",
        client=httpx.AsyncClient(
            base_url="http://rag-embed:8080",
            transport=httpx.MockTransport(tei_handler),
        ),
    )
    assert tei.get_capabilities().supports_embeddings is True
    assert tei.get_capabilities().supports_streaming is False
    tei_health = await tei.health_check()
    assert tei_health.healthy is True
    assert tei_health.available_models == ["Qwen/Qwen3-Embedding-0.6B"]

    info = await tei.get_model_info("Qwen/Qwen3-Embedding-0.6B")
    assert info.capabilities.embeddings is True
    assert info.context_window == 32768

    tei_emb = await tei.embed(
        EmbeddingRequest(
            model="Qwen/Qwen3-Embedding-0.6B",
            input=["H200 NVLink topology", "pgvector cosine"],
            dimensions=1024,
        )
    )
    assert len(tei_emb.data) == 2
    assert tei_emb.dimensions == 1024

    with pytest.raises(InvalidInferenceRequestError):
        await tei.embed(
            EmbeddingRequest(model="Qwen/Qwen3-Embedding-0.6B", input="bad-dim", dimensions=1024)
        )

    with pytest.raises(CapabilityMismatchError):
        await tei.chat(
            GenerationRequest(model="m", messages=[ChatMessage(role="user", content="hi")])
        )

    # RerankAdapter: supports both CrossEncoder dict and TEI fallback
    def rerank_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"model_id": "BAAI/bge-reranker-v2-m3"})
        if request.url.path == "/rerank":
            body = json.loads(request.content.decode("utf-8"))
            if "documents" in body and body.get("query") == "use-tei-fallback":
                return httpx.Response(422, json={"detail": "expected texts"})
            if "texts" in body:
                return httpx.Response(
                    200,
                    json=[
                        {"index": 1, "score": 0.94, "text": body["texts"][1]},
                        {"index": 0, "score": 0.12, "text": body["texts"][0]},
                    ],
                )
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "results": [
                        {"index": 1, "relevance_score": 0.91},
                        {"index": 0, "relevance_score": 0.22},
                    ],
                    "usage": {"prompt_tokens": 20, "total_tokens": 20},
                },
            )
        return httpx.Response(404)

    reranker = RerankAdapter(
        "http://rag-reranker:8081",
        client=httpx.AsyncClient(
            base_url="http://rag-reranker:8081",
            transport=httpx.MockTransport(rerank_handler),
        ),
    )
    assert reranker.get_capabilities().supports_reranking is True
    r_health = await reranker.health_check()
    assert r_health.healthy is True
    assert r_health.available_models == ["BAAI/bge-reranker-v2-m3"]

    rr1 = await reranker.rerank(
        RerankRequest(
            model="BAAI/bge-reranker-v2-m3",
            query="pgvector",
            documents=["pasta recipe", "pgvector HNSW cosine index"],
            top_n=1,
        )
    )
    assert len(rr1.results) == 1
    assert rr1.results[0].index == 1
    assert rr1.results[0].relevance_score == pytest.approx(0.91)
    assert rr1.results[0].document == "pgvector HNSW cosine index"
    assert rr1.usage.total_tokens == 20

    rr2 = await reranker.rerank(
        RerankRequest(
            model="BAAI/bge-reranker-v2-m3",
            query="use-tei-fallback",
            documents=["doc zero", "doc one"],
        )
    )
    assert [r.index for r in rr2.results] == [1, 0]
    assert rr2.results[0].relevance_score == pytest.approx(0.94)


def _build_wave1_app(
    tmp_path: Path,
    *,
    vllm_chat_capture: list[dict[str, Any]] | None = None,
    embed_online: bool = True,
    rerank_online: bool = True,
    wrong_embed_dim: int | None = None,
) -> TestClient:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "wave1_rag_vision.db"
    settings = Settings(
        environment="test",
        dev_model_profile="dev-minimal",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        rate_limit_default_rpm=500,
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="http://127.0.0.1:11434",
        vllm_api_key="test-vllm-secret-key",
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-w1-004",
        admin_bootstrap_token="unit-test-bootstrap-token-minimum-32-chars",
        laya_enabled=False,
    )
    app = create_app(settings)
    app.include_router(embeddings_router)

    def tei_handler(request: httpx.Request) -> httpx.Response:
        if not embed_online:
            raise httpx.ConnectError("TEI offline", request=request)
        if request.url.path == "/health":
            return httpx.Response(200)
        if request.url.path == "/info":
            return httpx.Response(
                200,
                json={"model_id": "Qwen/Qwen3-Embedding-0.6B", "max_input_length": 32768},
            )
        if request.url.path == "/embed":
            body = json.loads(request.content.decode("utf-8"))
            raw_in = body["inputs"]
            items = raw_in if isinstance(raw_in, list) else [raw_in]
            dim = wrong_embed_dim or RAG_VECTOR_DIMENSIONS
            return httpx.Response(200, json=[_make_text_vec(t, dim=dim) for t in items])
        return httpx.Response(404)

    def rerank_handler(request: httpx.Request) -> httpx.Response:
        if not rerank_online:
            raise httpx.ConnectError("Rerank offline", request=request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"model_id": "BAAI/bge-reranker-v2-m3"})
        if request.url.path == "/info":
            return httpx.Response(200, json={"model_id": "BAAI/bge-reranker-v2-m3"})
        if request.url.path == "/rerank":
            body = json.loads(request.content.decode("utf-8"))
            docs = body.get("documents") or body.get("texts") or []
            query_words = set(body["query"].lower().split())
            scored = []
            for idx, doc in enumerate(docs):
                overlap = sum(1 for w in query_words if w in doc.lower())
                score = float(overlap) + 0.01 * (len(docs) - idx)
                scored.append({"index": idx, "relevance_score": score})
            scored.sort(key=lambda x: x["relevance_score"], reverse=True)
            return httpx.Response(
                200,
                json={
                    "model": "BAAI/bge-reranker-v2-m3",
                    "results": scored,
                    "usage": {"prompt_tokens": 16, "total_tokens": 16},
                },
            )
        return httpx.Response(404)

    def vllm_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200)
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "Qwen/Qwen3.6-35B-A3B-FP8", "max_model_len": 262144},
                    ]
                },
            )
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            if vllm_chat_capture is not None:
                vllm_chat_capture.append(body)
            if body.get("stream"):
                c1 = {
                    "id": "vlm-stream",
                    "choices": [
                        {"index": 0, "delta": {"content": "Streamed "}, "finish_reason": None}
                    ],
                }
                c2 = {
                    "id": "vlm-stream",
                    "choices": [
                        {"index": 0, "delta": {"content": "VLM OK"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 40, "completion_tokens": 3, "total_tokens": 43},
                }
                sse = f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, text=sse)
            return httpx.Response(
                200,
                json={
                    "id": "vlm-chat-1",
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "Detected PNG and JPEG attachments cleanly.",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 55, "completion_tokens": 7, "total_tokens": 62},
                },
            )
        return httpx.Response(404)

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:0.5b", "details": {}}]})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:0.5b"}]})
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "capabilities": ["completion"],
                    "details": {"quantization_level": "Q4_K_M"},
                    "model_info": {"qwen2.context_length": 4096},
                },
            )
        if request.url.path == "/api/chat":
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": "Text-only reply"},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 5,
                    "eval_count": 3,
                },
            )
        return httpx.Response(404)

    app.state.adapter_manager.register(
        "tei",
        lambda ep: TEIAdapter(
            ep,
            expected_dimensions=None if wrong_embed_dim else RAG_VECTOR_DIMENSIONS,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(tei_handler)),
        ),
    )
    app.state.adapter_manager.register(
        "sentence-transformers",
        lambda ep: RerankAdapter(
            ep,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(rerank_handler)),
        ),
    )
    app.state.adapter_manager.register(
        "vllm",
        lambda ep: VLLMAdapter(
            ep,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(vllm_handler)),
        ),
    )
    app.state.adapter_manager.register(
        "ollama",
        lambda ep: OllamaAdapter(
            ep,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(ollama_handler)),
        ),
    )

    async def _init() -> None:
        async with app.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with app.state.session_factory() as db:
            await app.state.model_registry.seed_from_active_profile(db)
            db.add_all(
                [
                    ModelRecordORM(
                        id="qwen3-embedding-0-6b",
                        name="Qwen3 Embedding 0.6B",
                        description="1024-d TEI embeddings",
                        provider="tei",
                        runtime="tei",
                        runtime_model_id="Qwen/Qwen3-Embedding-0.6B",
                        endpoint="http://rag-embed:8080",
                        modalities={"input": ["text"], "output": ["embedding"]},
                        capabilities=["embedding"],
                        estimated_size_gb=1.21,
                        estimated_vram_gb=3.5,
                        quantization="BF16",
                        gpu_assignment={
                            "device_ids": [0],
                            "tensor_parallel_size": 1,
                            "nvlink_required": False,
                            "max_vram_gb": 8.0,
                        },
                        residency_policy="always_resident",
                        status="available",
                        enabled=True,
                        runtime_available=embed_online,
                        is_active=embed_online,
                        health_status="healthy" if embed_online else "unavailable",
                        priority=90,
                        context_window=32768,
                        max_concurrency=32,
                        download_status="downloaded",
                        validation_status="validated",
                        availability_status="available",
                    ),
                    ModelRecordORM(
                        id="bge-reranker-v2-m3",
                        name="BGE Reranker v2 m3",
                        description="Dedicated RAG reranker",
                        provider="sentence-transformers",
                        runtime="sentence-transformers",
                        runtime_model_id="BAAI/bge-reranker-v2-m3",
                        endpoint="http://rag-reranker:8081",
                        modalities={"input": ["text"], "output": ["rerank"]},
                        capabilities=["rerank"],
                        estimated_size_gb=2.2,
                        estimated_vram_gb=4.0,
                        quantization="BF16",
                        gpu_assignment={
                            "device_ids": [0],
                            "tensor_parallel_size": 1,
                            "nvlink_required": False,
                            "max_vram_gb": 8.0,
                        },
                        residency_policy="always_resident",
                        status="available",
                        enabled=True,
                        runtime_available=rerank_online,
                        is_active=rerank_online,
                        health_status="healthy" if rerank_online else "unavailable",
                        priority=85,
                        context_window=8192,
                        max_concurrency=8,
                        download_status="downloaded",
                        validation_status="validated",
                        availability_status="available",
                    ),
                    ModelRecordORM(
                        id="qwen3-6-35b-a3b-fp8",
                        name="Qwen3.6 35B-A3B FP8",
                        description="Multimodal VLM via vLLM",
                        provider="vllm",
                        runtime="vllm",
                        runtime_model_id="Qwen/Qwen3.6-35B-A3B-FP8",
                        endpoint="http://vllm-prime:8000",
                        modalities={"input": ["text", "image"], "output": ["text"]},
                        capabilities=["text", "chat", "streaming", "vision", "ocr"],
                        estimated_size_gb=37.49,
                        estimated_vram_gb=7.5,
                        quantization="FP8",
                        gpu_assignment={
                            "device_ids": [0],
                            "tensor_parallel_size": 1,
                            "nvlink_required": False,
                            "max_vram_gb": 8.0,
                        },
                        residency_policy="always_resident",
                        status="available",
                        enabled=True,
                        runtime_available=True,
                        is_active=True,
                        health_status="healthy",
                        priority=95,
                        context_window=262144,
                        max_concurrency=12,
                        download_status="downloaded",
                        validation_status="validated",
                        availability_status="available",
                    ),
                ]
            )
            await db.commit()
            await app.state.model_registry.check_health(db)
            await db.commit()

    asyncio.run(_init())
    return TestClient(app)


def test_chunking_deterministic_and_bounds() -> None:
    text = ("Alpha paragraph about H200 NVLink VRAM. " * 25).strip()
    c1 = chunk_text(text, chunk_size=180, chunk_overlap=30)
    c2 = chunk_text(text, chunk_size=180, chunk_overlap=30)
    assert c1 == c2
    assert len(c1) > 2
    assert [c.chunk_index for c in c1] == list(range(len(c1)))
    assert all(len(c.content) <= 180 for c in c1)
    assert all(c.token_count >= 1 for c in c1)

    with pytest.raises(InvalidInferenceRequestError):
        chunk_text("abc", chunk_size=100, chunk_overlap=100)


def test_rag_api_embeddings_ingest_isolation_retrieve_and_rerank(tmp_path: Path) -> None:
    with _build_wave1_app(tmp_path) as client:
        # Unauthenticated rejected
        assert (
            client.post("/api/v1/embeddings", json={"input": "hello"}).status_code == 401
        )

        u_a = client.post(
            "/api/v1/auth/register",
            json={"email": "rag-a@example.com", "password": "StrongPassword123!"},
        ).json()
        u_b = client.post(
            "/api/v1/auth/register",
            json={"email": "rag-b@example.com", "password": "StrongPassword123!"},
        ).json()
        h_a = {"Authorization": f"Bearer {u_a['access_token']}"}
        h_b = {"Authorization": f"Bearer {u_b['access_token']}"}
        user_a_id = uuid.UUID(u_a["user_id"])

        # 1. /api/v1/embeddings
        emb_res = client.post(
            "/api/v1/embeddings",
            headers={**h_a, "Idempotency-Key": "emb-key-1"},
            json={
                "model": "qwen3-embedding-0-6b",
                "input": ["H200 VRAM layout", "pgvector HNSW index"],
                "dimensions": 1024,
            },
        )
        assert emb_res.status_code == 200, emb_res.text
        emb_body = emb_res.json()
        assert emb_body["model_id"] == "qwen3-embedding-0-6b"
        assert emb_body["runtime"] == "tei"
        assert emb_body["dimensions"] == 1024
        assert len(emb_body["data"]) == 2
        assert len(emb_body["data"][0]["embedding"]) == 1024
        emb_exec_id = uuid.UUID(emb_body["execution_id"])

        # 2. Upload text docs for User A & User B
        doc_a1 = client.post(
            "/api/v1/files",
            headers=h_a,
            files={
                "file": (
                    "architecture.md",
                    (
                        "# NIRA H200 Architecture\n\n"
                        + ("GPU 0 hosts Qwen3.6 FP8 and TEI embeddings with NVLink VRAM. " * 20)
                        + "\n\n## Storage\n"
                        + ("PostgreSQL uses pgvector HNSW cosine distance for RAG retrieval. " * 20)
                    ).encode("utf-8"),
                    "text/markdown",
                )
            },
        ).json()
        doc_b1 = client.post(
            "/api/v1/files",
            headers=h_b,
            files={
                "file": (
                    "secret_b.txt",
                    b"User B confidential pgvector RAG notes and cooking pasta recipe.",
                    "text/plain",
                )
            },
        ).json()

        # 3. Cross-user ingest returns 404 anti-enumeration
        cross_ingest = client.post(
            "/api/v1/rag/ingest",
            headers=h_b,
            json={"file_id": doc_a1["id"]},
        )
        assert cross_ingest.status_code == 404

        # 4. Ingest User A's document (and re-ingest replaces chunks cleanly)
        ingest1 = client.post(
            "/api/v1/rag/ingest",
            headers=h_a,
            json={
                "file_id": doc_a1["id"],
                "model_id": "qwen3-embedding-0-6b",
                "chunk_size": 300,
                "chunk_overlap": 60,
            },
        )
        assert ingest1.status_code == 200, ingest1.text
        ing1_body = ingest1.json()
        assert ing1_body["chunks_created"] >= 3
        assert ing1_body["dimensions"] == 1024

        ingest2 = client.post(
            "/api/v1/rag/ingest",
            headers=h_a,
            json={
                "file_id": doc_a1["id"],
                "model_id": "qwen3-embedding-0-6b",
                "chunk_size": 300,
                "chunk_overlap": 60,
            },
        )
        assert ingest2.status_code == 200

        # Ingest User B's document too
        ingest_b = client.post(
            "/api/v1/rag/ingest",
            headers=h_b,
            json={"file_id": doc_b1["id"], "model_id": "qwen3-embedding-0-6b"},
        )
        assert ingest_b.status_code == 200

        async def _verify_db_chunks_and_metering() -> None:
            async with client.app.state.session_factory() as db:
                chunks_a = (
                    await db.scalars(
                        select(DocumentChunk).where(
                            DocumentChunk.file_id == uuid.UUID(doc_a1["id"])
                        )
                    )
                ).all()
                assert len(chunks_a) == ing1_body["chunks_created"]
                assert all(c.user_id == user_a_id for c in chunks_a)
                assert all(len(c.embedding) == 1024 for c in chunks_a)
                assert all(c.chunk_metadata.get("token_count", 0) > 0 for c in chunks_a)

                emb_usage = await db.scalar(
                    select(OperationUsageRecord).where(
                        OperationUsageRecord.execution_id == emb_exec_id
                    )
                )
                assert emb_usage is not None
                assert emb_usage.conversation_id is None
                assert emb_usage.operation_type == "embedding"
                assert emb_usage.engine_id == "rag_embedding_tei"

        asyncio.run(_verify_db_chunks_and_metering())

        # 5. Retrieve without rerank + with rerank (strict user isolation)
        ret_no_rerank = client.post(
            "/api/v1/rag/retrieve",
            headers=h_a,
            json={
                "query": "pgvector HNSW cosine",
                "top_k": 3,
                "rerank": False,
            },
        )
        assert ret_no_rerank.status_code == 200, ret_no_rerank.text
        ret1 = ret_no_rerank.json()
        assert len(ret1["results"]) == 3
        assert all(r["file_id"] == doc_a1["id"] for r in ret1["results"])
        assert all("confidential" not in r["content"].lower() for r in ret1["results"])

        ret_rerank = client.post(
            "/api/v1/rag/retrieve",
            headers=h_a,
            json={
                "query": "pgvector HNSW cosine retrieval",
                "top_k": 2,
                "rerank": True,
                "rerank_model_id": "bge-reranker-v2-m3",
            },
        )
        assert ret_rerank.status_code == 200, ret_rerank.text
        ret2 = ret_rerank.json()
        assert ret2["reranked"] is True
        assert ret2["rerank_model_id"] == "bge-reranker-v2-m3"
        assert ret2["rerank_execution_id"] is not None
        assert ret2["rerank_execution_id"] != ret2["execution_id"]
        assert len(ret2["results"]) == 2
        assert all(r["rerank_score"] is not None for r in ret2["results"])

        # Cross-user retrieve with User A's file_id -> 404
        cross_ret = client.post(
            "/api/v1/rag/retrieve",
            headers=h_b,
            json={"query": "H200", "file_ids": [doc_a1["id"]]},
        )
        assert cross_ret.status_code == 404

        # Metering recorded distinct execution_ids for embed and rerank
        async def _verify_rerank_metering() -> None:
            async with client.app.state.session_factory() as db:
                rr_exec = uuid.UUID(ret2["rerank_execution_id"])
                rr_usage = await db.scalar(
                    select(OperationUsageRecord).where(
                        OperationUsageRecord.execution_id == rr_exec
                    )
                )
                assert rr_usage is not None
                assert rr_usage.conversation_id is None
                assert rr_usage.operation_type == "rerank"
                assert rr_usage.engine_id == "rag_reranker"
                assert rr_usage.media_usage.get("documents_ranked", 0) >= 2

        asyncio.run(_verify_rerank_metering())


def test_rag_1024_dimension_enforcement_and_offline_503(tmp_path: Path) -> None:
    # Wrong dimension returned by TEI -> 422 on ingest
    with _build_wave1_app(tmp_path / "bad_dim", wrong_embed_dim=512) as client:
        u1 = client.post(
            "/api/v1/auth/register",
            json={"email": "dim@example.com", "password": "StrongPassword123!"},
        ).json()
        headers = {"Authorization": f"Bearer {u1['access_token']}"}
        doc = client.post(
            "/api/v1/files",
            headers=headers,
            files={"file": ("notes.txt", b"Testing 1024 dimension check.", "text/plain")},
        ).json()
        bad_ingest = client.post(
            "/api/v1/rag/ingest",
            headers=headers,
            json={"file_id": doc["id"], "model_id": "qwen3-embedding-0-6b"},
        )
        assert bad_ingest.status_code == 422

    # Offline embedding runtime -> 503
    with _build_wave1_app(tmp_path / "offline_emb", embed_online=False) as client:
        u1 = client.post(
            "/api/v1/auth/register",
            json={"email": "off@example.com", "password": "StrongPassword123!"},
        ).json()
        headers = {"Authorization": f"Bearer {u1['access_token']}"}
        resp = client.post(
            "/api/v1/embeddings",
            headers=headers,
            json={"model": "qwen3-embedding-0-6b", "input": "hello"},
        )
        assert resp.status_code == 503

    # Offline reranker with rerank=True -> 503
    with _build_wave1_app(tmp_path / "offline_rerank", rerank_online=False) as client:
        u1 = client.post(
            "/api/v1/auth/register",
            json={"email": "offrr@example.com", "password": "StrongPassword123!"},
        ).json()
        headers = {"Authorization": f"Bearer {u1['access_token']}"}
        doc = client.post(
            "/api/v1/files",
            headers=headers,
            files={"file": ("doc.txt", b"H200 resident deployment.", "text/plain")},
        ).json()
        ing = client.post(
            "/api/v1/rag/ingest",
            headers=headers,
            json={"file_id": doc["id"], "model_id": "qwen3-embedding-0-6b"},
        )
        assert ing.status_code == 200
        rr_off = client.post(
            "/api/v1/rag/retrieve",
            headers=headers,
            json={"query": "H200", "rerank": True, "rerank_model_id": "bge-reranker-v2-m3"},
        )
        assert rr_off.status_code == 503


def test_qwen_vision_pipeline_real_bytes_metering_and_guards(tmp_path: Path) -> None:
    captured_vllm: list[dict[str, Any]] = []
    with _build_wave1_app(tmp_path, vllm_chat_capture=captured_vllm) as client:
        u1 = client.post(
            "/api/v1/auth/register",
            json={"email": "vlm-u1@example.com", "password": "StrongPassword123!"},
        ).json()
        u2 = client.post(
            "/api/v1/auth/register",
            json={"email": "vlm-u2@example.com", "password": "StrongPassword123!"},
        ).json()
        h1 = {"Authorization": f"Bearer {u1['access_token']}"}
        h2 = {"Authorization": f"Bearer {u2['access_token']}"}

        conv = client.post(
            "/api/v1/conversations",
            headers=h1,
            json={"title": "Qwen3.6 Vision Test"},
        ).json()
        conv_id = conv["id"]

        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR-real-png-bytes"
        jpg_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF-real-jpeg-bytes"
        expected_png_uri = (
            f"data:image/png;base64,{base64.b64encode(png_bytes).decode('ascii')}"
        )
        expected_jpg_uri = (
            f"data:image/jpeg;base64,{base64.b64encode(jpg_bytes).decode('ascii')}"
        )

        f_png = client.post(
            "/api/v1/files",
            headers=h1,
            data={"conversation_id": conv_id},
            files={"file": ("diagram.png", png_bytes, "image/png")},
        ).json()
        f_jpg = client.post(
            "/api/v1/files",
            headers=h1,
            data={"conversation_id": conv_id},
            files={"file": ("photo.jpg", jpg_bytes, "image/jpeg")},
        ).json()

        # 1. Text-only model rejects image artifact attachment with 422
        text_only_res = client.post(
            "/api/v1/chat/completions",
            headers=h1,
            json={
                "model": "nira-general",
                "conversation_id": conv_id,
                "artifact_ids": [f_png["id"]],
                "messages": [{"role": "user", "content": "What is in this image?"}],
            },
        )
        assert text_only_res.status_code == 422

        # 2. Cross-user image artifact_ids -> 404 anti-enumeration
        cross_res = client.post(
            "/api/v1/chat/completions",
            headers=h2,
            json={
                "model": "qwen3-6-35b-a3b-fp8",
                "artifact_ids": [f_png["id"]],
                "messages": [{"role": "user", "content": "Steal image"}],
            },
        )
        assert cross_res.status_code == 404

        # 3. Vision chat completion with both PNG and JPEG attachments
        vlm_res = client.post(
            "/api/v1/chat/completions",
            headers=h1,
            json={
                "model": "qwen3-6-35b-a3b-fp8",
                "conversation_id": conv_id,
                "artifact_ids": [f_png["id"], f_jpg["id"]],
                "messages": [{"role": "user", "content": "Compare both images."}],
            },
        )
        assert vlm_res.status_code == 200, vlm_res.text
        vlm_body = vlm_res.json()
        exec_id = uuid.UUID(vlm_body["nira"]["execution_id"])
        assert vlm_body["nira"]["context_meta"]["attached_image_count"] == 2

        # Verify VLLMAdapter received real base64 data URI blocks
        assert len(captured_vllm) == 1
        user_msg = captured_vllm[0]["messages"][-1]
        assert user_msg["role"] == "user"
        assert user_msg["content"] == [
            {"type": "text", "text": "Compare both images."},
            {"type": "image_url", "image_url": {"url": expected_png_uri}},
            {"type": "image_url", "image_url": {"url": expected_jpg_uri}},
        ]

        # 4. Streaming vision request also meters images_processed_count
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            headers=h1,
            json={
                "model": "qwen3-6-35b-a3b-fp8",
                "conversation_id": conv_id,
                "artifact_ids": [f_png["id"]],
                "messages": [{"role": "user", "content": "Stream analysis of diagram"}],
            },
        ) as stream_resp:
            assert stream_resp.status_code == 200
            raw_sse = "".join(stream_resp.iter_text())
            assert "Streamed " in raw_sse
            assert "VLM OK" in raw_sse

        # 5. Follow-up vision turn without re-passing artifact_ids loads persisted history images
        followup_res = client.post(
            "/api/v1/chat/completions",
            headers=h1,
            json={
                "model": "qwen3-6-35b-a3b-fp8",
                "conversation_id": conv_id,
                "use_server_context": True,
                "messages": [{"role": "user", "content": "Summarize prior visual details"}],
            },
        )
        assert followup_res.status_code == 200, followup_res.text
        assert followup_res.json()["nira"]["context_meta"]["attached_image_count"] >= 2

        # 6. Verify stored DB messages do NOT contain base64 blobs & metering recorded images
        async def _verify_vision_db_and_metering() -> None:
            async with client.app.state.session_factory() as db:
                usage = await db.scalar(
                    select(OperationUsageRecord).where(
                        OperationUsageRecord.execution_id == exec_id
                    )
                )
                assert usage is not None
                assert usage.operation_type == "vision_analysis"
                assert usage.engine_id == "vlm_vllm"
                assert usage.media_usage.get("images_processed_count") == 2

                stored_msgs = (
                    await db.scalars(
                        select(Message).where(Message.conversation_id == uuid.UUID(conv_id))
                    )
                ).all()
                assert stored_msgs
                assert all("data:image/" not in m.content for m in stored_msgs)

                # Oversized image guard -> 422
                ctx_mgr = client.app.state.context_manager
                with pytest.raises(InvalidInferenceRequestError):
                    await ctx_mgr.build_context_package(
                        db,
                        user_id=uuid.UUID(u1["user_id"]),
                        conversation_id=uuid.UUID(conv_id),
                        incoming_messages=[ChatMessage(role="user", content="check size")],
                        explicit_artifact_ids=[uuid.UUID(f_png["id"])],
                        max_image_bytes=8,
                    )

                # Missing object store bytes -> 404
                f_rec = await client.app.state.artifact_manager.get_owned_file(
                    db, uuid.UUID(u1["user_id"]), uuid.UUID(f_png["id"])
                )
                await client.app.state.object_store.delete(f_rec.storage_key)

        asyncio.run(_verify_vision_db_and_metering())

        missing_bytes_res = client.post(
            "/api/v1/chat/completions",
            headers=h1,
            json={
                "model": "qwen3-6-35b-a3b-fp8",
                "artifact_ids": [f_png["id"]],
                "messages": [{"role": "user", "content": "Read deleted blob"}],
            },
        )
        assert missing_bytes_res.status_code == 404

        # 7. Inline oversized base64 image rejected with 422
        huge_b64 = "A" * (((DEFAULT_MAX_IMAGE_BYTES + 1024) * 4) // 3)
        oversize_inline = client.post(
            "/api/v1/chat/completions",
            headers=h1,
            json={
                "model": "qwen3-6-35b-a3b-fp8",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Too big"},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{huge_b64}"},
                            },
                        ],
                    }
                ],
            },
        )
        assert oversize_inline.status_code == 422


def test_rag_service_direct_rejects_binary_files(tmp_path: Path) -> None:
    with _build_wave1_app(tmp_path) as client:
        async def _run() -> None:
            async with client.app.state.session_factory() as db:
                from app.storage.models import User

                uid = uuid.uuid4()
                db.add(User(id=uid, email="bin@example.com", password_hash="x"))
                await db.flush()
                rec = await client.app.state.artifact_manager.upload_file(
                    db,
                    user_id=uid,
                    filename="blob.bin",
                    mime_type="application/octet-stream",
                    data=b"\x00\x01\x02\x03binary",
                )
                await db.commit()
                rag = RagService(
                    registry=client.app.state.model_registry,
                    adapter_manager=client.app.state.adapter_manager,
                    artifact_manager=client.app.state.artifact_manager,
                    metering_service=client.app.state.metering_service,
                    settings=client.app.state.settings,
                )
                actor = AuthActor(
                    user_id=uid,
                    email="bin@example.com",
                    role="user",
                    auth_type="jwt",
                    api_key_id=None,
                    scopes=["*"],
                    rate_limit_rpm=120,
                )
                with pytest.raises(InvalidInferenceRequestError):
                    await rag.ingest_file(db, actor=actor, file_id=rec.id)

        asyncio.run(_run())
