from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from asgiref.sync import sync_to_async
from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse, StreamingHttpResponse

from airquality.models import AirQualityObservation, AlertEvent

from .auth import authenticate_http_request

logger = logging.getLogger('airquality.api.stream')

REDIS_LIVE_CHANNEL = 'airquality:live_events'


@dataclass(eq=False)
class _Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[dict[str, Any]]
    event_types: set[str]
    city_slug: str | None = None
    user_id: int | None = None


class LiveEventBroker:
    """Thread-safe in-process pub/sub broker with optional Redis Pub/Sub fan-out."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[_Subscriber] = set()
        self._counter = 0

    def subscribe(
        self,
        event_types: set[str],
        city_slug: str | None = None,
        user_id: int | None = None,
    ) -> _Subscriber:
        loop = asyncio.get_running_loop()
        sub = _Subscriber(
            loop=loop,
            queue=asyncio.Queue(maxsize=256),
            event_types=event_types,
            city_slug=city_slug,
            user_id=user_id,
        )
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: _Subscriber) -> None:
        with self._lock:
            self._subscribers.discard(sub)

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._counter += 1
            event_id = self._counter
            subscribers = list(self._subscribers)

        envelope = {
            'id': event_id,
            'event': event_type,
            'data': payload,
            'published_at': int(time.time()),
        }

        for sub in subscribers:
            if event_type not in sub.event_types:
                continue
            if sub.city_slug and payload.get('location_slug') != sub.city_slug:
                continue
            if sub.user_id is not None and payload.get('user_id') not in (None, sub.user_id):
                continue

            def _enqueue(q: asyncio.Queue = sub.queue, item: dict[str, Any] = envelope) -> None:
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(item)

            try:
                sub.loop.call_soon_threadsafe(_enqueue)
            except RuntimeError:
                self.unsubscribe(sub)

        if settings.REDIS_URL:
            self._publish_redis(envelope)

    def _publish_redis(self, envelope: dict[str, Any]) -> None:
        try:
            import redis

            client = redis.Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1.0)
            client.publish(REDIS_LIVE_CHANNEL, json.dumps(envelope, default=str))
            client.close()
        except Exception as exc:
            logger.debug('Redis live event publish skipped: %s', exc)


live_broker = LiveEventBroker()


def format_sse(event_name: str, data: Any, event_id: str | int | None = None) -> bytes:
    """Format a payload according to the Server-Sent Events (SSE) wire specification."""
    lines: list[str] = []
    if event_id is not None:
        lines.append(f'id: {event_id}')
    lines.append(f'event: {event_name}')
    serialized = json.dumps(data, default=str)
    lines.append(f'data: {serialized}')
    return ('\n'.join(lines) + '\n\n').encode('utf-8')


def serialize_observation(obs: AirQualityObservation) -> dict[str, Any]:
    return {
        'id': obs.id,
        'location_slug': obs.location.slug,
        'city': obs.location.city,
        'observed_at': obs.observed_at.isoformat(),
        'source': obs.source,
        'is_forecast': obs.is_forecast,
        'is_demo': obs.is_demo,
        'pm25': obs.pm25,
        'pm10': obs.pm10,
        'no2': obs.no2,
        'so2': obs.so2,
        'o3': obs.o3,
        'co_mg_m3': obs.co_mg_m3,
        'temperature_c': obs.temperature_c,
        'humidity_pct': obs.humidity_pct,
        'wind_speed_ms': obs.wind_speed_ms,
        'wind_direction_deg': obs.wind_direction_deg,
        'surface_pressure_hpa': obs.surface_pressure_hpa,
        'precipitation_mm': obs.precipitation_mm,
        'cpcb_aqi': obs.cpcb_aqi,
        'cpcb_category': obs.cpcb_category,
        'dominant_pollutant': obs.dominant_pollutant,
        'aqi_subindices': obs.aqi_subindices,
        'aqi_is_official_criteria': obs.aqi_is_official_criteria,
        'aqi_basis': obs.aqi_basis,
        'quality_status': obs.quality_status,
        'quality_flags': obs.quality_flags,
        'completeness_score': obs.completeness_score,
    }


def _fetch_latest_snapshot(city_slug: str | None, include_demo: bool) -> list[dict[str, Any]]:
    qs = AirQualityObservation.objects.select_related('location').filter(
        is_forecast=False,
        location__is_active=True,
    )
    if not include_demo:
        qs = qs.filter(is_demo=False)
    if city_slug:
        qs = qs.filter(location__slug=city_slug)

    seen_locations: set[int] = set()
    snapshot: list[dict[str, Any]] = []
    for obs in qs.order_by('-observed_at', '-id')[:250]:
        if obs.location_id in seen_locations:
            continue
        seen_locations.add(obs.location_id)
        snapshot.append(serialize_observation(obs))
    return snapshot


def _fetch_recent_alerts(user_id: int, city_slug: str | None) -> list[dict[str, Any]]:
    qs = AlertEvent.objects.select_related('location', 'rule').filter(rule__user_id=user_id)
    if city_slug:
        qs = qs.filter(location__slug=city_slug)
    return [
        {
            'id': ev.id,
            'rule_id': ev.rule_id,
            'location_slug': ev.location.slug,
            'city': ev.location.city,
            'observed_at': ev.observed_at.isoformat(),
            'metric': ev.metric,
            'observed_value': ev.observed_value,
            'threshold': ev.threshold,
            'message': ev.message,
            'acknowledged': ev.acknowledged,
            'triggered_at': ev.triggered_at.isoformat(),
        }
        for ev in qs.order_by('-triggered_at')[:20]
    ]


async def sse_observations_stream(request: HttpRequest) -> HttpResponse:
    """Async SSE stream yielding an initial latest-observations snapshot and live updates."""
    city_slug = request.GET.get('city', '').strip() or None
    include_demo = request.GET.get('include_demo', 'false').lower() in {'1', 'true', 'yes'}
    max_events_raw = request.GET.get('max_events', '').strip()
    max_events = int(max_events_raw) if max_events_raw.isdigit() else None
    heartbeat_seconds = float(request.GET.get('heartbeat', '15'))

    async def event_generator() -> AsyncIterator[bytes]:
        sub = live_broker.subscribe({'observation'}, city_slug=city_slug)
        emitted = 0
        is_wsgi = request.META.get('SERVER_SOFTWARE', '').startswith('WSGIServer')
        effective_max = max_events if max_events is not None else (1 if is_wsgi else None)
        try:
            snapshot = await sync_to_async(_fetch_latest_snapshot)(city_slug, include_demo)
            yield format_sse('snapshot', {'count': len(snapshot), 'observations': snapshot}, event_id='snapshot-0')
            emitted += 1
            if effective_max is not None and emitted >= effective_max:
                return

            while True:
                try:
                    event = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat_seconds)
                    if not include_demo and event['data'].get('is_demo'):
                        continue
                    yield format_sse(event['event'], event['data'], event_id=event['id'])
                    emitted += 1
                    if effective_max is not None and emitted >= effective_max:
                        return
                except asyncio.TimeoutError:
                    yield b': keepalive\n\n'
        finally:
            live_broker.unsubscribe(sub)

    response = StreamingHttpResponse(event_generator(), content_type='text/event-stream')
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response


async def sse_alerts_stream(request: HttpRequest) -> HttpResponse:
    """Authenticated async SSE stream yielding user alert events in real time."""
    user = await sync_to_async(authenticate_http_request)(request)
    if user is None:
        return JsonResponse({'detail': 'Authentication required for live alert stream.'}, status=401)

    city_slug = request.GET.get('city', '').strip() or None
    max_events_raw = request.GET.get('max_events', '').strip()
    max_events = int(max_events_raw) if max_events_raw.isdigit() else None
    heartbeat_seconds = float(request.GET.get('heartbeat', '15'))

    async def event_generator() -> AsyncIterator[bytes]:
        sub = live_broker.subscribe({'alert'}, city_slug=city_slug, user_id=user.id)
        emitted = 0
        is_wsgi = request.META.get('SERVER_SOFTWARE', '').startswith('WSGIServer')
        effective_max = max_events if max_events is not None else (1 if is_wsgi else None)
        try:
            alerts = await sync_to_async(_fetch_recent_alerts)(user.id, city_slug)
            yield format_sse('snapshot', {'count': len(alerts), 'alerts': alerts}, event_id='alerts-0')
            emitted += 1
            if effective_max is not None and emitted >= effective_max:
                return

            while True:
                try:
                    event = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat_seconds)
                    yield format_sse(event['event'], event['data'], event_id=event['id'])
                    emitted += 1
                    if effective_max is not None and emitted >= effective_max:
                        return
                except asyncio.TimeoutError:
                    yield b': keepalive\n\n'
        finally:
            live_broker.unsubscribe(sub)

    response = StreamingHttpResponse(event_generator(), content_type='text/event-stream')
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response
