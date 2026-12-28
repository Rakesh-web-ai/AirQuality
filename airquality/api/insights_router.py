from __future__ import annotations

from typing import Any

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Router

from airquality.models import (
    AirQualityObservation,
    AnomalyEvent,
    AQIForecast,
    DriftReport,
    ModelVersion,
    MonitoringLocation,
)
from airquality.services.assistant import answer_data_question
from airquality.services.product import compute_best_outdoor_windows, get_cpcb_health_advice

from .ratelimit import apply_rate_limit
from .schemas import AssistantAskIn, AssistantAskOut, BestTimeOut, HealthAdviceOut
from .stream import serialize_observation

insights_router = Router(tags=['Product Insights & Assistant'])


@insights_router.get('/insights/health-advice', response=HealthAdviceOut)
def health_advice_endpoint(
    request,
    response: HttpResponse,
    aqi: int | None = None,
    dominant_pollutant: str = '',
    city: str | None = None,
    include_demo: bool = False,
):
    apply_rate_limit(request, response, scope='public_read')
    if city:
        loc = get_object_or_404(MonitoringLocation, slug=city)
        qs = AirQualityObservation.objects.filter(location=loc, is_forecast=False)
        if not include_demo:
            qs = qs.filter(is_demo=False)
        obs = qs.order_by('-observed_at').first()
        if obs is not None:
            return get_cpcb_health_advice(obs.cpcb_aqi, obs.dominant_pollutant)
        return get_cpcb_health_advice(None, '')
    return get_cpcb_health_advice(aqi, dominant_pollutant)


@insights_router.get('/insights/best-time/{slug}', response=BestTimeOut)
def best_time_outside_endpoint(request, response: HttpResponse, slug: str):
    apply_rate_limit(request, response, scope='public_read')
    loc = get_object_or_404(MonitoringLocation, slug=slug)
    return compute_best_outdoor_windows(loc)


@insights_router.get('/insights/dashboard/{slug}')
def city_dashboard_bundle(
    request,
    response: HttpResponse,
    slug: str,
    include_demo: bool = False,
) -> dict[str, Any]:
    """Return latest observation, health advice, outdoor planner, forecast + SHAP, anomalies, and drift."""
    apply_rate_limit(request, response, scope='public_read')
    loc = get_object_or_404(MonitoringLocation, slug=slug)

    obs_qs = AirQualityObservation.objects.select_related('location').filter(
        location=loc,
        is_forecast=False,
    )
    if not include_demo:
        obs_qs = obs_qs.filter(is_demo=False)
    latest_obs = obs_qs.order_by('-observed_at').first()
    latest_dict = serialize_observation(latest_obs) if latest_obs else None

    health = (
        get_cpcb_health_advice(latest_obs.cpcb_aqi, latest_obs.dominant_pollutant)
        if latest_obs
        else get_cpcb_health_advice(None, '')
    )

    active_mv = ModelVersion.objects.filter(is_active=True).order_by('-created_at').first()
    best_time = compute_best_outdoor_windows(loc, model_version=active_mv)

    forecast_payload = None
    if active_mv is not None:
        origin = (
            AQIForecast.objects.filter(location=loc, model_version=active_mv)
            .order_by('-forecast_origin')
            .values_list('forecast_origin', flat=True)
            .first()
        )
        if origin is not None:
            pts = list(
                AQIForecast.objects.filter(
                    location=loc,
                    model_version=active_mv,
                    forecast_origin=origin,
                ).order_by('horizon_hours')
            )
            forecast_payload = {
                'model_version': active_mv.version_tag,
                'model_family': active_mv.model_family,
                'forecast_origin': origin.isoformat(),
                'comparison_summary': active_mv.comparison_summary,
                'points': [
                    {
                        'horizon_hours': p.horizon_hours,
                        'target_at': p.target_at.isoformat(),
                        'predicted_aqi': p.predicted_aqi,
                        'predicted_category': p.predicted_category,
                        'lower_bound': p.lower_bound,
                        'upper_bound': p.upper_bound,
                        'explanation_method': p.explanation_method,
                        'feature_drivers': p.feature_drivers,
                    }
                    for p in pts
                ],
            }

    anomalies = [
        {
            'id': a.id,
            'observed_at': a.observed_at.isoformat(),
            'detector': a.detector,
            'metric': a.metric,
            'observed_value': a.observed_value,
            'expected_value': a.expected_value,
            'severity': a.severity,
            'reason': a.reason,
        }
        for a in AnomalyEvent.objects.filter(location=loc, is_demo=False).order_by('-observed_at')[:8]
    ]

    latest_drift = DriftReport.objects.select_related('model_version').order_by('-checked_at').first()
    drift_payload = (
        {
            'overall_status': latest_drift.overall_status,
            'target_psi': latest_drift.target_psi,
            'baseline_test_rmse': latest_drift.baseline_test_rmse,
            'prediction_rmse_recent': latest_drift.prediction_rmse_recent,
            'alerts': latest_drift.alerts[:5],
            'checked_at': latest_drift.checked_at.isoformat(),
        }
        if latest_drift
        else None
    )

    return {
        'location': {
            'id': loc.id,
            'slug': loc.slug,
            'name': loc.name,
            'city': loc.city,
            'country': loc.country,
            'latitude': loc.latitude,
            'longitude': loc.longitude,
            'timezone_name': loc.timezone_name,
            'area_type': loc.area_type,
        },
        'latest': latest_dict,
        'health_advice': health,
        'best_time_outside': best_time,
        'forecast': forecast_payload,
        'anomalies': anomalies,
        'drift': drift_payload,
    }


@insights_router.post('/assistant/ask', response=AssistantAskOut)
def assistant_ask_endpoint(request, response: HttpResponse, payload: AssistantAskIn):
    apply_rate_limit(request, response, scope='public_read')
    return answer_data_question(
        question=payload.question,
        selected_city_slug=payload.city_slug,
        include_demo=payload.include_demo,
    )
