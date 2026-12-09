import json
import logging
import uuid
from datetime import datetime
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context.artifacts import (
    ArtifactGraceExpiredError,
    ArtifactManager,
    classify_file_type,
    sanitize_filename,
)
from app.core.context.schemas import RetentionPolicySpec, RetentionScopeType
from app.gateway.auth.dependencies import AuthActor, get_db, require_admin, require_scopes
from app.gateway.middleware.rate_limit import enforce_rate_limit
from app.inference.errors import ModelNotFoundError
from app.storage.models import FileRecord, RetentionPolicy

try:
    from minio.error import MinioException, S3Error
except ImportError:  # pragma: no cover
    MinioException = None  # type: ignore[assignment,misc]
    S3Error = None  # type: ignore[assignment,misc]

try:
    from urllib3.exceptions import HTTPError as Urllib3HTTPError
except ImportError:  # pragma: no cover
    Urllib3HTTPError = None  # type: ignore[assignment,misc]

router = APIRouter(tags=["Files & Artifacts"])
logger = logging.getLogger("nira.gateway.files")

_MAX_UPLOAD_BYTES = 100 * 1024 * 1024
_UPLOAD_CHUNK_SIZE = 1024 * 1024

_STORAGE_ERROR_TYPES: tuple[type[BaseException], ...] = tuple(
    exc_type
    for exc_type in (
        MinioException,
        Urllib3HTTPError,
        ConnectionError,
        TimeoutError,
        OSError,
    )
    if exc_type is not None
)


class FileRecordResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    original_filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    storage_backend: str
    kind: str
    modality: str
    artifact_type: str
    retention_policy: str
    retention_source: str
    source_execution_id: uuid.UUID | None = None
    source_model_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    expires_at: datetime | None = None
    deleted_at: datetime | None = None
    created_at: datetime


class RetentionPolicyUpsertItem(BaseModel):
    scope_type: RetentionScopeType | None = None
    scope_value: str | None = Field(default=None, max_length=128)
    policy_name: str | None = Field(default=None, max_length=64)
    ttl_days: int | None = Field(default=None, ge=0)
    soft_delete_grace_days: int = Field(default=30, ge=0)
    auto_purge: bool = False
    is_active: bool = True
    description: str | None = None
    # Compatibility fields with frontend RetentionPolicy interface
    artifact_type: str | None = Field(default=None, max_length=128)
    retention_days: int | None = Field(default=None, ge=0)


class RetentionPolicyBatchRequest(BaseModel):
    policies: list[RetentionPolicyUpsertItem]


class RetentionPolicyResponse(BaseModel):
    id: uuid.UUID
    scope_type: str
    scope_value: str
    policy_name: str
    ttl_days: int | None = None
    soft_delete_grace_days: int
    auto_purge: bool
    is_active: bool
    description: str | None = None
    artifact_type: str
    retention_days: int | None = None
    created_at: datetime
    updated_at: datetime


def _get_artifact_manager(request: Request) -> ArtifactManager:
    mgr = getattr(request.app.state, "artifact_manager", None)
    if mgr is None:
        return ArtifactManager(request.app.state.object_store)
    return mgr


def _to_file_response(row: FileRecord) -> FileRecordResponse:
    return FileRecordResponse(
        id=row.id,
        user_id=row.user_id,
        conversation_id=row.conversation_id,
        original_filename=row.original_filename,
        mime_type=row.mime_type,
        size_bytes=row.size_bytes,
        sha256=row.sha256,
        storage_backend=row.storage_backend,
        kind=row.kind,
        modality=classify_file_type(row.mime_type, row.original_filename),
        artifact_type=row.artifact_type,
        retention_policy=row.retention_policy,
        retention_source=row.retention_source,
        source_execution_id=row.source_execution_id,
        source_model_id=row.source_model_id,
        metadata=dict(row.file_metadata or {}),
        expires_at=row.expires_at,
        deleted_at=row.deleted_at,
        created_at=row.created_at,
    )


