import io
import logging
import math
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pgvector.sqlalchemy import Vector
from pydantic import BaseModel, Field
from sqlalchemy import Float, bindparam, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.core.context.artifacts import ArtifactManager
from app.core.metering.schemas import (
    CorrelationContext,
    MediaAndToolUsage,
    OperationMeteringEvent,
    TokenUsageDetail,
)
from app.core.metering.service import OperationMeteringService, resolve_engine_id
from app.core.registry.service import ModelRegistryService
from app.gateway.auth.dependencies import AuthActor
from app.inference.errors import (
    CapabilityMismatchError,
    InvalidInferenceRequestError,
    ModelNotFoundError,
    RuntimeUnavailableError,
)
from app.inference.factory import AdapterManager
from app.inference.rerank_adapter import RerankAdapter
from app.inference.schemas import (
    EmbeddingRequest,
    EmbeddingResponse,
    RerankRequest,
    RerankResponse,
)
from app.inference.tei_adapter import TEIAdapter
from app.observability.audit import write_audit_log
from app.observability.logging import request_id_ctx
from app.observability.schemas import MetricProvenance
from app.storage.models import DocumentChunk, FileRecord, ModelRecordORM

logger = logging.getLogger("nira.rag")

RAG_VECTOR_DIMENSIONS = 1024

_TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".rst",
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".xml",
    ".html",
    ".htm",
    ".svg",
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".java",
    ".go",
    ".rs",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".cs",
    ".rb",
    ".php",
    ".sql",
    ".sh",
    ".bash",
    ".ps1",
    ".css",
    ".scss",
    ".env",
    ".log",
}

_TEXT_MIME_PREFIXES = ("text/",)
_TEXT_MIME_EXACT = {
    "application/json",
    "application/ld+json",
    "application/xml",
    "application/xhtml+xml",
    "application/javascript",
    "application/x-javascript",
    "application/typescript",
    "application/x-yaml",
    "application/yaml",
    "application/x-sh",
    "application/sql",
    "application/markdown",
}


@dataclass(frozen=True)
class ChunkSlice:
    chunk_index: int
    content: str
    token_count: int
    char_start: int
    char_end: int


class EmbeddingExecutionResult(BaseModel):
    execution_id: uuid.UUID
    request_id: str
    model_id: str
    runtime: str
    runtime_model_id: str
    response: EmbeddingResponse
    external_operation_id: str | None = None


class RagIngestResult(BaseModel):
    execution_id: uuid.UUID
    request_id: str
    file_id: uuid.UUID
    filename: str
    model_id: str
    runtime: str
    chunks_created: int
    total_tokens: int
    dimensions: int = RAG_VECTOR_DIMENSIONS
    measurement_quality: MetricProvenance = "unavailable"
    external_operation_id: str | None = None


class RagRetrievedChunk(BaseModel):
    chunk_id: uuid.UUID
    file_id: uuid.UUID
    filename: str | None = None
    chunk_index: int
    content: str
    token_count: int = 0
    score: float
    rerank_score: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RagRetrieveResult(BaseModel):
    execution_id: uuid.UUID
    rerank_execution_id: uuid.UUID | None = None
    request_id: str
    query: str
    embedding_model_id: str
    rerank_model_id: str | None = None
    reranked: bool = False
    total_candidates: int = 0
    results: list[RagRetrievedChunk] = Field(default_factory=list)
    measurement_quality: MetricProvenance = "unavailable"


