from datetime import datetime, timedelta, timezone

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache

from airquality.models import AirQualityObservation, APIKey, MonitoringLocation


@pytest.fixture(autouse=True)
def clear_cache_before_test():
    cache.clear()
    yield
    cache.clear()


def _seed_sample_observations():
    delhi = MonitoringLocation.objects.create(
        slug='delhi',
        name='Delhi Central',
        city='Delhi',
        country='India',
        latitude=28.6139,
        longitude=77.2090,
        area_type='industrial',
    )
    zurich = MonitoringLocation.objects.create(
        slug='zurich',
        name='Zurich Central',
        city='Zurich',
        country='Switzerland',
        latitude=47.3769,
        longitude=8.5417,
        area_type='residential',
    )
    base = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
    AirQualityObservation.objects.create(
        location=delhi,
        observed_at=base,
        source='open_meteo',
        is_demo=False,
        pm25=95.0,
        pm10=140.0,
        no2=45.0,
        cpcb_aqi=217,
        cpcb_category='Poor',
        dominant_pollutant='PM2.5',
        temperature_c=18.5,
        humidity_pct=62.0,
        wind_speed_ms=1.8,
    )
    AirQualityObservation.objects.create(
        location=delhi,
        observed_at=base + timedelta(hours=1),
        source='open_meteo',
        is_demo=False,
        pm25=105.0,
        pm10=160.0,
        no2=50.0,
        cpcb_aqi=250,
        cpcb_category='Poor',
        dominant_pollutant='PM2.5',
        temperature_c=19.0,
        humidity_pct=60.0,
        wind_speed_ms=2.0,
    )
    AirQualityObservation.objects.create(
        location=zurich,
        observed_at=base + timedelta(hours=1),
        source='open_meteo',
        is_demo=False,
        pm25=8.0,
        pm10=14.0,
        no2=15.0,
        cpcb_aqi=19,
        cpcb_category='Good',
        dominant_pollutant='NO2',
        temperature_c=6.0,
        humidity_pct=70.0,
        wind_speed_ms=3.5,
    )
    # Demo record should be excluded unless include_demo=true.
    AirQualityObservation.objects.create(
        location=zurich,
        observed_at=base + timedelta(hours=2),
        source='legacy_csv',
        is_demo=True,
        pm25=180.0,
        cpcb_aqi=346,
        cpcb_category='Very Poor',
        dominant_pollutant='PM2.5',
    )
    return delhi, zurich


@pytest.mark.django_db
def test_openapi_docs_and_health_endpoint(client):
    _seed_sample_observations()

    schema_resp = client.get('/api/v1/openapi.json')
    assert schema_resp.status_code == 200
    schema = schema_resp.json()
    assert schema['info']['version'] == '1.0.0'
    assert '/api/v1/observations/latest' in schema['paths']
    assert '/api/v1/sensors/ingest' in schema['paths']

    docs_resp = client.get('/api/v1/docs')
    assert docs_resp.status_code == 200

    health = client.get('/api/v1/health')
    assert health.status_code == 200
    payload = health.json()
    assert payload['status'] == 'ok'
    assert payload['database'] == 'ok'
    assert payload['cache'] == 'ok'
    assert payload['active_locations'] == 2


