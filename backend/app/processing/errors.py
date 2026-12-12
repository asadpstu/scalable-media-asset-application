"""Processing error classification used for retry decisions."""
from __future__ import annotations

from app.core.errors import PermanentProcessingError, ProcessingCancelled, TransientProcessingError


class MediaProcessingError(PermanentProcessingError):
    """A media command or policy check failed; retrying cannot help."""


class PipelineCancelled(ProcessingCancelled):
    """A user cancellation or tenant enforcement was observed at a checkpoint."""


__all__ = ["MediaProcessingError", "PipelineCancelled", "PermanentProcessingError", "TransientProcessingError"]