def estimate_token_count(text: str) -> int:
    clean = text.strip()
    if not clean:
        return 0
    return max(1, (len(clean) + 3) // 4)


def extract_text_from_bytes(
    *,
    filename: str,
    mime_type: str,
    data: bytes,
) -> str:
    """Extract UTF-8 text from text/markdown/json/code/PDF files cleanly."""
    if not data:
        raise InvalidInferenceRequestError("File is empty and contains no extractable text")

    clean_mime = (mime_type or "").split(";", 1)[0].strip().lower()
    ext = Path(filename or "").suffix.lower()

    if clean_mime == "application/pdf" or ext == ".pdf":
        try:
            import pypdf  # type: ignore[import-not-found]
        except ImportError as exc:
            raise InvalidInferenceRequestError(
                "PDF text extraction requires 'pypdf', which is not installed in this environment"
            ) from exc
        try:
            reader = pypdf.PdfReader(io.BytesIO(data))
            pages = [page.extract_text() or "" for page in reader.pages]
            extracted = "\n\n".join(p.strip() for p in pages if p.strip()).strip()
        except Exception as exc:
            raise InvalidInferenceRequestError(f"Failed extracting text from PDF: {exc}") from exc
        if not extracted:
            raise InvalidInferenceRequestError("PDF contains no extractable text")
        return extracted

    is_supported_text = (
        clean_mime.startswith(_TEXT_MIME_PREFIXES)
        or clean_mime in _TEXT_MIME_EXACT
        or ext in _TEXT_EXTENSIONS
    )
    if not is_supported_text and (
        clean_mime.startswith("image/")
        or clean_mime.startswith("video/")
        or clean_mime.startswith("audio/")
    ):
        raise InvalidInferenceRequestError(
            f"Unsupported binary modality '{clean_mime}' for RAG text ingestion"
        )

    if b"\x00" in data[:4096]:
        raise InvalidInferenceRequestError(
            f"File '{filename}' appears to be binary and cannot be ingested as text"
        )

    if not is_supported_text:
        # Attempt strict UTF-8 validation only for generic/unknown text-like uploads
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InvalidInferenceRequestError(
                f"Unsupported non-text file '{filename}' ({clean_mime or 'unknown'})"
            ) from exc
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("latin-1")

    cleaned = text.strip()
    if not cleaned:
        raise InvalidInferenceRequestError("File contains no extractable text")
    return cleaned


def chunk_text(
    text: str,
    *,
    chunk_size: int = 800,
    chunk_overlap: int = 120,
) -> list[ChunkSlice]:
    """Deterministically split text into overlapping character-bounded chunks."""
    if chunk_size < 16:
        raise InvalidInferenceRequestError("chunk_size must be at least 16")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise InvalidInferenceRequestError(
            "chunk_overlap must be >= 0 and strictly less than chunk_size"
        )

    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise InvalidInferenceRequestError("Cannot chunk empty text")

    length = len(normalized)
    if length <= chunk_size:
        return [
            ChunkSlice(
                chunk_index=0,
                content=normalized,
                token_count=estimate_token_count(normalized),
                char_start=0,
                char_end=length,
            )
        ]

    slices: list[ChunkSlice] = []
    start = 0
    idx = 0
    min_step = max(1, chunk_size - chunk_overlap)

    while start < length:
        target_end = min(length, start + chunk_size)
        end = target_end

        if target_end < length:
            # Prefer a natural boundary in the second half of the chunk
            search_from = start + max(1, chunk_size // 2)
            window = normalized[search_from:target_end]
            for sep in ("\n\n", "\n", ". ", " "):
                pos = window.rfind(sep)
                if pos != -1:
                    candidate_end = search_from + pos + (1 if sep == ". " else 0)
                    if candidate_end > start:
                        end = candidate_end
                        break

        piece = normalized[start:end].strip()
        if piece:
            slices.append(
                ChunkSlice(
                    chunk_index=idx,
                    content=piece,
                    token_count=estimate_token_count(piece),
                    char_start=start,
                    char_end=end,
                )
            )
            idx += 1

        if end >= length:
            break

        next_start = max(start + 1, end - chunk_overlap)
        if next_start <= start:
            next_start = start + min_step
        start = next_start

    return slices


def validate_embedding_vector(
    vec: list[float],
    *,
    expected_dim: int = RAG_VECTOR_DIMENSIONS,
    index: int = 0,
) -> list[float]:
    if not isinstance(vec, list) or len(vec) != expected_dim:
        actual = len(vec) if isinstance(vec, list) else 0
        raise InvalidInferenceRequestError(
            f"Embedding vector at index {index} has dimension {actual}; expected {expected_dim}"
        )
    out: list[float] = []
    for val in vec:
        fval = float(val)
        if not math.isfinite(fval):
            raise InvalidInferenceRequestError(
                f"Embedding vector at index {index} contains non-finite value"
            )
        out.append(fval)
    return out


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b, strict=True):
        fx = float(x)
        fy = float(y)
        dot += fx * fy
        norm_a += fx * fx
        norm_b += fy * fy
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    if denom <= 0.0:
        return 0.0
    return dot / denom


@dataclass
class _CandidateRow:
    chunk: DocumentChunk
    filename: str | None
    score: float
    rerank_score: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class RagService:
    """RAG ingestion, pgvector/SQLite retrieval, optional reranking, and metering."""

    def __init__(
        self,
        *,
        registry: ModelRegistryService,
        adapter_manager: AdapterManager,
        artifact_manager: ArtifactManager,
        metering_service: OperationMeteringService | None = None,
        settings: Settings | None = None,
        expected_dimensions: int = RAG_VECTOR_DIMENSIONS,
        embed_batch_size: int = 32,
    ) -> None:
        self.registry = registry
        self.adapter_manager = adapter_manager
        self.artifact_manager = artifact_manager
        self.metering_service = metering_service
        self.settings = settings
        self.expected_dimensions = expected_dimensions
        self.embed_batch_size = max(1, embed_batch_size)
        self._ensure_specialized_adapters()

    def _ensure_specialized_adapters(self) -> None:
        if not self.adapter_manager.supports_runtime("tei"):
            self.adapter_manager.register(
                "tei",
                lambda ep: TEIAdapter(
                    endpoint=ep,
                    expected_dimensions=self.expected_dimensions,
                ),
            )
        if not self.adapter_manager.supports_runtime("sentence-transformers"):
            self.adapter_manager.register(
                "sentence-transformers",
                lambda ep: RerankAdapter(endpoint=ep),
            )

    async def resolve_embedding_model(
        self,
        db: AsyncSession,
        *,
        requested_model: str | None,
    ) -> ModelRecordORM:
        req = (requested_model or "").strip()
        is_auto_alias = not req or req.lower() in ("nira-auto", "auto")
        target = req or "nira-embed"

        if not is_auto_alias:
            try:
                return await self.registry.resolve_model(
                    db,
                    requested_model=target,
                    required_capabilities=["embedding"],
                    required_input_modalities=["text"],
                )
            except ModelNotFoundError:
                if req.lower() != "nira-embed":
                    raise

        candidates = await self.registry.list_models(db, routable_only=True)
        for row in candidates:
            eligible, _ = self.registry.evaluate_eligibility(
                row,
                required_capabilities=["embedding"],
                required_input_modalities=["text"],
                usage_mode="auto",
            )
            if eligible:
                return row

        raise RuntimeUnavailableError(
            "No downloaded, validated, healthy, enabled embedding model is available"
        )

    async def resolve_rerank_model(
        self,
        db: AsyncSession,
        *,
        requested_model: str | None,
    ) -> ModelRecordORM:
        req = (requested_model or "").strip()
        if req and req.lower() not in ("nira-auto", "auto"):
            return await self.registry.resolve_model(
                db,
                requested_model=req,
                required_capabilities=["rerank"],
                required_input_modalities=["text"],
            )

        candidates = await self.registry.list_models(db, routable_only=True)
        for row in candidates:
            eligible, _ = self.registry.evaluate_eligibility(
                row,
                required_capabilities=["rerank"],
                required_input_modalities=["text"],
                usage_mode="auto",
            )
            if eligible:
                return row

        raise RuntimeUnavailableError(
            "No downloaded, validated, healthy, enabled reranker model is available"
        )

    async def _emit_metering(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        model_row: ModelRecordORM,
        execution_id: uuid.UUID,
        request_id: str,
        operation_type: str,
        status: str,
        measurement_quality: MetricProvenance,
        token_usage: TokenUsageDetail,
        media_usage: MediaAndToolUsage,
        latency_ms: float | None,
        artifact_ids: list[uuid.UUID] | None = None,
        idempotency_key: str | None = None,
        error: Exception | None = None,
    ) -> str | None:
        if self.metering_service is None:
            return None
        corr = CorrelationContext(
            user_id=actor.user_id,
            external_user_id=actor.external_user_id,
            conversation_id=None,
            message_id=None,
            request_id=request_id,
            execution_id=execution_id,
            model_id=model_row.id,
            engine_id=resolve_engine_id(model_row.runtime, model_row.modalities),
            artifact_ids=list(artifact_ids or []),
            api_key_id=actor.api_key_id,
            idempotency_key=idempotency_key,
            runtime=model_row.runtime,
            runtime_model_id=model_row.runtime_model_id,
        )
        event = OperationMeteringEvent(
            execution_id=execution_id,
            event_type="operation.completed" if status == "completed" else "operation.failed",
            correlation=corr,
            operation_type=operation_type,
            status=status,
            measurement_quality=measurement_quality,
            token_usage=token_usage,
            media_usage=media_usage,
            latency_ms=latency_ms,
            error_type=type(error).__name__ if error is not None else None,
            error_detail=str(error)[:500] if error is not None else None,
        )
        usage_row, _outbox = await self.metering_service.record_operation(
            db, event=event, dispatch_now=True
        )
        return usage_row.external_operation_id

    async def create_embeddings(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        model: str,
        inputs: str | list[str],
        dimensions: int | None = RAG_VECTOR_DIMENSIONS,
        idempotency_key: str | None = None,
        ip_address: str | None = None,
        enforce_expected_dim: bool = False,
    ) -> EmbeddingExecutionResult:
        self._ensure_specialized_adapters()
        exec_id = uuid.uuid4()
        req_id = request_id_ctx.get() or f"emb-{exec_id.hex[:12]}"
        model_row = await self.resolve_embedding_model(db, requested_model=model)
        adapter = self.adapter_manager.get_adapter(model_row.runtime, model_row.endpoint)
        if not adapter.get_capabilities().supports_embeddings:
            raise CapabilityMismatchError(
                f"Runtime '{model_row.runtime}' does not support embeddings",
                missing_capabilities=["embedding"],
            )

        emb_req = EmbeddingRequest(
            model=model_row.runtime_model_id,
            input=inputs,
            dimensions=dimensions,
        )
        start = time.perf_counter()
        try:
            emb_resp = await adapter.embed(emb_req)
            if enforce_expected_dim or dimensions is not None:
                expected_dim = dimensions if dimensions is not None else self.expected_dimensions
                for item in emb_resp.data:
                    validate_embedding_vector(
                        item.embedding, expected_dim=expected_dim, index=item.index
                    )
        except Exception as exc:
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            await self._emit_metering(
                db,
                actor=actor,
                model_row=model_row,
                execution_id=exec_id,
                request_id=req_id,
                operation_type="embedding",
                status="failed",
                measurement_quality="unavailable",
                token_usage=TokenUsageDetail(source="unavailable"),
                media_usage=MediaAndToolUsage(
                    chunks_count=len(emb_req.inputs),
                    input_characters=sum(len(t) for t in emb_req.inputs),
                    source="unavailable",
                ),
                latency_ms=elapsed,
                idempotency_key=idempotency_key,
                error=exc,
            )
            await write_audit_log(
                db,
                action="rag.embeddings",
                resource_type="model",
                resource_id=model_row.id,
                status="error",
                user_id=actor.user_id,
                api_key_id=actor.api_key_id,
                ip_address=ip_address,
                details={"execution_id": str(exec_id), "error": str(exc)},
            )
            await db.commit()
            raise

        latency = (
            emb_resp.latency_ms.value
            if emb_resp.latency_ms is not None and emb_resp.latency_ms.value is not None
            else round((time.perf_counter() - start) * 1000, 2)
        )
        tok_detail = TokenUsageDetail(
            prompt_tokens=emb_resp.usage.prompt_tokens,
            total_tokens=emb_resp.usage.total_tokens,
            source=emb_resp.usage.source,
        )
        media_detail = MediaAndToolUsage(
            chunks_count=len(emb_resp.data),
            input_characters=sum(len(t) for t in emb_req.inputs),
            source="measured",
        )
        ext_op_id = await self._emit_metering(
            db,
            actor=actor,
            model_row=model_row,
            execution_id=exec_id,
            request_id=req_id,
            operation_type="embedding",
            status="completed",
            measurement_quality=emb_resp.measurement_quality,
            token_usage=tok_detail,
            media_usage=media_detail,
            latency_ms=latency,
            idempotency_key=idempotency_key,
        )
        await write_audit_log(
            db,
            action="rag.embeddings",
            resource_type="model",
            resource_id=model_row.id,
            status="success",
            user_id=actor.user_id,
            api_key_id=actor.api_key_id,
            ip_address=ip_address,
            details={
                "execution_id": str(exec_id),
                "count": len(emb_resp.data),
                "dimensions": emb_resp.dimensions,
            },
        )
        await db.commit()
        return EmbeddingExecutionResult(
            execution_id=exec_id,
            request_id=req_id,
            model_id=model_row.id,
            runtime=model_row.runtime,
            runtime_model_id=model_row.runtime_model_id,
            response=emb_resp,
            external_operation_id=ext_op_id,
        )

    async def ingest_file(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        file_id: uuid.UUID,
        model_id: str | None = None,
        chunk_size: int = 800,
        chunk_overlap: int = 120,
        ip_address: str | None = None,
    ) -> RagIngestResult:
        self._ensure_specialized_adapters()
        file_row, raw_bytes = await self.artifact_manager.read_file_bytes(
            db, actor.user_id, file_id
        )
        extracted_text = extract_text_from_bytes(
            filename=file_row.original_filename,
            mime_type=file_row.mime_type,
            data=raw_bytes,
        )
        slices = chunk_text(
            extracted_text, chunk_size=chunk_size, chunk_overlap=chunk_overlap
        )

        exec_id = uuid.uuid4()
        req_id = request_id_ctx.get() or f"rag-ingest-{exec_id.hex[:12]}"
        model_row = await self.resolve_embedding_model(db, requested_model=model_id)
        adapter = self.adapter_manager.get_adapter(model_row.runtime, model_row.endpoint)
        if not adapter.get_capabilities().supports_embeddings:
            raise CapabilityMismatchError(
                f"Runtime '{model_row.runtime}' does not support embeddings",
                missing_capabilities=["embedding"],
            )

        all_vectors: list[list[float]] = []
        total_prompt_tokens = 0
        saw_measured_tokens = False
        start = time.perf_counter()

        try:
            for batch_start in range(0, len(slices), self.embed_batch_size):
                batch = slices[batch_start : batch_start + self.embed_batch_size]
                emb_req = EmbeddingRequest(
                    model=model_row.runtime_model_id,
                    input=[s.content for s in batch],
                    dimensions=self.expected_dimensions,
                )
                emb_resp = await adapter.embed(emb_req)
                if len(emb_resp.data) != len(batch):
                    raise RuntimeUnavailableError(
                        f"Embedding adapter returned {len(emb_resp.data)} "
                        f"vectors for {len(batch)} chunks"
                    )
                for idx, item in enumerate(emb_resp.data):
                    validated = validate_embedding_vector(
                        item.embedding,
                        expected_dim=self.expected_dimensions,
                        index=batch_start + idx,
                    )
                    all_vectors.append(validated)
                if emb_resp.usage.source == "measured" and emb_resp.usage.prompt_tokens is not None:
                    total_prompt_tokens += emb_resp.usage.prompt_tokens
                    saw_measured_tokens = True
        except Exception as exc:
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            await self._emit_metering(
                db,
                actor=actor,
                model_row=model_row,
                execution_id=exec_id,
                request_id=req_id,
                operation_type="embedding",
                status="failed",
                measurement_quality="unavailable",
                token_usage=TokenUsageDetail(source="unavailable"),
                media_usage=MediaAndToolUsage(
                    chunks_count=len(slices),
                    input_characters=len(extracted_text),
                    source="unavailable",
                ),
                latency_ms=elapsed,
                artifact_ids=[file_row.id],
                error=exc,
            )
            await db.commit()
            raise

        # Replace previous chunks for this file atomically within transaction
        await db.execute(
            delete(DocumentChunk).where(
                DocumentChunk.file_id == file_row.id,
                DocumentChunk.user_id == actor.user_id,
            )
        )
        for slice_obj, vec in zip(slices, all_vectors, strict=True):
            db.add(
                DocumentChunk(
                    file_id=file_row.id,
                    user_id=actor.user_id,
                    chunk_index=slice_obj.chunk_index,
                    content=slice_obj.content,
                    chunk_metadata={
                        "token_count": slice_obj.token_count,
                        "char_start": slice_obj.char_start,
                        "char_end": slice_obj.char_end,
                        "filename": file_row.original_filename,
                        "mime_type": file_row.mime_type,
                        "model_id": model_row.id,
                        "runtime": model_row.runtime,
                        "execution_id": str(exec_id),
                        "dimensions": self.expected_dimensions,
                    },
                    embedding=vec,
                )
            )
        await db.flush()

        elapsed = round((time.perf_counter() - start) * 1000, 2)
        total_chunk_tokens = sum(s.token_count for s in slices)
        meas_quality: MetricProvenance = "measured" if saw_measured_tokens else "estimated"
        tok_detail = TokenUsageDetail(
            prompt_tokens=total_prompt_tokens if saw_measured_tokens else total_chunk_tokens,
            total_tokens=total_prompt_tokens if saw_measured_tokens else total_chunk_tokens,
            source=meas_quality,
        )
        media_detail = MediaAndToolUsage(
            chunks_count=len(slices),
            input_characters=len(extracted_text),
            source="measured",
        )
        ext_op_id = await self._emit_metering(
            db,
            actor=actor,
            model_row=model_row,
            execution_id=exec_id,
            request_id=req_id,
            operation_type="embedding",
            status="completed",
            measurement_quality=meas_quality,
            token_usage=tok_detail,
            media_usage=media_detail,
            latency_ms=elapsed,
            artifact_ids=[file_row.id],
        )
        await write_audit_log(
            db,
            action="rag.ingest",
            resource_type="file",
            resource_id=str(file_row.id),
            status="success",
            user_id=actor.user_id,
            api_key_id=actor.api_key_id,
            ip_address=ip_address,
            details={
                "execution_id": str(exec_id),
                "model_id": model_row.id,
                "chunks_created": len(slices),
                "total_tokens": total_chunk_tokens,
            },
        )
        await db.commit()

        return RagIngestResult(
            execution_id=exec_id,
            request_id=req_id,
            file_id=file_row.id,
            filename=file_row.original_filename,
            model_id=model_row.id,
            runtime=model_row.runtime,
            chunks_created=len(slices),
            total_tokens=total_chunk_tokens,
            dimensions=self.expected_dimensions,
            measurement_quality=meas_quality,
            external_operation_id=ext_op_id,
        )

    async def _vector_search(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        query_vec: list[float],
        file_ids: list[uuid.UUID] | None,
        limit: int,
    ) -> list[_CandidateRow]:
        dialect = db.bind.dialect.name if db.bind is not None else "sqlite"

        if dialect == "postgresql":
            qvec_param = bindparam("qvec", value=query_vec, type_=Vector(self.expected_dimensions))
            distance_expr = DocumentChunk.embedding.op("<=>", return_type=Float)(qvec_param)
            stmt = (
                select(
                    DocumentChunk,
                    FileRecord.original_filename,
                    (1.0 - distance_expr).label("similarity"),
                )
                .join(FileRecord, DocumentChunk.file_id == FileRecord.id)
                .where(
                    DocumentChunk.user_id == user_id,
                    FileRecord.user_id == user_id,
                    FileRecord.deleted_at.is_(None),
                    DocumentChunk.embedding.is_not(None),
                )
            )
            if file_ids:
                stmt = stmt.where(DocumentChunk.file_id.in_(file_ids))
            stmt = stmt.order_by(distance_expr.asc()).limit(limit)
            rows = (await db.execute(stmt)).all()
            return [
                _CandidateRow(
                    chunk=chunk,
                    filename=fname,
                    score=float(sim or 0.0),
                    metadata=dict(chunk.chunk_metadata or {}),
                )
                for chunk, fname, sim in rows
            ]

        # SQLite / generic fallback: strict user isolation + Python cosine similarity
        stmt = (
            select(DocumentChunk, FileRecord.original_filename)
            .join(FileRecord, DocumentChunk.file_id == FileRecord.id)
            .where(
                DocumentChunk.user_id == user_id,
                FileRecord.user_id == user_id,
                FileRecord.deleted_at.is_(None),
                DocumentChunk.embedding.is_not(None),
            )
        )
        if file_ids:
            stmt = stmt.where(DocumentChunk.file_id.in_(file_ids))
        rows = (await db.execute(stmt)).all()

        scored: list[_CandidateRow] = []
        for chunk, fname in rows:
            vec = chunk.embedding
            if not isinstance(vec, list) or len(vec) != len(query_vec):
                continue
            sim = cosine_similarity(query_vec, [float(v) for v in vec])
            scored.append(
                _CandidateRow(
                    chunk=chunk,
                    filename=fname,
                    score=sim,
                    metadata=dict(chunk.chunk_metadata or {}),
                )
            )
        scored.sort(key=lambda c: c.score, reverse=True)
        return scored[:limit]

    async def retrieve(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        query: str,
        file_ids: list[uuid.UUID] | None = None,
        top_k: int = 5,
        rerank: bool = False,
        rerank_model_id: str | None = None,
        embedding_model_id: str | None = None,
        ip_address: str | None = None,
    ) -> RagRetrieveResult:
        self._ensure_specialized_adapters()
        clean_query = query.strip()
        if not clean_query:
            raise InvalidInferenceRequestError("Query must not be empty")

        unique_file_ids = list(dict.fromkeys(file_ids or []))
        for fid in unique_file_ids:
            await self.artifact_manager.get_owned_file(
                db, actor.user_id, fid, allow_deleted=False
            )

        embed_exec_id = uuid.uuid4()
        req_id = request_id_ctx.get() or f"rag-ret-{embed_exec_id.hex[:12]}"
        embed_model_row = await self.resolve_embedding_model(
            db, requested_model=embedding_model_id
        )
        embed_adapter = self.adapter_manager.get_adapter(
            embed_model_row.runtime, embed_model_row.endpoint
        )
        if not embed_adapter.get_capabilities().supports_embeddings:
            raise CapabilityMismatchError(
                f"Runtime '{embed_model_row.runtime}' does not support embeddings",
                missing_capabilities=["embedding"],
            )

        embed_start = time.perf_counter()
        try:
            q_emb = await embed_adapter.embed(
                EmbeddingRequest(
                    model=embed_model_row.runtime_model_id,
                    input=clean_query,
                    dimensions=self.expected_dimensions,
                )
            )
            if not q_emb.data:
                raise RuntimeUnavailableError("Embedding adapter returned no query vector")
            query_vec = validate_embedding_vector(
                q_emb.data[0].embedding, expected_dim=self.expected_dimensions, index=0
            )
        except Exception as exc:
            elapsed = round((time.perf_counter() - embed_start) * 1000, 2)
            await self._emit_metering(
                db,
                actor=actor,
                model_row=embed_model_row,
                execution_id=embed_exec_id,
                request_id=req_id,
                operation_type="embedding",
                status="failed",
                measurement_quality="unavailable",
                token_usage=TokenUsageDetail(source="unavailable"),
                media_usage=MediaAndToolUsage(query_count=1, source="unavailable"),
                latency_ms=elapsed,
                artifact_ids=unique_file_ids,
                error=exc,
            )
            await db.commit()
            raise

        embed_latency = (
            q_emb.latency_ms.value
            if q_emb.latency_ms is not None and q_emb.latency_ms.value is not None
            else round((time.perf_counter() - embed_start) * 1000, 2)
        )
        await self._emit_metering(
            db,
            actor=actor,
            model_row=embed_model_row,
            execution_id=embed_exec_id,
            request_id=req_id,
            operation_type="embedding",
            status="completed",
            measurement_quality=q_emb.measurement_quality,
            token_usage=TokenUsageDetail(
                prompt_tokens=q_emb.usage.prompt_tokens,
                total_tokens=q_emb.usage.total_tokens,
                source=q_emb.usage.source,
            ),
            media_usage=MediaAndToolUsage(
                query_count=1,
                input_characters=len(clean_query),
                source="measured",
            ),
            latency_ms=embed_latency,
            artifact_ids=unique_file_ids,
        )

        candidate_limit = max(top_k * 4, 20) if rerank else top_k
        candidates = await self._vector_search(
            db,
            user_id=actor.user_id,
            query_vec=query_vec,
            file_ids=unique_file_ids or None,
            limit=candidate_limit,
        )

        rerank_exec_id: uuid.UUID | None = None
        used_rerank_model_id: str | None = None
        reranked = False

        if rerank:
            rerank_model_row = await self.resolve_rerank_model(
                db, requested_model=rerank_model_id
            )
            rerank_adapter = self.adapter_manager.get_adapter(
                rerank_model_row.runtime, rerank_model_row.endpoint
            )
            if not rerank_adapter.get_capabilities().supports_reranking:
                raise CapabilityMismatchError(
                    f"Runtime '{rerank_model_row.runtime}' does not support reranking",
                    missing_capabilities=["rerank"],
                )
            used_rerank_model_id = rerank_model_row.id

            if candidates:
                rerank_exec_id = uuid.uuid4()
                rerank_start = time.perf_counter()
                try:
                    rerank_resp: RerankResponse = await rerank_adapter.rerank(
                        RerankRequest(
                            model=rerank_model_row.runtime_model_id,
                            query=clean_query,
                            documents=[c.chunk.content for c in candidates],
                            top_n=top_k,
                            return_documents=False,
                        )
                    )
                except Exception as exc:
                    elapsed = round((time.perf_counter() - rerank_start) * 1000, 2)
                    await self._emit_metering(
                        db,
                        actor=actor,
                        model_row=rerank_model_row,
                        execution_id=rerank_exec_id,
                        request_id=req_id,
                        operation_type="rerank",
                        status="failed",
                        measurement_quality="unavailable",
                        token_usage=TokenUsageDetail(source="unavailable"),
                        media_usage=MediaAndToolUsage(
                            documents_ranked=len(candidates),
                            query_count=1,
                            source="unavailable",
                        ),
                        latency_ms=elapsed,
                        artifact_ids=unique_file_ids,
                        error=exc,
                    )
                    await db.commit()
                    raise

                rerank_latency = (
                    rerank_resp.latency_ms.value
                    if rerank_resp.latency_ms is not None
                    and rerank_resp.latency_ms.value is not None
                    else round((time.perf_counter() - rerank_start) * 1000, 2)
                )
                await self._emit_metering(
                    db,
                    actor=actor,
                    model_row=rerank_model_row,
                    execution_id=rerank_exec_id,
                    request_id=req_id,
                    operation_type="rerank",
                    status="completed",
                    measurement_quality=rerank_resp.measurement_quality,
                    token_usage=TokenUsageDetail(
                        prompt_tokens=rerank_resp.usage.prompt_tokens,
                        total_tokens=rerank_resp.usage.total_tokens,
                        source=rerank_resp.usage.source,
                    ),
                    media_usage=MediaAndToolUsage(
                        documents_ranked=len(candidates),
                        query_count=1,
                        source="measured",
                    ),
                    latency_ms=rerank_latency,
                    artifact_ids=unique_file_ids,
                )

                reordered: list[_CandidateRow] = []
                seen_idx: set[int] = set()
                for res in rerank_resp.results:
                    if 0 <= res.index < len(candidates) and res.index not in seen_idx:
                        seen_idx.add(res.index)
                        cand = candidates[res.index]
                        cand.rerank_score = res.relevance_score
                        reordered.append(cand)
                candidates = reordered
                reranked = True

        final_candidates = candidates[:top_k]
        results = [
            RagRetrievedChunk(
                chunk_id=c.chunk.id,
                file_id=c.chunk.file_id,
                filename=c.filename,
                chunk_index=c.chunk.chunk_index,
                content=c.chunk.content,
                token_count=int(
                    c.metadata.get("token_count") or estimate_token_count(c.chunk.content)
                ),
                score=c.score,
                rerank_score=c.rerank_score,
                metadata=c.metadata,
            )
            for c in final_candidates
        ]

        await write_audit_log(
            db,
            action="rag.retrieve",
            resource_type="document_chunk",
            status="success",
            user_id=actor.user_id,
            api_key_id=actor.api_key_id,
            ip_address=ip_address,
            details={
                "execution_id": str(embed_exec_id),
                "rerank_execution_id": str(rerank_exec_id) if rerank_exec_id else None,
                "reranked": reranked,
                "returned": len(results),
            },
        )
        await db.commit()

        return RagRetrieveResult(
            execution_id=embed_exec_id,
            rerank_execution_id=rerank_exec_id,
            request_id=req_id,
            query=clean_query,
            embedding_model_id=embed_model_row.id,
            rerank_model_id=used_rerank_model_id,
            reranked=reranked,
            total_candidates=len(candidates),
            results=results,
            measurement_quality=q_emb.measurement_quality,
        )
