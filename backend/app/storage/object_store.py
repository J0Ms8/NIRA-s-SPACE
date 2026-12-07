import asyncio
from abc import ABC, abstractmethod
from io import BytesIO
from pathlib import Path
from typing import Any

from minio import Minio


class ObjectStore(ABC):
    @abstractmethod
    async def ensure_ready(self) -> None: ...

    @abstractmethod
    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None: ...

    @abstractmethod
    async def get_bytes(self, key: str) -> bytes: ...

    @abstractmethod
    async def delete(self, key: str) -> None: ...

    @abstractmethod
    async def health(self) -> dict[str, Any]: ...


class MinIOObjectStore(ObjectStore):
    def __init__(
        self,
        *,
        endpoint: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        secure: bool = False,
    ) -> None:
        self.endpoint = endpoint
        self.bucket = bucket
        self._client = Minio(
            endpoint,
            access_key=access_key,
            secret_key=secret_key,
            secure=secure,
        )

    async def ensure_ready(self) -> None:
        def _ensure() -> None:
            if not self._client.bucket_exists(self.bucket):
                self._client.make_bucket(self.bucket)

        await asyncio.to_thread(_ensure)

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        await self.ensure_ready()

        def _put() -> None:
            self._client.put_object(
                self.bucket,
                key,
                BytesIO(data),
                length=len(data),
                content_type=content_type,
            )

        await asyncio.to_thread(_put)

    async def get_bytes(self, key: str) -> bytes:
        def _get() -> bytes:
            resp = self._client.get_object(self.bucket, key)
            try:
                return resp.read()
            finally:
                resp.close()
                resp.release_conn()

        return await asyncio.to_thread(_get)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._client.remove_object, self.bucket, key)

    async def health(self) -> dict[str, Any]:
        def _check() -> dict[str, Any]:
            exists = self._client.bucket_exists(self.bucket)
            if not exists:
                self._client.make_bucket(self.bucket)
                exists = True
            return {
                "healthy": True,
                "backend": "minio",
                "endpoint": self.endpoint,
                "bucket": self.bucket,
                "bucket_ready": exists,
                "detail": f"MinIO reachable and bucket '{self.bucket}' ready",
            }

        try:
            return await asyncio.to_thread(_check)
        except Exception as exc:
            return {
                "healthy": False,
                "backend": "minio",
                "endpoint": self.endpoint,
                "bucket": self.bucket,
                "detail": f"MinIO unreachable: {exc}",
            }


class LocalFilesystemObjectStore(ObjectStore):
    """Lightweight local store intended for unit tests."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir

    async def ensure_ready(self) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        await self.ensure_ready()
        target = (self.base_dir / key).resolve()
        if self.base_dir.resolve() not in target.parents:
            raise ValueError("Path traversal blocked")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    async def get_bytes(self, key: str) -> bytes:
        target = (self.base_dir / key).resolve()
        if self.base_dir.resolve() not in target.parents:
            raise ValueError("Path traversal blocked")
        return target.read_bytes()

    async def delete(self, key: str) -> None:
        target = (self.base_dir / key).resolve()
        if self.base_dir.resolve() not in target.parents:
            raise ValueError("Path traversal blocked")
        if target.exists():
            target.unlink()

    async def health(self) -> dict[str, Any]:
        await self.ensure_ready()
        return {
            "healthy": True,
            "backend": "local",
            "path": str(self.base_dir),
            "detail": "Local filesystem object store ready",
        }
