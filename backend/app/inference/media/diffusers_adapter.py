import time
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.inference.errors import InferenceTimeoutError, RuntimeUnavailableError
from app.inference.media import BaseHTTPMediaAdapter, decode_base64_payload

_MIME_EXT_MAP = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
}


class ImageGenerationResult(BaseModel):
    image_bytes: bytes
    mime_type: str = "image/png"
    width: int | None = None
    height: int | None = None
    steps: int | None = None
    seed: int | None = None
    revised_prompt: str | None = None
    latency_ms: float
    metadata: dict[str, Any] = Field(default_factory=dict)


class DiffusersAdapter(BaseHTTPMediaAdapter):
    """HTTP adapter for isolated Diffusers image-generation worker (FLUX.2 / SD3.5 / Qwen-Image)."""

    runtime = "diffusers"

    async def generate_image(
        self,
        *,
        model: str,
        prompt: str,
        negative_prompt: str | None = None,
        width: int = 1024,
        height: int = 1024,
        steps: int = 28,
        seed: int | None = None,
        guidance_scale: float | None = None,
        response_format: str = "b64_json",
        timeout_seconds: float | None = None,
    ) -> ImageGenerationResult:
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "width": width,
            "height": height,
            "size": f"{width}x{height}",
            "num_inference_steps": steps,
            "steps": steps,
            "response_format": response_format,
        }
        if negative_prompt:
            payload["negative_prompt"] = negative_prompt
        if seed is not None:
            payload["seed"] = seed
        if guidance_scale is not None:
            payload["guidance_scale"] = guidance_scale

        timeout = timeout_seconds or self.default_timeout
        start = time.perf_counter()
        try:
            resp = await self._client.post(
                "/v1/images/generations", json=payload, timeout=timeout
            )
            if resp.status_code == 404:
                resp = await self._client.post("/generate", json=payload, timeout=timeout)
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=model)
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Diffusers image generation timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Diffusers worker unreachable: {exc}") from exc

        content_type = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if content_type.startswith("image/"):
            return ImageGenerationResult(
                image_bytes=resp.content,
                mime_type=content_type,
                width=width,
                height=height,
                steps=steps,
                seed=seed,
                latency_ms=elapsed,
                metadata={"transport": "binary"},
            )

        data = resp.json()
        b64_value: str | None = None
        revised_prompt: str | None = None
        resp_mime = "image/png"
        extra_meta: dict[str, Any] = {}

        if isinstance(data, dict):
            resp_mime = str(data.get("mime_type") or resp_mime)
            items = data.get("data") or data.get("images") or []
            if isinstance(items, list) and items:
                first = items[0]
                if isinstance(first, dict):
                    b64_value = first.get("b64_json") or first.get("image_base64")
                    revised_prompt = first.get("revised_prompt")
                    if first.get("mime_type"):
                        resp_mime = str(first["mime_type"])
                elif isinstance(first, str):
                    b64_value = first
            if not b64_value:
                b64_value = data.get("b64_json") or data.get("image_base64")
            for k in ("seed", "width", "height", "steps"):
                if k in data and data[k] is not None:
                    extra_meta[k] = data[k]

        if not b64_value:
            raise RuntimeUnavailableError(
                "Diffusers worker response did not include image bytes or base64 payload"
            )

        return ImageGenerationResult(
            image_bytes=decode_base64_payload(b64_value),
            mime_type=resp_mime,
            width=int(extra_meta.get("width", width)),
            height=int(extra_meta.get("height", height)),
            steps=int(extra_meta.get("steps", steps)),
            seed=int(extra_meta["seed"]) if extra_meta.get("seed") is not None else seed,
            revised_prompt=revised_prompt,
            latency_ms=elapsed,
            metadata=extra_meta,
        )


def image_extension_for_mime(mime_type: str) -> str:
    clean = (mime_type or "").split(";", 1)[0].strip().lower()
    return _MIME_EXT_MAP.get(clean, "png")