def _to_policy_response(row: RetentionPolicy) -> RetentionPolicyResponse:
    art_label = (
        row.scope_value
        if row.scope_type == "artifact_type"
        else f"{row.scope_type}:{row.scope_value}"
    )
    return RetentionPolicyResponse(
        id=row.id,
        scope_type=row.scope_type,
        scope_value=row.scope_value,
        policy_name=row.policy_name,
        ttl_days=row.ttl_days,
        soft_delete_grace_days=row.soft_delete_grace_days,
        auto_purge=row.auto_purge,
        is_active=row.is_active,
        description=row.description,
        artifact_type=art_label,
        retention_days=row.ttl_days,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _normalize_policy_item(item: RetentionPolicyUpsertItem) -> RetentionPolicySpec:
    if item.scope_type is not None and item.scope_value and item.scope_value.strip():
        ttl = (
            item.ttl_days
            if "ttl_days" in item.model_fields_set
            else item.retention_days
        )
        return RetentionPolicySpec(
            scope_type=item.scope_type,
            scope_value=item.scope_value.strip(),
            policy_name=(item.policy_name or f"{item.scope_type}_{item.scope_value.strip()}")[:64],
            ttl_days=ttl,
            soft_delete_grace_days=item.soft_delete_grace_days,
            auto_purge=item.auto_purge,
            is_active=item.is_active,
            description=item.description,
        )

    if item.artifact_type and item.artifact_type.strip():
        raw_art = item.artifact_type.strip()
        if ":" in raw_art:
            prefix, val = raw_art.split(":", 1)
            if prefix in ("global", "file_type", "artifact_type", "plan", "user") and val.strip():
                scope_type: RetentionScopeType = prefix  # type: ignore[assignment]
                scope_value = val.strip()
            else:
                scope_type = "artifact_type"
                scope_value = raw_art
        else:
            scope_type = "artifact_type"
            scope_value = raw_art
        ttl = (
            item.ttl_days
            if "ttl_days" in item.model_fields_set
            else item.retention_days
        )
        return RetentionPolicySpec(
            scope_type=scope_type,
            scope_value=scope_value,
            policy_name=(item.policy_name or scope_value)[:64],
            ttl_days=ttl,
            soft_delete_grace_days=item.soft_delete_grace_days,
            auto_purge=item.auto_purge,
            is_active=item.is_active,
            description=item.description,
        )

    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail="Policy item must specify scope_type and scope_value (or artifact_type)",
    )


@router.post(
    "/api/v1/files",
    response_model=FileRecordResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    conversation_id: str | None = Form(default=None),
    artifact_type: str = Form(default="upload"),
    plan: str | None = Form(default=None),
    summary: str | None = Form(default=None),
    metadata_json: str | None = Form(default=None),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("files:write")),
    db: AsyncSession = Depends(get_db),
    artifacts: ArtifactManager = Depends(_get_artifact_manager),
) -> FileRecordResponse:
    conv_uuid: uuid.UUID | None = None
    if conversation_id is not None and conversation_id.strip():
        try:
            conv_uuid = uuid.UUID(conversation_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid conversation_id UUID",
            ) from exc

    extra_meta: dict[str, Any] = {}
    if metadata_json is not None and metadata_json.strip():
        try:
            parsed = json.loads(metadata_json)
            if not isinstance(parsed, dict):
                raise ValueError("metadata_json must decode to an object")
            extra_meta.update(parsed)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid metadata_json: {exc}",
            ) from exc
    if summary and summary.strip():
        extra_meta["summary"] = summary.strip()

    chunks: list[bytes] = []
    total_bytes = 0
    while chunk := await file.read(_UPLOAD_CHUNK_SIZE):
        total_bytes += len(chunk)
        if total_bytes > _MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Uploaded file exceeds maximum allowed size",
            )
        chunks.append(chunk)
    data = b"".join(chunks)

    try:
        record = await artifacts.upload_file(
            db,
            user_id=actor.user_id,
            filename=file.filename or "upload.bin",
            mime_type=file.content_type or "application/octet-stream",
            data=data,
            conversation_id=conv_uuid,
            artifact_type=artifact_type,
            plan=plan,
            metadata=extra_meta,
            api_key_id=actor.api_key_id,
            ip_address=request.client.host if request.client else None,
        )
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except _STORAGE_ERROR_TYPES as exc:
        logger.warning("Object storage unavailable on upload: %s", exc.__class__.__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Object storage temporarily unavailable",
        ) from exc

    await db.commit()
    await db.refresh(record)
    return _to_file_response(record)


