import io
import time
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.inference.errors import InferenceTimeoutError, RuntimeUnavailableError
from app.inference.media import BaseHTTPMediaAdapter, decode_base64_payload
from app.inference.schemas import ModelCapabilities

_AUDIO_MIME_BY_FORMAT = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "opus": "audio/opus",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "pcm": "audio/pcm",
}


class AudioTranscriptionResult(BaseModel):
    text: str
    language: str | None = None
    duration_sec: float | None = None
    segments: list[dict[str, Any]] = Field(default_factory=list)
    words: list[dict[str, Any]] = Field(default_factory=list)
    latency_ms: float
    metadata: dict[str, Any] = Field(default_factory=dict)


class AudioSpeechResult(BaseModel):
    audio_bytes: bytes
    mime_type: str = "audio/wav"
    format: str = "wav"
    duration_sec: float | None = None
    chars_input: int
    latency_ms: float
    metadata: dict[str, Any] = Field(default_factory=dict)


class QwenASRAdapter(BaseHTTPMediaAdapter):
    """OpenAI-compatible HTTP adapter for isolated Qwen3-ASR worker."""

    runtime = "qwen-asr"

    def _default_model_capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(chat=False, generate=True, streaming=False)

    async def transcribe(
        self,
        *,
        model: str,
        audio_bytes: bytes,
        filename: str = "audio.wav",
        mime_type: str = "audio/wav",
        language: str | None = None,
        timestamps: bool = False,
        prompt: str | None = None,
        timeout_seconds: float | None = None,
    ) -> AudioTranscriptionResult:
        form_data: dict[str, Any] = {
            "model": model,
            "response_format": "verbose_json" if timestamps else "json",
        }
        if language:
            form_data["language"] = language
        if prompt:
            form_data["prompt"] = prompt
        if timestamps:
            form_data["timestamp_granularities[]"] = ["segment", "word"]

        timeout = timeout_seconds or self.default_timeout
        start = time.perf_counter()
        try:
            resp = await self._client.post(
                "/v1/audio/transcriptions",
                files={"file": (filename, io.BytesIO(audio_bytes), mime_type)},
                data=form_data,
                timeout=timeout,
            )
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=model)
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Qwen ASR transcription timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Qwen ASR worker unreachable: {exc}") from exc

        ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if "json" not in ctype:
            return AudioTranscriptionResult(
                text=resp.text.strip(),
                language=language,
                latency_ms=elapsed,
            )

        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeUnavailableError("Invalid JSON response from Qwen ASR worker")
        duration = data.get("duration") or data.get("duration_sec")
        segments = data.get("segments") if isinstance(data.get("segments"), list) else []
        words = data.get("words") if isinstance(data.get("words"), list) else []
        return AudioTranscriptionResult(
            text=str(data.get("text") or ""),
            language=data.get("language") or language,
            duration_sec=float(duration) if duration is not None else None,
            segments=[s for s in segments if isinstance(s, dict)],
            words=[w for w in words if isinstance(w, dict)],
            latency_ms=elapsed,
            metadata={
                k: v
                for k, v in data.items()
                if k not in ("text", "segments", "words", "language", "duration")
            },
        )


class QwenTTSAdapter(BaseHTTPMediaAdapter):
    """OpenAI-compatible HTTP adapter for isolated Qwen3-TTS worker."""

    runtime = "qwen-tts"

    def _default_model_capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(chat=False, generate=True, streaming=False)

    async def synthesize_speech(
        self,
        *,
        model: str,
        text: str,
        voice: str = "default",
        language: str | None = None,
        response_format: str = "wav",
        speed: float | None = None,
        timeout_seconds: float | None = None,
    ) -> AudioSpeechResult:
        clean_fmt = (response_format or "wav").strip().lower()
        payload: dict[str, Any] = {
            "model": model,
            "input": text,
            "voice": voice,
            "response_format": clean_fmt,
        }
        if language:
            payload["language"] = language
        if speed is not None:
            payload["speed"] = speed

        timeout = timeout_seconds or self.default_timeout
        start = time.perf_counter()
        try:
            resp = await self._client.post(
                "/v1/audio/speech", json=payload, timeout=timeout
            )
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=model)
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Qwen TTS synthesis timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Qwen TTS worker unreachable: {exc}") from exc

        ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        default_mime = _AUDIO_MIME_BY_FORMAT.get(clean_fmt, "audio/wav")

        if "json" not in ctype:
            header_dur = resp.headers.get("x-audio-duration-sec")
            dur_val: float | None = None
            if header_dur is not None:
                try:
                    dur_val = float(header_dur)
                except ValueError:
                    dur_val = None
            mime = ctype if ctype.startswith("audio/") else default_mime
            return AudioSpeechResult(
                audio_bytes=resp.content,
                mime_type=mime,
                format=clean_fmt,
                duration_sec=dur_val,
                chars_input=len(text),
                latency_ms=elapsed,
                metadata={"transport": "binary"},
            )

        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeUnavailableError("Invalid JSON response from Qwen TTS worker")
        b64_val = data.get("audio_base64") or data.get("b64_json")
        if not isinstance(b64_val, str) or not b64_val.strip():
            raise RuntimeUnavailableError(
                "Qwen TTS JSON response did not include audio_base64 or b64_json"
            )
        dur = data.get("duration") or data.get("duration_sec")
        mime = str(data.get("mime_type") or default_mime)
        return AudioSpeechResult(
            audio_bytes=decode_base64_payload(b64_val),
            mime_type=mime,
            format=str(data.get("format") or clean_fmt),
            duration_sec=float(dur) if dur is not None else None,
            chars_input=len(text),
            latency_ms=elapsed,
            metadata={k: v for k, v in data.items() if k not in ("audio_base64", "b64_json")},
        )
