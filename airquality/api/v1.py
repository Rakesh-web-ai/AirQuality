from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd
from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import connection
from django.db.models import Avg, Count, Max
from django.db.models.functions import TruncDay
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import NinjaAPI, Query, Router, Status
from ninja.errors import HttpError

from airquality.models import (
    AirQualityObservation,
    AlertEvent,
    AlertRule,
    APIKey,
    IngestionRun,
    MonitoringLocation,
)
from airquality.pipeline.aqi import compute_cpcb_aqi
from airquality.pipeline.ingest import IngestionPipeline
from airquality.views import _get_legacy_classifier

from .auth import (
    MULTI_AUTH,
    create_api_key_for_user,
    create_token_pair,
    decode_jwt_token,
)
from .cache import cached_json_fetch
from .insights_router import insights_router
from .ml_router import ml_router
from .ratelimit import RateLimitExceeded, apply_rate_limit, attach_rate_limit_headers
from .schemas import (
    APIKeyCreatedOut,
    APIKeyCreateIn,
    APIKeyOut,
    AQICalculateOut,
    AlertEventOut,
    AlertRuleIn,
    AlertRuleOut,
    ClassifyIn,
    ClassifyOut,
    CompareLocationSummaryOut,
    HealthOut,
    HistoryResponseOut,
    IngestionRunOut,
    LocationOut,
    ObservationOut,
    RefreshTokenIn,
    RegisterIn,
    SensorIngestBatchIn,
    SensorIngestResultOut,
    TokenPairOut,
    TokenRequestIn,
    UserOut,
)
from .stream import serialize_observation

User = get_user_model()

api_v1 = NinjaAPI(
    title='Air Quality & Forecasting Platform API',
    version='1.0.0',
    description=(
        'Versioned REST API for real-time CPCB AQI, weather telemetry, '
        'sensor ingestion, alerts, and legacy area-type classification. '
        'Live Server-Sent Events streams are available at '
        '/api/v1/stream/observations/ and /api/v1/stream/alerts/.'
    ),
    docs_url='/docs',
    openapi_url='/openapi.json',
)


@api_v1.exception_handler(RateLimitExceeded)
def handle_rate_limit_exceeded(request, exc: RateLimitExceeded):
    resp = api_v1.create_response(request, {'detail': str(exc)}, status=429)
    resp['Retry-After'] = str(exc.status.reset_in_seconds)
    attach_rate_limit_headers(resp, exc.status)
    return resp


@api_v1.exception_handler(HttpError)
def handle_http_error(request, exc: HttpError):
    resp = api_v1.create_response(request, {'detail': exc.message}, status=exc.status_code)
    attach_rate_limit_headers(resp, getattr(request, '_rate_limit_status', None))
    return resp


def _serialize_location(loc: MonitoringLocation) -> dict[str, Any]:
    return {
        'id': loc.id,
        'slug': loc.slug,
        'name': loc.name,
        'city': loc.city,
        'country': loc.country,
        'latitude': loc.latitude,
        'longitude': loc.longitude,
        'timezone_name': loc.timezone_name,
        'area_type': loc.area_type,
        'location_kind': loc.location_kind,
        'sensor_id': loc.sensor_id,
        'is_active': loc.is_active,
        'is_demo': loc.is_demo,
    }


def _serialize_alert_rule(rule: AlertRule) -> dict[str, Any]:
    return {
        'id': rule.id,
        'location_slug': rule.location.slug,
        'city': rule.location.city,
        'metric': rule.metric,
        'threshold': rule.threshold,
        'is_active': rule.is_active,
        'created_at': rule.created_at,
    }


def _serialize_alert_event(ev: AlertEvent) -> dict[str, Any]:
    return {
        'id': ev.id,
        'rule_id': ev.rule_id,
        'location_slug': ev.location.slug,
        'city': ev.location.city,
        'observed_at': ev.observed_at,
        'metric': ev.metric,
        'observed_value': ev.observed_value,
        'threshold': ev.threshold,
        'message': ev.message,
        'acknowledged': ev.acknowledged,
        'triggered_at': ev.triggered_at,
    }