@pytest.mark.django_db
def test_jwt_and_api_key_authentication_lifecycle(client):
    reg = client.post(
        '/api/v1/auth/register',
        data={'username': 'apiuser', 'password': 'Str0ngApiPass!99', 'email': 'api@example.com'},
        content_type='application/json',
    )
    assert reg.status_code == 201
    tokens = reg.json()
    assert tokens['token_type'] == 'bearer'

    # Duplicate register fails with 409.
    dup = client.post(
        '/api/v1/auth/register',
        data={'username': 'apiuser', 'password': 'Str0ngApiPass!99'},
        content_type='application/json',
    )
    assert dup.status_code == 409

    # Unauthenticated /me fails.
    assert client.get('/api/v1/auth/me').status_code == 401

    # Bearer JWT works.
    me = client.get('/api/v1/auth/me', HTTP_AUTHORIZATION=f"Bearer {tokens['access_token']}")
    assert me.status_code == 200
    assert me.json()['username'] == 'apiuser'

    # Refresh token rotates pair; access token cannot be used on /refresh.
    bad_refresh = client.post(
        '/api/v1/auth/token/refresh',
        data={'refresh_token': tokens['access_token']},
        content_type='application/json',
    )
    assert bad_refresh.status_code == 401

    refreshed = client.post(
        '/api/v1/auth/token/refresh',
        data={'refresh_token': tokens['refresh_token']},
        content_type='application/json',
    )
    assert refreshed.status_code == 200
    new_access = refreshed.json()['access_token']

    # API key creation stores SHA-256 hash only, never plaintext.
    key_resp = client.post(
        '/api/v1/auth/api-keys',
        data={'name': 'rooftop-sensor'},
        content_type='application/json',
        HTTP_AUTHORIZATION=f'Bearer {new_access}',
    )
    assert key_resp.status_code == 201
    raw_key = key_resp.json()['key']
    key_id = key_resp.json()['id']
    stored = APIKey.objects.get(id=key_id)
    assert stored.key_hash != raw_key
    assert raw_key.startswith(stored.prefix)

    # API key authenticates X-API-Key requests.
    me_via_key = client.get('/api/v1/auth/me', HTTP_X_API_KEY=raw_key)
    assert me_via_key.status_code == 200
    assert me_via_key.json()['username'] == 'apiuser'

    # Revoking key immediately blocks further calls.
    del_resp = client.delete(
        f'/api/v1/auth/api-keys/{key_id}',
        HTTP_AUTHORIZATION=f'Bearer {new_access}',
    )
    assert del_resp.status_code == 204
    assert client.get('/api/v1/auth/me', HTTP_X_API_KEY=raw_key).status_code == 401


@pytest.mark.django_db
def test_observations_endpoints_demo_filter_cache_and_invalidation(client):
    _seed_sample_observations()
    user = User.objects.create_user(username='ingester', password='Str0ngApiPass!99')
    tok_resp = client.post(
        '/api/v1/auth/token',
        data={'username': 'ingester', 'password': 'Str0ngApiPass!99'},
        content_type='application/json',
    )
    jwt_token = tok_resp.json()['access_token']

    # First call -> MISS; second call -> HIT.
    r1 = client.get('/api/v1/observations/latest')
    assert r1.status_code == 200
    assert r1['X-Cache'] == 'MISS'
    latest = r1.json()
    assert len(latest) == 2
    by_slug = {item['location_slug']: item for item in latest}
    assert by_slug['zurich']['cpcb_aqi'] == 19  # Demo 346 excluded by default.

    r2 = client.get('/api/v1/observations/latest')
    assert r2.status_code == 200
    assert r2['X-Cache'] == 'HIT'

    # include_demo=true exposes demo row cleanly labeled.
    r_demo = client.get('/api/v1/observations/latest?include_demo=true')
    assert r_demo.status_code == 200
    demo_by_slug = {item['location_slug']: item for item in r_demo.json()}
    assert demo_by_slug['zurich']['is_demo'] is True
    assert demo_by_slug['zurich']['cpcb_aqi'] == 346

    # Hourly and daily history.
    hist_h = client.get('/api/v1/observations/history?city=delhi&granularity=hourly')
    assert hist_h.status_code == 200
    assert hist_h.json()['count'] == 2

    hist_d = client.get('/api/v1/observations/history?city=delhi&granularity=daily')
    assert hist_d.status_code == 200
    assert hist_d.json()['count'] == 1
    assert hist_d.json()['aggregates'][0]['cpcb_aqi_max'] == 250

    # Multi-location compare.
    cmp_resp = client.get('/api/v1/observations/compare?cities=delhi,zurich')
    assert cmp_resp.status_code == 200
    assert len(cmp_resp.json()) == 2

    # Sensor ingestion invalidates versioned cache in O(1).
    ingest_resp = client.post(
        '/api/v1/sensors/ingest',
        data={
            'readings': [
                {
                    'location_slug': 'zurich',
                    'observed_at': '2026-12-27T13:00:00Z',
                    'pm25': 30.0,
                    'pm10': 50.0,
                    'no2': 20.0,
                }
            ]
        },
        content_type='application/json',
        HTTP_AUTHORIZATION=f'Bearer {jwt_token}',
    )
    assert ingest_resp.status_code == 201
    assert ingest_resp.json()['records_inserted'] == 1

    r3 = client.get('/api/v1/observations/latest')
    assert r3.status_code == 200
    assert r3['X-Cache'] == 'MISS'
    updated_zurich = {i['location_slug']: i for i in r3.json()}['zurich']
    assert updated_zurich['cpcb_aqi'] == 50


