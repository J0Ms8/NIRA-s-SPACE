import asyncio
import base64
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.inference.errors import InferenceTimeoutError, RuntimeUnavailableError
from app.inference.media import BaseHTTPMediaAdapter, decode_base64_payload


class VideoGenerationResult(BaseModel):
    video_bytes: bytes
    mime_type: str = "video/mp4"
    duration_sec: float | None = None
    fps: int | None = None
    resolution: str | None = None
    frames_generated: int | None = None
    job_id: str | None = None
    latency_ms: float
    metadata: dict[str, Any] = Field(default_factory=dict)


class WanVideoAdapter(BaseHTTPMediaAdapter):
    """HTTP adapter for isolated Wan2.2 PyTorch video generation worker (T2V / TI2V)."""

    runtime = "wan2.2-pytorch"

    @staticmethod
    def _extract_video_bytes(data: dict[str, Any]) -> tuple[bytes | None, str]:
        mime = str(data.get("mime_type") or "video/mp4")
        b64_val = data.get("video_base64") or data.get("b64_json")
        if not b64_val and isinstance(data.get("data"), list) and data["data"]:
            first = data["data"][0]
            if isinstance(first, dict):
                b64_val = first.get("b64_json") or first.get("video_base64")
                if first.get("mime_type"):
                    mime = str(first["mime_type"])
        if isinstance(b64_val, str) and b64_val.strip():
            return decode_base64_payload(b64_val), mime
        return None, mime

    async def cancel_job(self, job_id: str) -> bool:
        clean_id = (job_id or "").strip()
        if not clean_id:
            return False
        try:
            resp = await self._client.post(f"/v1/jobs/{clean_id}/cancel", timeout=5.0)
            return 200 <= resp.status_code < 300
        except Exception:
            return False

    async def _fetch_job_result(
        self,
        *,
        job_id: str,
        result_url: str | None,
        timeout: float,
        model: str,
    ) -> tuple[bytes, str, dict[str, Any]]:
        target = result_url or f"/v1/jobs/{job_id}/result"
        resp = await self._client.get(target, timeout=timeout)
        if resp.status_code >= 400:
            self._raise_for_http_error(resp, model_name=model)
        ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if ctype.startswith("video/") or ctype == "application/octet-stream":
            return resp.content, (ctype if ctype.startswith("video/") else "video/mp4"), {}
        payload = resp.json()
        if isinstance(payload, dict):
            raw_bytes, mime = self._extract_video_bytes(payload)
            if raw_bytes is not None:
                return raw_bytes, mime, payload
        raise RuntimeUnavailableError(
            f"Wan2.2 job {job_id} result did not contain video bytes"
        )

    async def generate_video(
        self,
        *,
        model: str,
        prompt: str,
        source_image_bytes: bytes | None = None,
        source_image_mime_type: str | None = None,
        duration_sec: float | None = None,
        fps: int | None = None,
        resolution: str | None = None,
        seed: int | None = None,
        timeout_seconds: float | None = None,
        poll_interval_seconds: float = 1.0,
        on_job_created: Callable[[str], Awaitable[None]] | None = None,
        on_progress: Callable[[float], Awaitable[None]] | None = None,
        cancel_check: Callable[[], Awaitable[bool]] | None = None,
    ) -> VideoGenerationResult:
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
        }
        if duration_sec is not None:
            payload["duration_sec"] = duration_sec
        if fps is not None:
            payload["fps"] = fps
        if resolution:
            payload["resolution"] = resolution
        if seed is not None:
            payload["seed"] = seed
        if source_image_bytes is not None:
            payload["source_image_base64"] = base64.b64encode(source_image_bytes).decode("ascii")
            payload["source_image_mime_type"] = source_image_mime_type or "image/png"

        timeout = timeout_seconds or self.default_timeout
        start = time.perf_counter()
        deadline = start + timeout

        try:
            resp = await self._client.post(
                "/v1/videos/generations", json=payload, timeout=timeout
            )
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=model)
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Wan2.2 video generation timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Wan2.2 worker unreachable: {exc}") from exc

        ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if ctype.startswith("video/"):
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            frames = int(round(duration_sec * fps)) if (duration_sec and fps) else None
            return VideoGenerationResult(
                video_bytes=resp.content,
                mime_type=ctype,
                duration_sec=duration_sec,
                fps=fps,
                resolution=resolution,
                frames_generated=frames,
                latency_ms=elapsed,
                metadata={"transport": "binary"},
            )

        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeUnavailableError("Invalid JSON response from Wan2.2 worker")

        direct_bytes, direct_mime = self._extract_video_bytes(data)
        if direct_bytes is not None:
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            eff_dur = data.get("duration_sec", duration_sec)
            eff_fps = data.get("fps", fps)
            eff_frames = data.get("frames_generated")
            if eff_frames is None and eff_dur is not None and eff_fps is not None:
                eff_frames = int(round(float(eff_dur) * float(eff_fps)))
            return VideoGenerationResult(
                video_bytes=direct_bytes,
                mime_type=direct_mime,
                duration_sec=float(eff_dur) if eff_dur is not None else None,
                fps=int(eff_fps) if eff_fps is not None else None,
                resolution=data.get("resolution") or resolution,
                frames_generated=int(eff_frames) if eff_frames is not None else None,
                job_id=data.get("job_id"),
                latency_ms=elapsed,
                metadata={k: v for k, v in data.items() if k not in ("video_base64", "b64_json")},
            )

        job_id = str(data.get("job_id") or data.get("id") or "").strip()
        if not job_id:
            raise RuntimeUnavailableError(
                "Wan2.2 worker returned neither video payload nor async job_id"
            )

        if on_job_created is not None:
            await on_job_created(job_id)

        while True:
            if cancel_check is not None and await cancel_check():
                await self.cancel_job(job_id)
                raise asyncio.CancelledError(f"Wan2.2 job {job_id} cancelled")

            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                await self.cancel_job(job_id)
                raise InferenceTimeoutError(
                    f"Wan2.2 async job {job_id} exceeded timeout={timeout}s"
                )

            await asyncio.sleep(min(poll_interval_seconds, max(0.01, remaining)))

            try:
                poll_resp = await self._client.get(
                    f"/v1/jobs/{job_id}", timeout=min(10.0, max(1.0, remaining))
                )
                if poll_resp.status_code >= 400:
                    self._raise_for_http_error(poll_resp, model_name=model)
                job_data = poll_resp.json()
            except httpx.TimeoutException as exc:
                raise InferenceTimeoutError(
                    f"Wan2.2 job {job_id} status poll timed out: {exc}"
                ) from exc
            except httpx.RequestError as exc:
                raise RuntimeUnavailableError(f"Wan2.2 worker unreachable: {exc}") from exc

            job_status = str(job_data.get("status") or "").strip().lower()
            raw_pct = job_data.get("progress_pct")
            if raw_pct is not None and on_progress is not None:
                await on_progress(float(raw_pct))

            if job_status in ("succeeded", "completed"):
                video_bytes, mime = self._extract_video_bytes(job_data)
                result_meta: dict[str, Any] = {}
                if video_bytes is None:
                    video_bytes, mime, result_meta = await self._fetch_job_result(
                        job_id=job_id,
                        result_url=job_data.get("result_url"),
                        timeout=max(5.0, deadline - time.perf_counter()),
                        model=model,
                    )
                elapsed = round((time.perf_counter() - start) * 1000, 2)
                merged = {**job_data, **result_meta}
                eff_dur = merged.get("duration_sec", duration_sec)
                eff_fps = merged.get("fps", fps)
                eff_frames = merged.get("frames_generated")
                if eff_frames is None and eff_dur is not None and eff_fps is not None:
                    eff_frames = int(round(float(eff_dur) * float(eff_fps)))
                return VideoGenerationResult(
                    video_bytes=video_bytes,
                    mime_type=mime,
                    duration_sec=float(eff_dur) if eff_dur is not None else None,
                    fps=int(eff_fps) if eff_fps is not None else None,
                    resolution=merged.get("resolution") or resolution,
                    frames_generated=int(eff_frames) if eff_frames is not None else None,
                    job_id=job_id,
                    latency_ms=elapsed,
                    metadata={
                        k: v
                        for k, v in merged.items()
                        if k not in ("video_base64", "b64_json", "data")
                    },
                )
            if job_status in ("failed", "error"):
                err = job_data.get("error") or job_data.get("detail") or "Wan2.2 job failed"
                raise RuntimeUnavailableError(f"Wan2.2 job {job_id} failed: {err}")
            if job_status == "cancelled":
                raise asyncio.CancelledError(f"Wan2.2 job {job_id} was cancelled")