# -------------------------
# SYSTEM
# -------------------------
system_router = Router(tags=['System'])


@system_router.get('/health', response=HealthOut)
def health_check(request, response: HttpResponse):
    apply_rate_limit(request, response, scope='health')
    db_status = 'ok'
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1;')
    except Exception:
        db_status = 'error'

    cache_status = 'ok'
    try:
        cache.set('health_probe', '1', timeout=5)
        if cache.get('health_probe') != '1':
            cache_status = 'degraded'
    except Exception:
        cache_status = 'error'

    latest_dt = (
        AirQualityObservation.objects.filter(is_forecast=False, is_demo=False)
        .order_by('-observed_at')
        .values_list('observed_at', flat=True)
        .first()
    )
    return {
        'status': 'ok' if db_status == 'ok' else 'degraded',
        'database': db_status,
        'cache': cache_status,
        'latest_observation_at': latest_dt,
        'active_locations': MonitoringLocation.objects.filter(is_active=True).count(),
    }


# -------------------------
# AUTHENTICATION & API KEYS
# -------------------------
auth_router = Router(tags=['Auth'])


@auth_router.post('/register', response={201: TokenPairOut})
def api_register(request, response: HttpResponse, payload: RegisterIn):
    apply_rate_limit(request, response, scope='auth')
    username = payload.username.strip()
    if User.objects.filter(username=username).exists():
        raise HttpError(409, 'Username already exists.')

    user = User(username=username, email=payload.email.strip())
    try:
        validate_password(payload.password, user=user)
    except DjangoValidationError as exc:
        raise HttpError(400, '; '.join(exc.messages))

    user.set_password(payload.password)
    user.save()
    return Status(201, create_token_pair(user))


@auth_router.post('/token', response=TokenPairOut)
def issue_token(request, response: HttpResponse, payload: TokenRequestIn):
    apply_rate_limit(request, response, scope='auth')
    user = authenticate(request, username=payload.username, password=payload.password)
    if user is None or not user.is_active:
        raise HttpError(401, 'Invalid username or password.')
    return create_token_pair(user)


@auth_router.post('/token/refresh', response=TokenPairOut)
def refresh_token(request, response: HttpResponse, payload: RefreshTokenIn):
    apply_rate_limit(request, response, scope='auth_refresh', limit=30)
    user = decode_jwt_token(payload.refresh_token, expected_type='refresh')
    if user is None:
        raise HttpError(401, 'Invalid or expired refresh token.')
    return create_token_pair(user)


@auth_router.get('/me', response=UserOut, auth=MULTI_AUTH)
def current_user(request, response: HttpResponse):
    apply_rate_limit(request, response, scope='auth_me', limit=60)
    user = request.auth
    return {
        'id': user.id,
        'username': user.username,
        'email': user.email,
        'is_staff': user.is_staff,
    }


@auth_router.get('/api-keys', response=list[APIKeyOut], auth=MULTI_AUTH)
def list_api_keys(request, response: HttpResponse):
    apply_rate_limit(request, response, scope='api_keys', limit=60)
    return list(APIKey.objects.filter(user=request.auth).order_by('-created_at'))


@auth_router.post('/api-keys', response={201: APIKeyCreatedOut}, auth=MULTI_AUTH)
def create_api_key(request, response: HttpResponse, payload: APIKeyCreateIn):
    apply_rate_limit(request, response, scope='api_keys_write', limit=20)
    obj, raw_key = create_api_key_for_user(request.auth, payload.name)
    return Status(
        201,
        {
            'id': obj.id,
            'name': obj.name,
            'prefix': obj.prefix,
            'is_active': obj.is_active,
            'last_used_at': obj.last_used_at,
            'created_at': obj.created_at,
            'key': raw_key,
        },
    )


@auth_router.delete('/api-keys/{key_id}', response={204: None}, auth=MULTI_AUTH)
def revoke_api_key(request, response: HttpResponse, key_id: int):
    apply_rate_limit(request, response, scope='api_keys_write', limit=20)
    obj = get_object_or_404(APIKey, id=key_id, user=request.auth)
    obj.is_active = False
    obj.save(update_fields=['is_active'])
    return Status(204, None)


