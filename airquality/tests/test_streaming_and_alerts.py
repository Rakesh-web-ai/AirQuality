import asyncio
from datetime import datetime, timezone

import pytest
from asgiref.sync import sync_to_async
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import AsyncClient

from airquality.api.auth import create_token_pair
from airquality.api.stream import live_broker
from airquality.models import AirQualityObservation, AlertEvent, MonitoringLocation


@pytest.fixture(autouse=True)
def clear_cache_before_test():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
def test_alert_rules_trigger_on_sensor_ingest_and_acknowledge(client):
    loc = MonitoringLocation.objects.create(
        slug='delhi',
        name='Delhi Central',
        city='Delhi',
        country='India',
        latitude=28.6139,
        longitude=77.2090,
    )
    User.objects.create_user(username='alertuser', password='Str0ngApiPass!99')
    token = client.post(
        '/api/v1/auth/token',
        data={'username': 'alertuser', 'password': 'Str0ngApiPass!99'},
        content_type='application/json',
    ).json()['access_token']
    headers = {'HTTP_AUTHORIZATION': f'Bearer {token}'}

    rule_resp = client.post(
        '/api/v1/alerts/rules',
        data={'location_slug': loc.slug, 'metric': 'cpcb_aqi', 'threshold': 150.0},
        content_type='application/json',
        **headers,
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()['id']

    # Ingest high-pollution sensor observation -> breaches 150 AQI threshold.
    ingest_resp = client.post(
        '/api/v1/sensors/ingest',
        data={
            'readings': [
                {
                    'location_slug': 'delhi',
                    'observed_at': '2026-12-28T10:00:00Z',
                    'pm25': 120.0,
                    'pm10': 200.0,
                    'no2': 80.0,
                }
            ]
        },
        content_type='application/json',
        **headers,
    )
    assert ingest_resp.status_code == 201

    events_resp = client.get('/api/v1/alerts/events?unacknowledged_only=true', **headers)
    assert events_resp.status_code == 200
    events = events_resp.json()
    assert len(events) == 1
    assert events[0]['rule_id'] == rule_id
    assert events[0]['observed_value'] >= 200

    ack_resp = client.post(f"/api/v1/alerts/events/{events[0]['id']}/acknowledge", **headers)
    assert ack_resp.status_code == 200
    assert ack_resp.json()['acknowledged'] is True
    assert AlertEvent.objects.filter(acknowledged=False).count() == 0

    del_resp = client.delete(f'/api/v1/alerts/rules/{rule_id}', **headers)
    assert del_resp.status_code == 204


@pytest.mark.django_db(transaction=True)
def test_sse_observations_and_alerts_streams():
    async def _run():
        def _setup():
            loc = MonitoringLocation.objects.create(
                slug='mumbai',
                name='Mumbai Central',
                city='Mumbai',
                country='India',
                latitude=19.0760,
                longitude=72.8777,
            )
            AirQualityObservation.objects.create(
                location=loc,
                observed_at=datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc),
                source='open_meteo',
                is_demo=False,
                pm25=55.0,
                cpcb_aqi=92,
                cpcb_category='Satisfactory',
                dominant_pollutant='PM2.5',
            )
            user = User.objects.create_user(username='sseuser', password='Str0ngApiPass!99')
            return create_token_pair(user)['access_token']

        token = await sync_to_async(_setup)()
        async_client = AsyncClient()

        # Observations SSE stream yields initial snapshot frame.
        obs_stream = await async_client.get('/api/v1/stream/observations/?max_events=1')
        assert obs_stream.status_code == 200
        assert obs_stream['Content-Type'] == 'text/event-stream'
        chunks = [chunk async for chunk in obs_stream.streaming_content]
        body = b''.join(chunks).decode('utf-8')
        assert 'event: snapshot' in body
        assert 'mumbai' in body

        # Alerts SSE stream requires auth.
        unauth_alerts = await async_client.get('/api/v1/stream/alerts/?max_events=1')
        assert unauth_alerts.status_code == 401

        auth_alerts = await async_client.get(f'/api/v1/stream/alerts/?token={token}&max_events=1')
        assert auth_alerts.status_code == 200
        alert_chunks = [chunk async for chunk in auth_alerts.streaming_content]
        assert 'event: snapshot' in b''.join(alert_chunks).decode('utf-8')

        # Live broker delivers real-time observation events to active async subscribers.
        sub = live_broker.subscribe({'observation'}, city_slug='mumbai')
        try:
            live_broker.publish('observation', {'location_slug': 'mumbai', 'cpcb_aqi': 135})
            delivered = await sub.queue.get()
            assert delivered['event'] == 'observation'
            assert delivered['data']['cpcb_aqi'] == 135
        finally:
            live_broker.unsubscribe(sub)

    asyncio.run(_run())