@router.get("/api/v1/files", response_model=list[FileRecordResponse])
async def list_files(
    include_deleted: bool = Query(default=False),
    conversation_id: uuid.UUID | None = Query(default=None),
    artifact_type: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("files:read")),
    db: AsyncSession = Depends(get_db),
    artifacts: ArtifactManager = Depends(_get_artifact_manager),
) -> list[FileRecordResponse]:
    rows = await artifacts.list_files(
        db,
        actor.user_id,
        include_deleted=include_deleted,
        conversation_id=conversation_id,
        artifact_type=artifact_type,
        limit=limit,
        offset=offset,
    )
    return [_to_file_response(r) for r in rows]


@router.get("/api/v1/files/{file_id}", response_model=FileRecordResponse)
async def get_file(
    file_id: uuid.UUID,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("files:read")),
    db: AsyncSession = Depends(get_db),
    artifacts: ArtifactManager = Depends(_get_artifact_manager),
) -> FileRecordResponse:
    try:
        row = await artifacts.get_owned_file(db, actor.user_id, file_id, allow_deleted=False)
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _to_file_response(row)


@router.get("/api/v1/files/{file_id}/download")
async def download_file(
    file_id: uuid.UUID,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("files:read")),
    db: AsyncSession = Depends(get_db),
    artifacts: ArtifactManager = Depends(_get_artifact_manager),
) -> Response:
    try:
        row, data = await artifacts.read_file_bytes(db, actor.user_id, file_id)
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File content missing in object store",
        ) from exc
    except _STORAGE_ERROR_TYPES as exc:
        if (
            S3Error is not None
            and isinstance(exc, S3Error)
            and getattr(exc, "code", None) == "NoSuchKey"
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="File content missing in object store",
            ) from exc
        logger.warning("Object storage unavailable on download: %s", exc.__class__.__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Object storage temporarily unavailable",
        ) from exc

    safe_name = sanitize_filename(row.original_filename)
    return Response(
        content=data,
        media_type=row.mime_type or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
    )


@router.delete("/api/v1/files/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_file(
    file_id: uuid.UUID,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("files:write")),
    db: AsyncSession = Depends(get_db),
    artifacts: ArtifactManager = Depends(_get_artifact_manager),
) -> Response:
    try:
        await artifacts.soft_delete_file(
            db,
            actor.user_id,
            file_id,
            api_key_id=actor.api_key_id,
            ip_address=request.client.host if request.client else None,
        )
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/api/v1/files/{file_id}/restore", response_model=FileRecordResponse)
async def restore_file(
    file_id: uuid.UUID,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("files:write")),
    db: AsyncSession = Depends(get_db),
    artifacts: ArtifactManager = Depends(_get_artifact_manager),
) -> FileRecordResponse:
    try:
        row = await artifacts.restore_file(
            db,
            actor.user_id,
            file_id,
            api_key_id=actor.api_key_id,
            ip_address=request.client.host if request.client else None,
        )
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ArtifactGraceExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc

    await db.commit()
    await db.refresh(row)
    return _to_file_response(row)


@router.get("/api/v1/admin/retention-policies", response_model=list[RetentionPolicyResponse])
async def list_retention_policies(
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("admin")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
    artifacts: ArtifactManager = Depends(_get_artifact_manager),
) -> list[RetentionPolicyResponse]:
    _ = admin
    rows = await artifacts.list_policies(db)
    return [_to_policy_response(r) for r in rows]


@router.put("/api/v1/admin/retention-policies", response_model=list[RetentionPolicyResponse])
async def upsert_retention_policies(
    payload: list[RetentionPolicyUpsertItem]
    | RetentionPolicyBatchRequest
    | RetentionPolicyUpsertItem,
    request: Request,
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("admin")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
    artifacts: ArtifactManager = Depends(_get_artifact_manager),
) -> list[RetentionPolicyResponse]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, RetentionPolicyBatchRequest):
        items = payload.policies
    else:
        items = [payload]

    specs = [_normalize_policy_item(item) for item in items]
    try:
        await artifacts.upsert_policies(
            db,
            specs,
            actor_user_id=admin.user_id,
            api_key_id=admin.api_key_id,
            ip_address=request.client.host if request.client else None,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    await db.commit()
    all_rows = await artifacts.list_policies(db)
    return [_to_policy_response(r) for r in all_rows]
