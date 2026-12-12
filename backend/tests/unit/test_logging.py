"""Non-blocking structured logging keeps request correlation and tracebacks."""
import json
import logging
import logging.handlers
import queue

from app.core.context import request_id_var, tenant_id_var
from app.core.logging import JsonFormatter, _ContextQueueHandler, _DroppingQueue


def _emit_through_queue(emit) -> dict:
    records: queue.Queue = queue.Queue()
    logger = logging.getLogger("test.async")
    logger.handlers[:] = [_ContextQueueHandler(records)]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    emit(logger)
    return json.loads(JsonFormatter("svc", "test").format(records.get_nowait()))


def test_context_is_captured_on_the_calling_thread():
    tokens = [request_id_var.set("req-1"), tenant_id_var.set("tenant-1")]
    try:
        payload = _emit_through_queue(lambda log: log.info("hello %s", "world", extra={"route": "/x"}))
    finally:
        request_id_var.reset(tokens[0])
        tenant_id_var.reset(tokens[1])
    # formatted later, on the writer thread, after the context has been reset
    assert payload["message"] == "hello world"
    assert payload["request_id"] == "req-1"
    assert payload["tenant_id"] == "tenant-1"
    assert payload["route"] == "/x"


def test_tracebacks_survive_the_queue_and_are_redacted():
    def emit(log):
        try:
            raise RuntimeError("password=hunter2")
        except RuntimeError:
            log.exception("failed")

    payload = _emit_through_queue(emit)
    assert "RuntimeError" in payload["exception"]
    assert "hunter2" not in payload["exception"]


def test_a_full_queue_drops_instead_of_blocking():
    bounded = _DroppingQueue(maxsize=1)
    bounded.put_nowait("a")
    bounded.put_nowait("b")  # would raise queue.Full (and block a request) otherwise
    assert bounded.qsize() == 1


def test_access_log_sampling_keeps_failures_and_slow_requests(monkeypatch):
    from app.api.middleware import RequestContextMiddleware

    middleware = RequestContextMiddleware(app=None)  # type: ignore[arg-type]
    middleware.sample_rate = 0.0
    middleware.slow_request_seconds = 0.5
    assert middleware._should_log(500, 0.01)
    assert middleware._should_log(404, 0.01)
    assert middleware._should_log(200, 0.6)
    assert not middleware._should_log(200, 0.01)
    middleware.sample_rate = 1.0
    assert middleware._should_log(200, 0.01)


def test_one_log_line_is_bounded_however_large_the_message(capsys):
    """A runaway message or traceback is clipped before formatting: never gigabytes in a worker."""
    import logging as stdlib_logging

    from app.core.logging import MAX_FIELD_CHARS, JsonFormatter, clip

    huge = "token=abc " + "x" * 5_000_000
    clipped = clip(huge)
    assert len(clipped) < MAX_FIELD_CHARS + 100 and "chars truncated" in clipped
    assert clipped.startswith("token=abc") and clipped.endswith("x")
    record = stdlib_logging.makeLogRecord({"msg": huge, "levelname": "INFO", "name": "t", "detail": huge})
    line = JsonFormatter("svc", "test").format(record)
    assert len(line) < 3 * MAX_FIELD_CHARS
    assert "abc" not in line.split("chars truncated")[0], "still redacted after clipping"
    assert clip("short") == "short"
