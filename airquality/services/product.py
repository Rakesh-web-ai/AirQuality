from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from airquality.models import AirQualityObservation, AQIForecast, ModelVersion, MonitoringLocation
from airquality.pipeline.aqi import cpcb_category

HEALTH_ADVISORY_TABLE: dict[str, dict[str, str]] = {
    'Good': {
        'level': 'good',
        'summary': 'Minimal impact. Air quality is clean and safe for everyone.',
        'general_public': 'Great conditions for outdoor exercise, commuting, and opening windows.',
        'sensitive_groups': 'No special precautions required.',
        'recommended_action': 'Ideal for outdoor workouts and prolonged activities.',
    },
    'Satisfactory': {
        'level': 'satisfactory',
        'summary': 'May cause minor breathing discomfort to unusually sensitive people.',
        'general_public': 'Normal outdoor activity is safe for almost everyone.',
        'sensitive_groups': 'People with severe asthma should monitor symptoms during vigorous exertion.',
        'recommended_action': 'Outdoor exercise is fine; keep regular rescue inhalers handy if asthmatic.',
    },
    'Moderate': {
        'level': 'moderate',
        'summary': 'May cause breathing discomfort to people with lung/heart disease, children, and older adults.',
        'general_public': 'Acceptable for short outdoor trips; prefer lighter exertion near traffic.',
        'sensitive_groups': 'Reduce prolonged or heavy outdoor exertion.',
        'recommended_action': 'Schedule strenuous runs during cleaner forecast hours.',
    },
    'Poor': {
        'level': 'poor',
        'summary': 'May cause breathing discomfort to most people on prolonged exposure.',
        'general_public': 'Limit prolonged outdoor exertion; wear a well-fitted N95/KN95 mask near busy roads.',
        'sensitive_groups': 'Avoid outdoor exercise and keep windows closed with indoor air filtration.',
        'recommended_action': 'Move workouts indoors and run HEPA air purifiers if available.',
    },
    'Very Poor': {
        'level': 'very_poor',
        'summary': 'Respiratory illness likely on prolonged exposure; serious effects on sensitive groups.',
        'general_public': 'Avoid outdoor exercise; wear an N95 mask when stepping outside.',
        'sensitive_groups': 'Remain indoors and keep exertion low.',
        'recommended_action': 'Keep windows sealed, use indoor air filtration, and minimize outdoor time.',
    },
    'Severe': {
        'level': 'severe',
        'summary': 'Affects healthy people and seriously impacts those with existing respiratory/cardiac disease.',
        'general_public': 'Avoid all outdoor physical activity; stay indoors.',
        'sensitive_groups': 'Strict indoor stay; seek medical advice if experiencing shortness of breath or chest tightness.',
        'recommended_action': 'Emergency air precaution: stay indoors with filtration and use N95 for essential travel.',
    },
    'Insufficient Data': {
        'level': 'unknown',
        'summary': 'Not enough recent pollutant readings are available to issue a CPCB advisory.',
        'general_public': 'Check back once new observations arrive or consult local reference monitors.',
        'sensitive_groups': 'Use caution until verified measurements are available.',
        'recommended_action': 'Refresh data pipeline or inspect sensor connectivity.',
    },
}

POLLUTANT_TIPS: dict[str, str] = {
    'PM2.5': 'Fine particulates (PM2.5) penetrate deep into lungs — an N95 mask and indoor HEPA filtration are effective.',
    'PM10': 'Coarse dust (PM10) irritates airways — avoid dusty roads and construction zones.',
    'O3': 'Ground-level ozone (O3) peaks in sunny afternoon hours — early mornings usually offer lower ozone.',
    'NO2': 'Nitrogen dioxide (NO2) is highest near heavy vehicle traffic — choose parks away from arterial roads.',
    'SO2': 'Sulfur dioxide (SO2) typically originates from industrial plumes — stay indoors with windows shut if odor/haze appears.',
    'CO': 'Carbon monoxide (CO) spikes in congested traffic or poorly ventilated areas — ensure strong indoor ventilation.',
}


def get_cpcb_health_advice(
    aqi: int | float | None,
    dominant_pollutant: str = '',
) -> dict[str, Any]:
    """Return structured CPCB health guidance and pollutant-specific tips."""
    rounded = int(round(aqi)) if aqi is not None else None
    category = cpcb_category(rounded)
    band = HEALTH_ADVISORY_TABLE.get(category, HEALTH_ADVISORY_TABLE['Insufficient Data'])
    return {
        'aqi': rounded,
        'category': category,
        'level': band['level'],
        'summary': band['summary'],
        'general_public': band['general_public'],
        'sensitive_groups': band['sensitive_groups'],
        'recommended_action': band['recommended_action'],
        'pollutant_tip': POLLUTANT_TIPS.get(dominant_pollutant, ''),
    }


def _to_local_dt(dt_utc: datetime, tz_name: str) -> datetime:
    try:
        tz = ZoneInfo(tz_name or 'UTC')
    except ZoneInfoNotFoundError:
        tz = timezone.utc
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    return dt_utc.astimezone(tz)