@pytest.mark.django_db
def test_rate_limiting_enforces_429_with_headers(client, settings, monkeypatch):
    settings.RATE_LIMIT_ENABLED = True
    settings.RATE_LIMITS = {**settings.RATE_LIMITS, 'auth': 3, 'health': 4}

    # Pin clock so sliding-window math is deterministic with zero wall-clock drift.
    current_ts = {'value': 1_700_000_000.0}
    monkeypatch.setattr('airquality.api.ratelimit.time.time', lambda: current_ts['value'])

    # Test rate-limit headers on error responses (401) and 429 enforcement on auth scope.
    for i in range(3):
        resp = client.post(
            '/api/v1/auth/token',
            data={'username': 'nobody', 'password': 'bad'},
            content_type='application/json',
        )
        assert resp.status_code == 401
        assert resp['X-RateLimit-Limit'] == '3'
        assert resp['X-RateLimit-Remaining'] == str(3 - (i + 1))

    blocked = client.post(
        '/api/v1/auth/token',
        data={'username': 'nobody', 'password': 'bad'},
        content_type='application/json',
    )
    assert blocked.status_code == 429
    assert int(blocked['Retry-After']) >= 1
    assert blocked['X-RateLimit-Remaining'] == '0'

    # Advancing half-way into the next window decays previous bucket weight (3 * 0.5 < 3), allowing requests again.
    current_ts['value'] += 90.0
    for _ in range(4):
        ok = client.get('/api/v1/health')
        assert ok.status_code == 200
    assert client.get('/api/v1/health').status_code == 429


@pytest.mark.django_db
def test_aqi_calculator_and_legacy_classify_api(client):
    aqi_resp = client.get('/api/v1/aqi/calculate?pm25=75&pm10=80&no2=30')
    assert aqi_resp.status_code == 200
    assert aqi_resp.json()['cpcb_aqi'] == 150
    assert aqi_resp.json()['cpcb_category'] == 'Moderate'
    assert aqi_resp.json()['is_official_criteria'] is True

    User.objects.create_user(username='mluser', password='Str0ngApiPass!99')
    tok = client.post(
        '/api/v1/auth/token',
        data={'username': 'mluser', 'password': 'Str0ngApiPass!99'},
        content_type='application/json',
    ).json()['access_token']

    cls_resp = client.post(
        '/api/v1/classify',
        data={'city': 'Delhi', 'co': 950, 'no2': 65, 'so2': 45, 'o3': 18, 'pm25': 120, 'pm10': 190},
        content_type='application/json',
        HTTP_AUTHORIZATION=f'Bearer {tok}',
    )
    assert cls_resp.status_code == 200
    body = cls_resp.json()
    assert body['predicted_area_type'] in ('Industrial', 'Residential')
    assert body['is_legacy_reference_metrics'] is True
