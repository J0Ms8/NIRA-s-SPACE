import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config.settings import Settings, get_settings
from app.core.context.artifacts import ArtifactManager
from app.core.context.conversations import ConversationService, MessageService
from app.core.context.manager import ContextManagerService
from app.core.inference_service import CoreInferenceService
from app.core.metering.service import OperationMeteringService
from app.core.rag.service import RagService
from app.core.registry.service import ModelRegistryService
from app.core.router.service import NiraRouterService
from app.core.tasks.service import AsyncTaskService
from app.gateway.middleware.error_handlers import register_exception_handlers
from app.gateway.middleware.rate_limit import RateLimiter
from app.gateway.middleware.request_context import RequestContextMiddleware
from app.gateway.routes.admin_users import router as admin_users_router
from app.gateway.routes.auth import router as auth_router
from app.gateway.routes.chat import router as chat_router
from app.gateway.routes.conversations import router as conversations_router
from app.gateway.routes.embeddings import router as embeddings_router
from app.gateway.routes.feedback import router as feedback_router
from app.gateway.routes.files import router as files_router
from app.gateway.routes.models import router as models_router
from app.gateway.routes.router import router as router_api_router
from app.gateway.routes.shadow import router as shadow_router
from app.gateway.routes.system import router as system_router
from app.gateway.routes.tasks import router as tasks_router
from app.gateway.routes.usage import router as usage_router
from app.inference.factory import AdapterManager
from app.integrations.external_platform.gateway import SandboxExternalPlatformAdapter
from app.integrations.external_platform.outbox import OutboxDispatcher
from app.observability.logging import configure_logging
from app.storage.db import create_engine_and_sessionmaker
from app.storage.object_store import (
    LocalFilesystemObjectStore,
    MinIOObjectStore,
    ObjectStore,
)
from app.storage.redis_client import RedisWrapper


def _build_object_store(settings: Settings) -> ObjectStore:
    if settings.object_store_backend == "local":
        return LocalFilesystemObjectStore(Path(settings.local_storage_path))
    return MinIOObjectStore(
        endpoint=settings.minio_endpoint,
        access_key=settings.minio_root_user,
        secret_key=settings.minio_root_password,
        bucket=settings.minio_bucket,
        secure=settings.minio_secure,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    engine, session_factory = create_engine_and_sessionmaker(cfg.database_url)
    redis_wrapper = RedisWrapper(cfg.redis_url)
    object_store = _build_object_store(cfg)
    rate_limiter = RateLimiter(backend=cfg.rate_limit_backend)
    adapter_manager = AdapterManager(
        vllm_api_key=cfg.vllm_api_key,
        vllm_timeout_seconds=cfg.vllm_timeout_seconds,
        media_timeout_seconds=cfg.media_timeout_seconds,
    )
    model_registry = ModelRegistryService(adapter_manager=adapter_manager, settings=cfg)
    nira_router = NiraRouterService(
        registry=model_registry,
        adapter_manager=adapter_manager,
        settings=cfg,
    )
    external_platform_gateway = SandboxExternalPlatformAdapter()
    outbox_dispatcher = OutboxDispatcher(gateway=external_platform_gateway)
    metering_service = OperationMeteringService(
        gateway=external_platform_gateway,
        outbox_dispatcher=outbox_dispatcher,
    )
    artifact_manager = ArtifactManager(object_store=object_store)
    conversation_service = ConversationService()
    message_service = MessageService()
    context_manager = ContextManagerService(
        conversations=conversation_service,
        messages=message_service,
        artifacts=artifact_manager,
    )
    core_inference = CoreInferenceService(
        registry=model_registry,
        adapter_manager=adapter_manager,
        router=nira_router,
        session_factory=session_factory,
        metering_service=metering_service,
        context_manager=context_manager,
        message_service=message_service,
        artifact_manager=artifact_manager,
    )
    rag_service = RagService(
        registry=model_registry,
        adapter_manager=adapter_manager,
        artifact_manager=artifact_manager,
        metering_service=metering_service,
        settings=cfg,
    )
    async_task_service = AsyncTaskService(
        registry=model_registry,
        adapter_manager=adapter_manager,
        artifact_manager=artifact_manager,
        redis_wrapper=redis_wrapper,
        settings=cfg,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        startup_logger = logging.getLogger("nira.startup")
        try:
            async with session_factory() as db:
                await model_registry.seed_from_active_profile(db)
                await db.commit()
                routable_models = await model_registry.list_models(db, routable_only=True)
                if not routable_models:
                    startup_logger.warning(
                        "Model Registry has 0 routable models after seeding (profile=%s); "
                        "run POST /api/v1/models/discover and validation before serving inference.",
                        cfg.active_model_profile,
                    )
        except Exception as exc:
            startup_logger.warning("Skipping model profile seed on startup: %s", exc)
        try:
            await nira_router.warmup()
        except Exception as exc:
            logging.getLogger("nira.startup").warning(
                "Decision Engine warmup failed (fallback active): %s", exc
            )
        yield
        await app.state.nira_router.close()
        await app.state.adapter_manager.close_all()
        await app.state.redis_wrapper.close()
        await app.state.engine.dispose()

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description="Multimodal Multi-Model AI Hub & Intelligent Inference Platform",
        openapi_url="/api/v1/openapi.json" if cfg.api_docs_enabled else None,
        docs_url="/docs" if cfg.api_docs_enabled else None,
        redoc_url="/redoc" if cfg.api_docs_enabled else None,
        lifespan=lifespan,
    )

    app.state.settings = cfg
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.redis_wrapper = redis_wrapper
    app.state.object_store = object_store
    app.state.rate_limiter = rate_limiter
    app.state.adapter_manager = adapter_manager
    app.state.model_registry = model_registry
    app.state.nira_router = nira_router
    app.state.external_platform_gateway = external_platform_gateway
    app.state.outbox_dispatcher = outbox_dispatcher
    app.state.metering_service = metering_service
    app.state.artifact_manager = artifact_manager
    app.state.conversation_service = conversation_service
    app.state.message_service = message_service
    app.state.context_manager = context_manager
    app.state.core_inference = core_inference
    app.state.rag_service = rag_service
    app.state.async_task_service = async_task_service

    register_exception_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(system_router)
    app.include_router(auth_router)
    app.include_router(admin_users_router)
    app.include_router(models_router)
    app.include_router(router_api_router)
    app.include_router(feedback_router)
    app.include_router(shadow_router)
    app.include_router(chat_router)
    app.include_router(embeddings_router)
    app.include_router(tasks_router)
    app.include_router(conversations_router)
    app.include_router(files_router)
    app.include_router(usage_router)

    return app


app = create_app()