# -------------------------
# LOCATIONS
# -------------------------
locations_router = Router(tags=['Locations'])


@locations_router.get('', response=list[LocationOut])
def list_locations(
    request,
    response: HttpResponse,
    active_only: bool = True,
    include_demo: bool = False,
):
    apply_rate_limit(request, response, scope='public_read', limit=60)

    def _build():
        qs = MonitoringLocation.objects.all()
        if active_only:
            qs = qs.filter(is_active=True)
        if not include_demo:
            qs = qs.filter(is_demo=False)
        return [_serialize_location(loc) for loc in qs.order_by('city', 'name')]

    data, hit = cached_json_fetch(
        'locations_list',
        {'active_only': active_only, 'include_demo': include_demo},
        ttl_seconds=120,
        builder=_build,
    )
    response['X-Cache'] = 'HIT' if hit else 'MISS'
    return data


@locations_router.get('/{slug}', response=LocationOut)
def get_location(request, response: HttpResponse, slug: str):
    apply_rate_limit(request, response, scope='public_read', limit=60)

    def _build():
        loc = get_object_or_404(MonitoringLocation, slug=slug)
        return _serialize_location(loc)

    data, hit = cached_json_fetch(
        'location_detail',
        {'slug': slug},
        ttl_seconds=120,
        builder=_build,
    )
    response['X-Cache'] = 'HIT' if hit else 'MISS'
    return data


# -------------------------
# OBSERVATIONS
# -------------------------
observations_router = Router(tags=['Observations'])


@observations_router.get('/latest', response=list[ObservationOut])
def latest_observations(
    request,
    response: HttpResponse,
    city: str | None = None,
    source: str | None = None,
    include_demo: bool = False,
):
    apply_rate_limit(request, response, scope='public_read', limit=60)

    def _build():
        qs = AirQualityObservation.objects.select_related('location').filter(
            is_forecast=False,
            location__is_active=True,
        )
        if not include_demo:
            qs = qs.filter(is_demo=False)
        if city:
            qs = qs.filter(location__slug=city)
        if source:
            qs = qs.filter(source=source)

        seen_locations: set[int] = set()
        results: list[dict[str, Any]] = []
        for obs in qs.order_by('-observed_at', '-id')[:400]:
            if obs.location_id in seen_locations:
                continue
            seen_locations.add(obs.location_id)
            results.append(serialize_observation(obs))
        return results

    data, hit = cached_json_fetch(
        'observations_latest',
        {'city': city, 'source': source, 'include_demo': include_demo},
        ttl_seconds=60,
        builder=_build,
    )
    response['X-Cache'] = 'HIT' if hit else 'MISS'
    return data


