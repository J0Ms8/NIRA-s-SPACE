from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from app.inference.schemas import (
    AdapterCapabilities,
    GenerationRequest,
    GenerationResponse,
    ModelInfo,
    RuntimeHealth,
    StreamChunk,
)


class InferenceAdapter(ABC):
    """Provider-agnostic contract implemented by OllamaAdapter, VLLMAdapter, and future runtimes."""

    @abstractmethod
    def get_capabilities(self) -> AdapterCapabilities: ...

    @abstractmethod
    async def health_check(self) -> RuntimeHealth: ...

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]: ...

    @abstractmethod
    async def get_model_info(self, model_name: str) -> ModelInfo: ...

    @abstractmethod
    async def generate(self, request: GenerationRequest) -> GenerationResponse: ...

    @abstractmethod
    def generate_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]: ...

    @abstractmethod
    async def chat(self, request: GenerationRequest) -> GenerationResponse: ...

    @abstractmethod
    def chat_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]: ...

    @abstractmethod
    async def close(self) -> None: ...
