"""Fail-open, redacted MLflow span tracing helpers for Twiggy Genie (M9.1 Stage 3).

Design invariants:
- Zero overhead when `MLFLOW_ENABLED=false` or tracking server is unreachable.
- Never enables blind `mlflow.langchain.autolog()` alongside manual spans (zero duplicate spans).
- Every input, output, and attribute is recursively redacted before export.
- Strictly fail-open: tracing exceptions never break agent turns, MCP calls, or policy checks.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any

from app.observability.mlflow_setup import is_mlflow_active
from app.observability.redaction import pseudonymize_user_id, redact_payload


class _NoOpSpan:
    def set_inputs(self, inputs: Any) -> None:
        _ = inputs

    def set_outputs(self, outputs: Any) -> None:
        _ = outputs

    def set_attribute(self, key: str, value: Any) -> None:
        _ = (key, value)

    def set_attributes(self, attributes: dict[str, Any]) -> None:
        _ = attributes


class _SafeSpanWrapper:
    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def set_inputs(self, inputs: Any) -> None:
        with suppress(Exception):
            self._inner.set_inputs(redact_payload(inputs))

    def set_outputs(self, outputs: Any) -> None:
        with suppress(Exception):
            self._inner.set_outputs(redact_payload(outputs))

    def set_attribute(self, key: str, value: Any) -> None:
        with suppress(Exception):
            self._inner.set_attribute(key, redact_payload(value))

    def set_attributes(self, attributes: dict[str, Any]) -> None:
        with suppress(Exception):
            self._inner.set_attributes(redact_payload(attributes))


_NOOP_SPAN = _NoOpSpan()


@contextmanager
def traced_span(
    name: str,
    *,
    span_type: str = "UNKNOWN",
    inputs: dict[str, Any] | None = None,
    attributes: dict[str, Any] | None = None,
) -> Iterator[_NoOpSpan | _SafeSpanWrapper]:
    if not is_mlflow_active():
        yield _NOOP_SPAN
        return

    cm: Any = None
    wrapper: _NoOpSpan | _SafeSpanWrapper = _NOOP_SPAN
    try:
        import mlflow

        cm = mlflow.start_span(
            name=name,
            span_type=span_type,
            attributes=redact_payload(attributes) if attributes else None,
        )
        raw_span = cm.__enter__()
        wrapper = _SafeSpanWrapper(raw_span)
        if inputs is not None:
            wrapper.set_inputs(inputs)
    except Exception:
        cm = None
        wrapper = _NOOP_SPAN

    exc_info: tuple[Any, Any, Any] = (None, None, None)
    try:
        yield wrapper
    except BaseException as exc:
        exc_info = (type(exc), exc, exc.__traceback__)
        raise
    finally:
        if cm is not None:
            with suppress(Exception):
                cm.__exit__(*exc_info)


def update_trace_metadata(
    *,
    session_id: str | None = None,
    user_id: object | None = None,
    tags: dict[str, str] | None = None,
    model_id: str | None = None,
) -> None:
    if not is_mlflow_active():
        return
    try:
        import mlflow

        kwargs: dict[str, Any] = {}
        if session_id is not None:
            kwargs["session_id"] = session_id
        if user_id is not None:
            kwargs["user"] = pseudonymize_user_id(user_id)
        if tags:
            kwargs["tags"] = tags
        if model_id is not None:
            kwargs["model_id"] = model_id
        if kwargs:
            mlflow.update_current_trace(**kwargs)
    except Exception:
        pass


def get_trace_propagation_headers() -> dict[str, str]:
    if not is_mlflow_active():
        return {}
    try:
        from mlflow.tracing import get_tracing_context_headers_for_http_request

        headers = get_tracing_context_headers_for_http_request()
        return {str(k): str(v) for k, v in headers.items()} if headers else {}
    except Exception:
        return {}


@contextmanager
def restore_trace_context_from_headers(headers: dict[str, str]) -> Iterator[None]:
    if not is_mlflow_active():
        yield
        return
    lower = {k.lower(): v for k, v in headers.items()}
    if "traceparent" not in lower:
        yield
        return
    cm: Any = None
    try:
        from mlflow.tracing import set_tracing_context_from_http_request_headers

        cm = set_tracing_context_from_http_request_headers(lower)
        cm.__enter__()
    except Exception:
        cm = None
    try:
        yield
    finally:
        if cm is not None:
            with suppress(Exception):
                cm.__exit__(None, None, None)


def get_last_trace_id() -> str | None:
    if not is_mlflow_active():
        return None
    try:
        import mlflow

        tid = mlflow.get_last_active_trace_id()
        return str(tid) if tid else None
    except Exception:
        return None