@observations_router.get('/history', response=HistoryResponseOut)
def observation_history(
    request,
    response: HttpResponse,
    city: str,
    start: datetime | None = None,
    end: datetime | None = None,
    granularity: str = 'hourly',
    source: str | None = None,
    include_demo: bool = False,
    include_forecast: bool = False,
    limit: int = Query(default=168, ge=1, le=2000),
):
    apply_rate_limit(request, response, scope='public_read', limit=60)
    if granularity not in {'hourly', 'daily'}:
        raise HttpError(400, "granularity must be 'hourly' or 'daily'.")

    loc = get_object_or_404(MonitoringLocation, slug=city)

    def _build():
        qs = AirQualityObservation.objects.select_related('location').filter(location=loc)
        if not include_demo:
            qs = qs.filter(is_demo=False)
        if not include_forecast:
            qs = qs.filter(is_forecast=False)
        if source:
            qs = qs.filter(source=source)
        if start:
            qs = qs.filter(observed_at__gte=start)
        if end:
            qs = qs.filter(observed_at__lte=end)

        loc_payload = _serialize_location(loc)
        if granularity == 'daily':
            buckets = list(
                qs.annotate(day=TruncDay('observed_at'))
                .values('day')
                .annotate(
                    cpcb_aqi_avg=Avg('cpcb_aqi'),
                    cpcb_aqi_max=Max('cpcb_aqi'),
                    pm25_avg=Avg('pm25'),
                    pm10_avg=Avg('pm10'),
                    no2_avg=Avg('no2'),
                    so2_avg=Avg('so2'),
                    o3_avg=Avg('o3'),
                    co_mg_m3_avg=Avg('co_mg_m3'),
                    temperature_c_avg=Avg('temperature_c'),
                    humidity_pct_avg=Avg('humidity_pct'),
                    wind_speed_ms_avg=Avg('wind_speed_ms'),
                    sample_count=Count('id'),
                )
                .order_by('-day')[:limit]
            )
            aggregates = [
                {
                    'timestamp': row['day'].isoformat(),
                    'cpcb_aqi_avg': round(row['cpcb_aqi_avg'], 2) if row['cpcb_aqi_avg'] is not None else None,
                    'cpcb_aqi_max': row['cpcb_aqi_max'],
                    'pm25_avg': round(row['pm25_avg'], 2) if row['pm25_avg'] is not None else None,
                    'pm10_avg': round(row['pm10_avg'], 2) if row['pm10_avg'] is not None else None,
                    'no2_avg': round(row['no2_avg'], 2) if row['no2_avg'] is not None else None,
                    'so2_avg': round(row['so2_avg'], 2) if row['so2_avg'] is not None else None,
                    'o3_avg': round(row['o3_avg'], 2) if row['o3_avg'] is not None else None,
                    'co_mg_m3_avg': round(row['co_mg_m3_avg'], 4) if row['co_mg_m3_avg'] is not None else None,
                    'temperature_c_avg': round(row['temperature_c_avg'], 2) if row['temperature_c_avg'] is not None else None,
                    'humidity_pct_avg': round(row['humidity_pct_avg'], 2) if row['humidity_pct_avg'] is not None else None,
                    'wind_speed_ms_avg': round(row['wind_speed_ms_avg'], 2) if row['wind_speed_ms_avg'] is not None else None,
                    'sample_count': row['sample_count'],
                }
                for row in reversed(buckets)
            ]
            return {
                'location': loc_payload,
                'granularity': 'daily',
                'include_demo': include_demo,
                'include_forecast': include_forecast,
                'count': len(aggregates),
                'observations': None,
                'aggregates': aggregates,
            }

        rows = list(qs.order_by('-observed_at')[:limit])
        rows.reverse()
        serialized = [serialize_observation(o) for o in rows]
        return {
            'location': loc_payload,
            'granularity': 'hourly',
            'include_demo': include_demo,
            'include_forecast': include_forecast,
            'count': len(serialized),
            'observations': serialized,
            'aggregates': None,
        }

    data, hit = cached_json_fetch(
        'observations_history',
        {
            'city': city,
            'start': start,
            'end': end,
            'granularity': granularity,
            'source': source,
            'include_demo': include_demo,
            'include_forecast': include_forecast,
            'limit': limit,
        },
        ttl_seconds=60,
        builder=_build,
    )
    response['X-Cache'] = 'HIT' if hit else 'MISS'
    return data


