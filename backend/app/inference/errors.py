class InferenceError(Exception):
    """Base error for NIRA SPACE inference operations."""


class RuntimeUnavailableError(InferenceError):
    """Raised when the inference runtime endpoint is unreachable or offline."""


class ModelNotFoundInRuntimeError(InferenceError):
    """Raised when the requested runtime model does not exist in the target runtime."""


class InferenceTimeoutError(InferenceError):
    """Raised when an inference request exceeds its configured timeout."""


class ModelNotFoundError(InferenceError):
    """Raised when a logical model_id is not registered in NIRA Model Registry."""


class ModelDisabledError(InferenceError):
    """Raised when a requested model is explicitly disabled in the registry."""


class CapabilityMismatchError(InferenceError):
    """Raised when a model lacks required capabilities or input modalities."""

    def __init__(
        self,
        message: str,
        *,
        missing_capabilities: list[str] | None = None,
        missing_modalities: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.missing_capabilities = missing_capabilities or []
        self.missing_modalities = missing_modalities or []


class InvalidInferenceRequestError(InferenceError):
    """Raised when request parameters violate model or system limits."""
