from typing import Literal

from redis.asyncio import Redis

from app.observability.schemas import MetricValue

AsyncTaskLane = Literal["prime", "media", "documents"]


class QueueNamespaces:
    """Strictly separates interactive inference queues from long-running async task queues."""

    INFERENCE_PREFIX = "nira:queue:inference:"
    INFERENCE_PATTERN = "nira:queue:inference:*"
    TASKS_PREFIX = "nira:queue:tasks:"
    VALID_TASK_LANES: tuple[AsyncTaskLane, ...] = ("prime", "media", "documents")

    @classmethod
    def inference_queue(cls, model_id: str) -> str:
        clean = model_id.strip()
        if not clean or ":" in clean:
            raise ValueError(f"Invalid model_id for inference queue: {model_id!r}")
        return f"{cls.INFERENCE_PREFIX}{clean}"

    @classmethod
    def task_queue(cls, lane: AsyncTaskLane) -> str:
        if lane not in cls.VALID_TASK_LANES:
            raise ValueError(f"Unsupported async task lane: {lane!r}")
        return f"{cls.TASKS_PREFIX}{lane}"

    @staticmethod
    def rate_limit_key(actor: str, minute_bucket: int) -> str:
        return f"nira:rl:{actor}:{minute_bucket}"


class RedisWrapper:
    def __init__(self, redis_url: str) -> None:
        self.redis_url = redis_url
        self._client: Redis | None = None

    @property
    def client(self) -> Redis:
        if self._client is None:
            self._client = Redis.from_url(self.redis_url, decode_responses=True)
        return self._client

    async def ping(self) -> bool:
        return bool(await self.client.ping())

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def get_queue_depths(self) -> dict[str, MetricValue[int]]:
        unavailable = {
            "inference_total": MetricValue[int](value=None, unit="items", source="unavailable"),
            "tasks_prime": MetricValue[int](value=None, unit="items", source="unavailable"),
            "tasks_media": MetricValue[int](value=None, unit="items", source="unavailable"),
            "tasks_documents": MetricValue[int](value=None, unit="items", source="unavailable"),
        }
        try:
            await self.ping()
            inf_total = 0
            async for key in self.client.scan_iter(match=QueueNamespaces.INFERENCE_PATTERN):
                inf_total += int(await self.client.llen(key))
            prime_len = int(await self.client.llen(QueueNamespaces.task_queue("prime")))
            media_len = int(await self.client.llen(QueueNamespaces.task_queue("media")))
            docs_len = int(await self.client.llen(QueueNamespaces.task_queue("documents")))
            return {
                "inference_total": MetricValue[int](
                    value=inf_total, unit="items", source="measured"
                ),
                "tasks_prime": MetricValue[int](value=prime_len, unit="items", source="measured"),
                "tasks_media": MetricValue[int](value=media_len, unit="items", source="measured"),
                "tasks_documents": MetricValue[int](
                    value=docs_len, unit="items", source="measured"
                ),
            }
        except Exception as exc:
            for item in unavailable.values():
                item.note = str(exc)
            return unavailable
