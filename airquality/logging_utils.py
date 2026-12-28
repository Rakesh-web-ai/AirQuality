from __future__ import annotations

import contextvars
import json
import logging
import time
import uuid
from datetime import datetime, timezone

from asgiref.sync import iscoroutinefunction
from django.utils.decorators import sync_and_async_middleware

_request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar('request_id', default='-')
http_logger = logging.getLogger('airquality.http')


class RequestIdFilter(logging.Filter):
    """Attach active request_id from contextvars to every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id_ctx.get()
        return True


class JsonFormatter(logging.Formatter):
    """Structured single-line JSON log formatter for production and containers."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            'timestamp': datetime.now(timezone.utc).isoformat(),
            'level': record.levelname,
            'logger': record.name,
            'request_id': getattr(record, 'request_id', '-'),
            'message': record.getMessage(),
        }
        if record.exc_info:
            payload['exception'] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


@sync_and_async_middleware
def RequestLoggingMiddleware(get_response):
    """Async-safe HTTP middleware assigning X-Request-ID and logging latency."""
    if iscoroutinefunction(get_response):

        async def async_middleware(request):
            req_id = (request.headers.get('X-Request-ID') or uuid.uuid4().hex[:12]).strip()
            token = _request_id_ctx.set(req_id)
            start = time.perf_counter()
            try:
                response = await get_response(request)
                duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
                response['X-Request-ID'] = req_id
                http_logger.info(
                    '%s %s -> %s (%.2fms)',
                    request.method,
                    request.path,
                    response.status_code,
                    duration_ms,
                )
                return response
            finally:
                _request_id_ctx.reset(token)

        return async_middleware

    def sync_middleware(request):
        req_id = (request.headers.get('X-Request-ID') or uuid.uuid4().hex[:12]).strip()
        token = _request_id_ctx.set(req_id)
        start = time.perf_counter()
        try:
            response = get_response(request)
            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            response['X-Request-ID'] = req_id
            http_logger.info(
                '%s %s -> %s (%.2fms)',
                request.method,
                request.path,
                response.status_code,
                duration_ms,
            )
            return response
        finally:
            _request_id_ctx.reset(token)

    return sync_middleware