def compute_best_outdoor_windows(
    location: MonitoringLocation,
    model_version: ModelVersion | None = None,
) -> dict[str, Any]:
    """Compute best 1h/3h outdoor windows and hours to avoid from stored 24h AQIForecast rows."""
    if model_version is None:
        model_version = ModelVersion.objects.filter(is_active=True).order_by('-created_at').first()

    if model_version is None:
        return {
            'available': False,
            'reason': 'No active forecast model is registered yet.',
            'timezone_name': location.timezone_name,
        }

    latest_origin = (
        AQIForecast.objects.filter(location=location, model_version=model_version)
        .order_by('-forecast_origin')
        .values_list('forecast_origin', flat=True)
        .first()
    )
    if latest_origin is None:
        return {
            'available': False,
            'reason': f'No 24-hour forecast points are stored yet for {location.city}.',
            'timezone_name': location.timezone_name,
        }

    points = list(
        AQIForecast.objects.filter(
            location=location,
            model_version=model_version,
            forecast_origin=latest_origin,
        ).order_by('horizon_hours')
    )
    if not points:
        return {
            'available': False,
            'reason': f'No 24-hour forecast points are stored yet for {location.city}.',
            'timezone_name': location.timezone_name,
        }

    # Lookup Open-Meteo reference weather forecast (if present) for target timestamps.
    target_dts = [p.target_at for p in points]
    wx_rows = AirQualityObservation.objects.filter(
        location=location,
        observed_at__in=target_dts,
        is_demo=False,
    ).values('observed_at', 'temperature_c', 'precipitation_mm', 'wind_speed_ms')
    wx_map = {r['observed_at']: r for r in wx_rows}

    best_hour = min(points, key=lambda p: p.predicted_aqi)
    worst_hour = max(points, key=lambda p: p.predicted_aqi)

    # Find best contiguous 3-hour window (prefer daytime 06:00-21:00 local if >=3 daytime points exist).
    daytime_indices = [
        idx
        for idx, p in enumerate(points)
        if 6 <= _to_local_dt(p.target_at, location.timezone_name).hour <= 21
    ]

    best_window_3h = None
    for idx in range(len(points) - 2):
        slice_3 = points[idx : idx + 3]
        # Prefer contiguous daytime hours when available.
        local_hours = [_to_local_dt(x.target_at, location.timezone_name).hour for x in slice_3]
        is_daytime = all(6 <= h <= 21 for h in local_hours)
        if len(daytime_indices) >= 3 and not is_daytime:
            continue
        avg_aqi = sum(x.predicted_aqi for x in slice_3) / 3.0
        if best_window_3h is None or avg_aqi < best_window_3h['avg_aqi']:
            best_window_3h = {
                'start': slice_3[0],
                'end': slice_3[-1],
                'avg_aqi': round(avg_aqi, 1),
                'category': cpcb_category(int(round(avg_aqi))),
                'is_daytime': is_daytime,
            }

    if best_window_3h is None and len(points) >= 3:
        # Fallback to overall lowest 3h window across all 24h.
        for idx in range(len(points) - 2):
            slice_3 = points[idx : idx + 3]
            avg_aqi = sum(x.predicted_aqi for x in slice_3) / 3.0
            if best_window_3h is None or avg_aqi < best_window_3h['avg_aqi']:
                best_window_3h = {
                    'start': slice_3[0],
                    'end': slice_3[-1],
                    'avg_aqi': round(avg_aqi, 1),
                    'category': cpcb_category(int(round(avg_aqi))),
                    'is_daytime': False,
                }

    best_local = _to_local_dt(best_hour.target_at, location.timezone_name)
    worst_local = _to_local_dt(worst_hour.target_at, location.timezone_name)
    best_wx = wx_map.get(best_hour.target_at) or {}

    window_payload = None
    if best_window_3h is not None:
        w_start_local = _to_local_dt(best_window_3h['start'].target_at, location.timezone_name)
        w_end_local = _to_local_dt(best_window_3h['end'].target_at, location.timezone_name)
        window_payload = {
            'start_utc': best_window_3h['start'].target_at.isoformat(),
            'end_utc': best_window_3h['end'].target_at.isoformat(),
            'start_local': w_start_local.strftime('%Y-%m-%d %H:%M %Z'),
            'end_local': w_end_local.strftime('%Y-%m-%d %H:%M %Z'),
            'avg_aqi': best_window_3h['avg_aqi'],
            'category': best_window_3h['category'],
            'is_daytime': best_window_3h['is_daytime'],
        }

    ref_aqi = window_payload['avg_aqi'] if window_payload else best_hour.predicted_aqi
    if ref_aqi <= 100:
        verdict = 'Good window for outdoor activity.'
    elif ref_aqi <= 200:
        verdict = 'Moderate air quality — suitable for light outdoor activity during the recommended window.'
    else:
        verdict = (
            'Indoor activity is recommended; if you must go outside, use the highlighted lowest-AQI window with an N95 mask.'
        )

    return {
        'available': True,
        'timezone_name': location.timezone_name,
        'forecast_origin': latest_origin.isoformat(),
        'model_version': model_version.version_tag,
        'verdict': verdict,
        'best_hour': {
            'target_at': best_hour.target_at.isoformat(),
            'local_time': best_local.strftime('%Y-%m-%d %H:%M %Z'),
            'predicted_aqi': round(best_hour.predicted_aqi, 1),
            'category': best_hour.predicted_category,
            'temperature_c': best_wx.get('temperature_c'),
            'precipitation_mm': best_wx.get('precipitation_mm'),
        },
        'best_3h_window': window_payload,
        'avoid_hour': {
            'target_at': worst_hour.target_at.isoformat(),
            'local_time': worst_local.strftime('%Y-%m-%d %H:%M %Z'),
            'predicted_aqi': round(worst_hour.predicted_aqi, 1),
            'category': worst_hour.predicted_category,
        },
    }
