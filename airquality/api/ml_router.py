from __future__ import annotations

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Query, Router
from ninja.errors import HttpError

from airquality.models import (
    AnomalyEvent,
    AQIForecast,
    DriftReport,
    ModelVersion,
    MonitoringLocation,
)

from .auth import MULTI_AUTH
from .ratelimit import apply_rate_limit
from .schemas import (
    AnomalyEventOut,
    DriftReportOut,
    LocationForecastOut,
    ModelVersionOut,
)

ml_router = Router(tags=['ML Forecasting & Monitoring'])


def _serialize_location_dict(loc: MonitoringLocation) -> dict:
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


@ml_router.get('/models', response=list[ModelVersionOut])
def list_model_versions(
    request,
    response: HttpResponse,
    limit: int = Query(default=15, ge=1, le=50),
):
    apply_rate_limit(request, response, scope='public_read')
    models = ModelVersion.objects.order_by('-created_at')[:limit]
    return [
        {
            'id': m.id,
            'version_tag': m.version_tag,
            'model_family': m.model_family,
            'is_active': m.is_active,
            'is_winner': m.is_winner,
            'train_start': m.train_start,
            'train_end': m.train_end,
            'val_start': m.val_start,
            'val_end': m.val_end,
            'test_start': m.test_start,
            'test_end': m.test_end,
            'train_rows': m.train_rows,
            'val_rows': m.val_rows,
            'test_rows': m.test_rows,
            'mae': m.mae,
            'rmse': m.rmse,
            'mae_24h': m.mae_24h,
            'rmse_24h': m.rmse_24h,
            'comparison_summary': m.comparison_summary,
            'training_config': m.training_config,
            'created_at': m.created_at,
        }
        for m in models
    ]


@ml_router.get('/forecasts/{slug}', response=LocationForecastOut)
def get_location_forecast(request, response: HttpResponse, slug: str):
    apply_rate_limit(request, response, scope='public_read')
    loc = get_object_or_404(MonitoringLocation, slug=slug)
    active_model = ModelVersion.objects.filter(is_active=True).order_by('-created_at').first()
    if active_model is None:
        raise HttpError(404, 'No active forecasting model is registered yet.')

    latest_origin = (
        AQIForecast.objects.filter(location=loc, model_version=active_model)
        .order_by('-forecast_origin')
        .values_list('forecast_origin', flat=True)
        .first()
    )
    if latest_origin is None:
        raise HttpError(404, f'No forecasts available yet for {slug}.')

    points = list(
        AQIForecast.objects.filter(
            location=loc,
            model_version=active_model,
            forecast_origin=latest_origin,
        ).order_by('horizon_hours')
    )
    return {
        'location': _serialize_location_dict(loc),
        'model_version': active_model.version_tag,
        'model_family': active_model.model_family,
        'forecast_origin': latest_origin,
        'points': [
            {
                'horizon_hours': p.horizon_hours,
                'target_at': p.target_at,
                'predicted_aqi': p.predicted_aqi,
                'predicted_category': p.predicted_category,
                'lower_bound': p.lower_bound,
                'upper_bound': p.upper_bound,
                'explanation_method': p.explanation_method,
                'feature_drivers': p.feature_drivers,
            }
            for p in points
        ],
    }


@ml_router.get('/anomalies', response=list[AnomalyEventOut])
def list_anomalies(
    request,
    response: HttpResponse,
    city: str | None = None,
    severity: str | None = None,
    unacknowledged_only: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
):
    apply_rate_limit(request, response, scope='public_read')
    qs = AnomalyEvent.objects.select_related('location').filter(is_demo=False)
    if city:
        qs = qs.filter(location__slug=city)
    if severity:
        qs = qs.filter(severity=severity)
    if unacknowledged_only:
        qs = qs.filter(acknowledged=False)

    return [
        {
            'id': a.id,
            'location_slug': a.location.slug,
            'city': a.location.city,
            'observed_at': a.observed_at,
            'detector': a.detector,
            'metric': a.metric,
            'observed_value': a.observed_value,
            'expected_value': a.expected_value,
            'anomaly_score': a.anomaly_score,
            'severity': a.severity,
            'reason': a.reason,
            'acknowledged': a.acknowledged,
        }
        for a in qs.order_by('-observed_at')[:limit]
    ]


@ml_router.post('/anomalies/{anomaly_id}/acknowledge', response=AnomalyEventOut, auth=MULTI_AUTH)
def acknowledge_anomaly(request, response: HttpResponse, anomaly_id: int):
    apply_rate_limit(request, response, scope='write_ops')
    a = get_object_or_404(AnomalyEvent.objects.select_related('location'), id=anomaly_id)
    a.acknowledged = True
    a.save(update_fields=['acknowledged'])
    return {
        'id': a.id,
        'location_slug': a.location.slug,
        'city': a.location.city,
        'observed_at': a.observed_at,
        'detector': a.detector,
        'metric': a.metric,
        'observed_value': a.observed_value,
        'expected_value': a.expected_value,
        'anomaly_score': a.anomaly_score,
        'severity': a.severity,
        'reason': a.reason,
        'acknowledged': a.acknowledged,
    }


@ml_router.get('/drift', response=list[DriftReportOut])
def list_drift_reports(
    request,
    response: HttpResponse,
    limit: int = Query(default=10, ge=1, le=50),
):
    apply_rate_limit(request, response, scope='public_read')
    reports = DriftReport.objects.select_related('model_version').order_by('-checked_at')[:limit]
    return [
        {
            'id': r.id,
            'model_version': r.model_version.version_tag,
            'checked_at': r.checked_at,
            'reference_start': r.reference_start,
            'reference_end': r.reference_end,
            'current_start': r.current_start,
            'current_end': r.current_end,
            'sample_count': r.sample_count,
            'overall_status': r.overall_status,
            'target_psi': r.target_psi,
            'baseline_test_rmse': r.baseline_test_rmse,
            'prediction_mae_recent': r.prediction_mae_recent,
            'prediction_rmse_recent': r.prediction_rmse_recent,
            'error_drift_ratio': r.error_drift_ratio,
            'feature_psi': r.feature_psi,
            'alerts': r.alerts,
        }
        for r in reports
    ]