@observations_router.get('/compare', response=list[CompareLocationSummaryOut])
def compare_locations(
    request,
    response: HttpResponse,
    cities: str = Query(..., description='Comma-separated location slugs, e.g. delhi,mumbai,zurich'),
    include_demo: bool = False,
):
    apply_rate_limit(request, response, scope='public_read', limit=60)
    slugs = [s.strip() for s in cities.split(',') if s.strip()][:10]
    if not slugs:
        raise HttpError(400, 'At least one city slug must be provided.')

    def _build():
        locations = list(MonitoringLocation.objects.filter(slug__in=slugs))
        by_slug = {loc.slug: loc for loc in locations}
        summaries: list[dict[str, Any]] = []

        for slug in slugs:
            loc = by_slug.get(slug)
            if loc is None:
                continue
            qs = AirQualityObservation.objects.select_related('location').filter(
                location=loc,
                is_forecast=False,
            )
            if not include_demo:
                qs = qs.filter(is_demo=False)

            latest_obs = qs.order_by('-observed_at').first()
            if latest_obs is None:
                summaries.append(
                    {
                        'location': _serialize_location(loc),
                        'latest': None,
                        'avg_aqi_24h': None,
                        'max_aqi_24h': None,
                        'avg_pm25_24h': None,
                        'samples_24h': 0,
                    }
                )
                continue

            cutoff_24h = latest_obs.observed_at - timedelta(hours=23)
            agg = qs.filter(observed_at__gte=cutoff_24h, observed_at__lte=latest_obs.observed_at).aggregate(
                avg_aqi=Avg('cpcb_aqi'),
                max_aqi=Max('cpcb_aqi'),
                avg_pm25=Avg('pm25'),
                cnt=Count('id'),
            )
            summaries.append(
                {
                    'location': _serialize_location(loc),
                    'latest': serialize_observation(latest_obs),
                    'avg_aqi_24h': round(agg['avg_aqi'], 2) if agg['avg_aqi'] is not None else None,
                    'max_aqi_24h': agg['max_aqi'],
                    'avg_pm25_24h': round(agg['avg_pm25'], 2) if agg['avg_pm25'] is not None else None,
                    'samples_24h': agg['cnt'],
                }
            )
        return summaries

    data, hit = cached_json_fetch(
        'observations_compare',
        {'slugs': slugs, 'include_demo': include_demo},
        ttl_seconds=60,
        builder=_build,
    )
    response['X-Cache'] = 'HIT' if hit else 'MISS'
    return data


# -------------------------
# AQI & LEGACY CLASSIFIER
# -------------------------
tools_router = Router(tags=['AQI & Classifier'])


@tools_router.get('/aqi/calculate', response=AQICalculateOut)
def calculate_aqi_endpoint(
    request,
    response: HttpResponse,
    pm25: float | None = Query(default=None, ge=0.0),
    pm10: float | None = Query(default=None, ge=0.0),
    no2: float | None = Query(default=None, ge=0.0),
    so2: float | None = Query(default=None, ge=0.0),
    o3: float | None = Query(default=None, ge=0.0),
    co_mg_m3: float | None = Query(default=None, ge=0.0),
    nh3: float | None = Query(default=None, ge=0.0),
):
    apply_rate_limit(request, response, scope='public_read', limit=120)
    res = compute_cpcb_aqi(
        {
            'pm25': pm25,
            'pm10': pm10,
            'no2': no2,
            'so2': so2,
            'o3': o3,
            'co_mg_m3': co_mg_m3,
            'nh3': nh3,
        }
    )
    return {
        'cpcb_aqi': res.aqi,
        'cpcb_category': res.category,
        'dominant_pollutant': res.dominant_pollutant,
        'subindices': res.subindices,
        'is_official_criteria': res.is_official_criteria,
    }


@tools_router.post('/classify', response=ClassifyOut, auth=MULTI_AUTH)
def classify_area_type(request, response: HttpResponse, payload: ClassifyIn):
    apply_rate_limit(request, response, scope='write_ops', limit=30)
    model, scaler = _get_legacy_classifier()
    df = pd.DataFrame(
        [[payload.co, payload.no2, payload.so2, payload.o3, payload.pm25, payload.pm10]],
        columns=['CO', 'NO2', 'SO2', 'O3', 'PM2.5', 'PM10'],
    )
    scaled = scaler.transform(df)
    pred = model.predict(scaled)
    label = 'Industrial' if pred[0] == 0 else 'Residential'
    return {
        'city': payload.city.strip(),
        'predicted_area_type': label,
        'model_name': 'RandomForest (Legacy Classifier)',
        'reference_accuracies': {
            'Logistic Regression': '97.32%',
            'Decision Tree': '98.29%',
            'Random Forest': '98.90%',
            'SVM': '97.90%',
        },
        'is_legacy_reference_metrics': True,
    }


# -------------------------
# SENSOR INGESTION
# -------------------------
sensors_router = Router(tags=['Sensors'])


