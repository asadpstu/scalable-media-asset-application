"""Processing error classification used for retry decisions."""
from __future__ import annotations

from app.core.errors import PermanentProcessingError, ProcessingCancelled, TransientProcessingError


class MediaProcessingError(PermanentProcessingError):
    """A media command or policy check failed; retrying cannot help."""


class WorkerDiskFull(TransientProcessingError):
    """The worker's scratch disk filled up mid-job: retry (temp space is freed, another worker may run it)."""


class PipelineCancelled(ProcessingCancelled):
    """A user cancellation or tenant enforcement was observed at a checkpoint."""


__all__ = ["MediaProcessingError", "PipelineCancelled", "PermanentProcessingError", "TransientProcessingError",
           "WorkerDiskFull"]
