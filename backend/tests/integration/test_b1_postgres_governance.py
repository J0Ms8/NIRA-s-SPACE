import os

import pytest
from sqlalchemy import inspect, text

from app.config.model_profiles import GPUAssignment, ModelModalities
from app.config.settings import Settings
from app.core.registry.schemas import ModelRegisterRequest
from app.core.registry.service import ModelRegistryService, orm_to_public
from app.core.router.schemas import IntentCategory, TaskAnalysis
from app.core.router.selector import ModelSelector
from app.inference.errors import RuntimeUnavailableError
from app.inference.factory import AdapterManager
from app.storage.db import create_engine_and_sessionmaker
from app.storage.models import ModelRecordORM

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_INFRA_TESTS", "0") != "1",
    reason="Set RUN_INFRA_TESTS=1 to run live PostgreSQL migration & governance integration tests",
)

EXPECTED_NEW_COLUMNS = {
    "model_family",
    "revision",
    "source_url",
    "license",
    "parameter_count",
    "precision",
    "engine_version",
    "minimum_vram_gb",
    "supported_profiles",
    "maximum_resolution",
    "maximum_video_duration_sec",
    "download_status",
    "validation_status",
    "availability_status",
}


async def test_live_postgres_b1_migration_columns_and_governance_isolation() -> None:
    db_url = os.environ["DATABASE_URL"]
    settings = Settings(
        environment="test",
        database_url=db_url,
        local_gpu_max_vram_gb=141.0,
    )
    engine, session_factory = create_engine_and_sessionmaker(db_url)
    mgr = AdapterManager()
    registry = ModelRegistryService(mgr, settings)
    selector = ModelSelector(registry, settings)

    try:
        async with engine.begin() as conn:
            cols = await conn.run_sync(
                lambda sync_conn: {
                    c["name"]: c for c in inspect(sync_conn).get_columns("models")
                }
            )
            assert EXPECTED_NEW_COLUMNS.issubset(cols.keys())
            assert cols["context_window"]["nullable"] is True
            rev = (
                await conn.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar_one()
            assert rev == "0005_model_catalog_governance"

        async with session_factory() as db:
            # Register a catalogued non-LLM H200 model with context_window=None and enabled=True
            await registry.register_model(
                db,
                ModelRegisterRequest(
                    model_id="b1-pg-catalog-img",
                    name="Qwen Image PG Test",
                    provider="Qwen",
                    runtime="diffusers",
                    model_name="Qwen/Qwen-Image-2512",
                    endpoint="",
                    modalities=ModelModalities(input=["text"], output=["image"]),
                    capabilities=["image_generation"],
                    estimated_size_gb=53.74,
                    estimated_vram_gb=68.0,
                    quantization="none (BF16)",
                    gpu_assignment=GPUAssignment(
                        device_ids=[1],
                        tensor_parallel_size=1,
                        nvlink_required=False,
                        max_vram_gb=141.0,
                    ),
                    context_window=None,
                    enabled=True,
                    download_status="not_downloaded",
                    validation_status="unvalidated",
                    availability_status="catalogued",
                ),
            )
            await db.commit()

            row = await db.get(ModelRecordORM, "b1-pg-catalog-img", populate_existing=True)
            assert row is not None
            assert row.context_window is None
            assert row.download_status == "not_downloaded"
            assert row.validation_status == "unvalidated"
            assert row.availability_status == "catalogued"
            assert orm_to_public(row).routable is False

            routable = await registry.list_models(db, routable_only=True)
            assert all(m.id != "b1-pg-catalog-img" for m in routable)

            dec = await selector.select(
                db,
                analysis=TaskAnalysis(
                    intent=IntentCategory.GENERAL_CHAT,
                    task_type="general",
                    modality=["text"],
                    required_capabilities=["chat"],
                ),
                message_preview="Hola",
            )
            assert dec.selected_model != "b1-pg-catalog-img"

            with pytest.raises(RuntimeUnavailableError):
                await registry.resolve_model(
                    db,
                    requested_model="b1-pg-catalog-img",
                    required_capabilities=["image_generation"],
                    required_input_modalities=["text"],
                )

            await registry.disable_or_delete_model(db, "b1-pg-catalog-img", hard_delete=True)
            await db.commit()
    finally:
        await mgr.close_all()
        await engine.dispose()
