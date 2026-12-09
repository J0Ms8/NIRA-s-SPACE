from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from app.inference.schemas import (
    AdapterCapabilities,
    EmbeddingRequest,
    EmbeddingResponse,
    GenerationRequest,
    GenerationResponse,
    ModelInfo,
    RerankRequest,
    RerankResponse,
    RuntimeHealth,
    StreamChunk,
)


class InferenceAdapter(ABC):
    """Provider-agnostic contract implemented by OllamaAdapter, VLLMAdapter, and RAG adapters."""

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

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        raise NotImplementedError(
            f"Runtime adapter '{type(self).__name__}' does not implement embed()"
        )

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        raise NotImplementedError(
            f"Runtime adapter '{type(self).__name__}' does not implement rerank()"
        )

    @abstractmethod
    async def close(self) -> None: ...