@sensors_router.post('/ingest', response={201: SensorIngestResultOut}, auth=MULTI_AUTH)
def ingest_sensor_readings(request, response: HttpResponse, payload: SensorIngestBatchIn):
    apply_rate_limit(request, response, scope='write_ops', limit=30)
    pipeline = IngestionPipeline()
    raw_records = [item.model_dump(mode='json') for item in payload.readings]
    run = pipeline.ingest_sensor_payload(records=raw_records)
    if run.status == 'failed':
        raise HttpError(400, run.error_summary or 'Sensor ingestion failed.')

    return Status(
        201,
        {
            'run_id': run.id,
            'status': run.status,
            'records_fetched': run.records_fetched,
            'records_inserted': run.records_inserted,
            'records_updated': run.records_updated,
            'duplicates_skipped': run.duplicates_skipped,
            'records_rejected': run.records_rejected,
        },
    )


# -------------------------
# ALERTS
# -------------------------
alerts_router = Router(tags=['Alerts'])


@alerts_router.get('/rules', response=list[AlertRuleOut], auth=MULTI_AUTH)
def list_alert_rules(request, response: HttpResponse):
    apply_rate_limit(request, response, scope='alerts', limit=60)
    rules = AlertRule.objects.select_related('location').filter(user=request.auth).order_by('-created_at')
    return [_serialize_alert_rule(r) for r in rules]


@alerts_router.post('/rules', response={201: AlertRuleOut}, auth=MULTI_AUTH)
def create_alert_rule(request, response: HttpResponse, payload: AlertRuleIn):
    apply_rate_limit(request, response, scope='write_ops', limit=30)
    location = get_object_or_404(MonitoringLocation, slug=payload.location_slug)
    rule = AlertRule.objects.create(
        user=request.auth,
        location=location,
        metric=payload.metric,
        threshold=payload.threshold,
        is_active=True,
    )
    return Status(201, _serialize_alert_rule(rule))


@alerts_router.delete('/rules/{rule_id}', response={204: None}, auth=MULTI_AUTH)
def delete_alert_rule(request, response: HttpResponse, rule_id: int):
    apply_rate_limit(request, response, scope='write_ops', limit=30)
    rule = get_object_or_404(AlertRule, id=rule_id, user=request.auth)
    rule.delete()
    return Status(204, None)


@alerts_router.get('/events', response=list[AlertEventOut], auth=MULTI_AUTH)
def list_alert_events(
    request,
    response: HttpResponse,
    unacknowledged_only: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
):
    apply_rate_limit(request, response, scope='alerts', limit=60)
    qs = AlertEvent.objects.select_related('location', 'rule').filter(rule__user=request.auth)
    if unacknowledged_only:
        qs = qs.filter(acknowledged=False)
    return [_serialize_alert_event(ev) for ev in qs.order_by('-triggered_at')[:limit]]


@alerts_router.post('/events/{event_id}/acknowledge', response=AlertEventOut, auth=MULTI_AUTH)
def acknowledge_alert_event(request, response: HttpResponse, event_id: int):
    apply_rate_limit(request, response, scope='write_ops', limit=30)
    ev = get_object_or_404(AlertEvent.objects.select_related('location', 'rule'), id=event_id, rule__user=request.auth)
    ev.acknowledged = True
    ev.save(update_fields=['acknowledged'])
    return _serialize_alert_event(ev)


# -------------------------
# PIPELINE OBSERVABILITY
# -------------------------
pipeline_router = Router(tags=['Pipeline'])


@pipeline_router.get('/runs', response=list[IngestionRunOut], auth=MULTI_AUTH)
def list_ingestion_runs(
    request,
    response: HttpResponse,
    limit: int = Query(default=25, ge=1, le=100),
):
    apply_rate_limit(request, response, scope='pipeline_read', limit=60)
    return list(IngestionRun.objects.order_by('-started_at')[:limit])


api_v1.add_router('', system_router)
api_v1.add_router('/auth', auth_router)
api_v1.add_router('/locations', locations_router)
api_v1.add_router('/observations', observations_router)
api_v1.add_router('', tools_router)
api_v1.add_router('/sensors', sensors_router)
api_v1.add_router('/alerts', alerts_router)
api_v1.add_router('/pipeline', pipeline_router)
api_v1.add_router('/ml', ml_router)
api_v1.add_router('', insights_router)
