from __future__ import annotations

import json
import os
import re
from datetime import timedelta
from typing import Any

import httpx
from django.db.models import Avg, Max, Min

from airquality.models import (
    AirQualityObservation,
    AnomalyEvent,
    AQIForecast,
    DriftReport,
    IngestionRun,
    ModelVersion,
    MonitoringLocation,
)

from .product import compute_best_outdoor_windows, get_cpcb_health_advice


def _match_locations(question_lower: str, all_locations: list[MonitoringLocation]) -> list[MonitoringLocation]:
    matched: list[MonitoringLocation] = []
    for loc in all_locations:
        if (
            re.search(rf'\b{re.escape(loc.city.lower())}\b', question_lower)
            or re.search(rf'\b{re.escape(loc.slug.lower())}\b', question_lower)
        ):
            matched.append(loc)
    return matched


def _detect_unknown_city_mention(question: str, all_locations: list[MonitoringLocation]) -> str | None:
    """Detect capitalized city-like mentions in 'in <City>' / 'for <City>' that are not tracked."""
    known_tokens = {loc.city.lower() for loc in all_locations} | {loc.slug.lower() for loc in all_locations}
    known_tokens |= {loc.country.lower() for loc in all_locations if loc.country}
    stop_words = {
        'aqi', 'cpcb', 'pm2.5', 'pm10', 'no2', 'so2', 'o3', 'co', 'india',
        'today', 'now', 'tomorrow', 'next', 'the', 'this', 'all', 'cities',
        'forecast', 'model', 'drift', 'anomalies', 'outside', 'weather',
    }
    patterns = re.findall(r'\b(?:in|for|at|compare|vs|between)\s+([A-Z][a-zA-Z]{2,24})\b', question)
    for candidate in patterns:
        low = candidate.lower()
        if low not in known_tokens and low not in stop_words:
            return candidate
    return None


def _build_grounded_facts(
    question: str,
    selected_city_slug: str | None = None,
    include_demo: bool = False,
) -> dict[str, Any]:
    """Retrieve strictly stored database records relevant to the user's question."""
    q_low = question.lower().strip()
    all_locations = list(MonitoringLocation.objects.filter(is_active=True, is_demo=False).order_by('city'))
    matched = _match_locations(question_lower=q_low, all_locations=all_locations)
    unknown_city = _detect_unknown_city_mention(question, all_locations)

    if not matched and selected_city_slug and unknown_city is None:
        selected = next((l for l in all_locations if l.slug == selected_city_slug), None)
        if selected is not None:
            matched = [selected]

    target_locations = matched if matched else all_locations

    # Detect question intents cleanly.
    wants_compare = any(k in q_low for k in ('compare', 'comparison', 'versus', 'vs', 'cleanest', 'worst', 'highest', 'lowest', 'rank', 'best city'))
    wants_forecast = any(k in q_low for k in ('forecast', 'predict', 'tomorrow', 'next 24', '24h', '24 hour', 'shap', 'driver', 'why'))
    wants_outside = any(k in q_low for k in ('outside', 'outdoor', 'walk', 'run', 'jog', 'exercise', 'window', 'advice', 'health', 'mask'))
    wants_history = any(k in q_low for k in ('trend', 'history', 'historical', 'average', 'avg', 'past', 'last week', '7 day', '30 day', 'max', 'min'))
    wants_ml_meta = any(k in q_low for k in ('model', 'mae', 'rmse', 'lstm', 'lightgbm', 'persistence', 'drift', 'psi', 'anomaly', 'anomalies', 'spike', 'pipeline', 'ingestion'))
    wants_current = any(k in q_low for k in ('current', 'now', 'latest', 'today', 'aqi', 'pm2', 'pm10', 'no2', 'o3', 'so2', 'co', 'temp', 'humidity', 'wind', 'weather', 'air quality'))
    wants_long_future = any(k in q_low for k in ('next week', 'next month', 'next year', '2027', '2028', '7 days ahead'))

    tracked_cities = [loc.city for loc in all_locations]
    citations: list[dict[str, Any]] = []

    if unknown_city:
        return {
            'status': 'unknown_location',
            'unknown_city': unknown_city,
            'tracked_cities': tracked_cities,
            'citations': [],
        }

    if wants_long_future:
        return {
            'status': 'out_of_horizon',
            'tracked_cities': tracked_cities,
            'citations': [],
        }

    has_any_domain_signal = any([wants_compare, wants_forecast, wants_outside, wants_history, wants_ml_meta, wants_current]) or bool(matched)
    if not has_any_domain_signal:
        return {
            'status': 'out_of_scope',
            'tracked_cities': tracked_cities,
            'citations': [],
        }

    # Retrieve latest real observations for target locations.
    latest_by_city: dict[str, dict[str, Any]] = {}
    for loc in target_locations:
        qs = AirQualityObservation.objects.filter(location=loc, is_forecast=False)
        if not include_demo:
            qs = qs.filter(is_demo=False)
        obs = qs.order_by('-observed_at').first()
        if obs is not None:
            latest_by_city[loc.slug] = {
                'city': loc.city,
                'slug': loc.slug,
                'observed_at': obs.observed_at.isoformat(),
                'source': obs.source,
                'is_demo': obs.is_demo,
                'cpcb_aqi': obs.cpcb_aqi,
                'cpcb_category': obs.cpcb_category,
                'dominant_pollutant': obs.dominant_pollutant,
                'pm25': obs.pm25,
                'pm10': obs.pm10,
                'no2': obs.no2,
                'o3': obs.o3,
                'temperature_c': obs.temperature_c,
                'humidity_pct': obs.humidity_pct,
                'wind_speed_ms': obs.wind_speed_ms,
                'aqi_basis': obs.aqi_basis,
            }
            citations.append(
                {
                    'table': 'AirQualityObservation',
                    'location': loc.city,
                    'timestamp': obs.observed_at.isoformat(),
                    'summary': f'AQI={obs.cpcb_aqi} ({obs.cpcb_category}), PM2.5={obs.pm25} ug/m3, source={obs.source}',
                }
            )

    history_stats: list[dict[str, Any]] = []
    if wants_history or wants_compare:
        for loc in target_locations[:5 if not wants_compare else 10]:
            qs = AirQualityObservation.objects.filter(location=loc, is_forecast=False)
            if not include_demo:
                qs = qs.filter(is_demo=False)
            latest_dt = qs.order_by('-observed_at').values_list('observed_at', flat=True).first()
            if latest_dt is None:
                continue
            cutoff = latest_dt - timedelta(days=7)
            agg = qs.filter(observed_at__gte=cutoff, observed_at__lte=latest_dt).aggregate(
                avg_aqi=Avg('cpcb_aqi'),
                min_aqi=Min('cpcb_aqi'),
                max_aqi=Max('cpcb_aqi'),
                avg_pm25=Avg('pm25'),
            )
            history_stats.append(
                {
                    'city': loc.city,
                    'window_start': cutoff.isoformat(),
                    'window_end': latest_dt.isoformat(),
                    'avg_aqi_7d': round(agg['avg_aqi'], 1) if agg['avg_aqi'] is not None else None,
                    'min_aqi_7d': agg['min_aqi'],
                    'max_aqi_7d': agg['max_aqi'],
                    'avg_pm25_7d': round(agg['avg_pm25'], 1) if agg['avg_pm25'] is not None else None,
                }
            )

    # Forecast & outdoor planner for primary focus location (if single or default).
    focus_loc = matched[0] if matched else (target_locations[0] if target_locations else None)
    forecast_info: dict[str, Any] | None = None
    outdoor_info: dict[str, Any] | None = None
    if focus_loc is not None and (wants_forecast or wants_outside or wants_current):
        active_mv = ModelVersion.objects.filter(is_active=True).order_by('-created_at').first()
        if active_mv is not None:
            origin = (
                AQIForecast.objects.filter(location=focus_loc, model_version=active_mv)
                .order_by('-forecast_origin')
                .values_list('forecast_origin', flat=True)
                .first()
            )
            if origin is not None:
                pts = list(
                    AQIForecast.objects.filter(
                        location=focus_loc,
                        model_version=active_mv,
                        forecast_origin=origin,
                    ).order_by('horizon_hours')
                )
                if pts:
                    forecast_info = {
                        'city': focus_loc.city,
                        'model_version': active_mv.version_tag,
                        'model_family': active_mv.model_family,
                        'forecast_origin': origin.isoformat(),
                        'next_1h': {
                            'target_at': pts[0].target_at.isoformat(),
                            'predicted_aqi': pts[0].predicted_aqi,
                            'category': pts[0].predicted_category,
                            'drivers': pts[0].feature_drivers[:3],
                        },
                        'next_24h': {
                            'target_at': pts[-1].target_at.isoformat(),
                            'predicted_aqi': pts[-1].predicted_aqi,
                            'category': pts[-1].predicted_category,
                            'drivers': pts[-1].feature_drivers[:3],
                        },
                        'min_predicted_aqi': min(p.predicted_aqi for p in pts),
                        'max_predicted_aqi': max(p.predicted_aqi for p in pts),
                    }
                    citations.append(
                        {
                            'table': 'AQIForecast',
                            'location': focus_loc.city,
                            'timestamp': origin.isoformat(),
                            'summary': (
                                f'24h forecast by {active_mv.model_family} ({active_mv.version_tag}): '
                                f'+1h={pts[0].predicted_aqi:.1f}, +24h={pts[-1].predicted_aqi:.1f}'
                            ),
                        }
                    )
        outdoor_info = compute_best_outdoor_windows(focus_loc)

    active_model = ModelVersion.objects.filter(is_active=True).order_by('-created_at').first()
    drift_latest = DriftReport.objects.select_related('model_version').order_by('-checked_at').first()
    recent_anomalies = list(
        AnomalyEvent.objects.select_related('location')
        .filter(is_demo=False)
        .order_by('-observed_at')[:5]
    )
    latest_run = IngestionRun.objects.order_by('-started_at').first()

    ml_info: dict[str, Any] = {}
    if active_model is not None:
        ml_info['active_model'] = {
            'version_tag': active_model.version_tag,
            'model_family': active_model.model_family,
            'mae': active_model.mae,
            'rmse': active_model.rmse,
            'mae_24h': active_model.mae_24h,
            'rmse_24h': active_model.rmse_24h,
            'comparison_summary': active_model.comparison_summary,
        }
        citations.append(
            {
                'table': 'ModelVersion',
                'location': 'Global',
                'timestamp': active_model.created_at.isoformat(),
                'summary': f'Active {active_model.model_family}: MAE={active_model.mae:.2f}, RMSE={active_model.rmse:.2f}',
            }
        )
    if drift_latest is not None:
        ml_info['latest_drift'] = {
            'overall_status': drift_latest.overall_status,
            'target_psi': drift_latest.target_psi,
            'alerts': drift_latest.alerts[:4],
            'checked_at': drift_latest.checked_at.isoformat(),
        }
    if recent_anomalies:
        ml_info['recent_anomalies'] = [
            {
                'city': a.location.city,
                'observed_at': a.observed_at.isoformat(),
                'detector': a.detector,
                'severity': a.severity,
                'reason': a.reason,
            }
            for a in recent_anomalies
        ]
    if latest_run is not None:
        ml_info['latest_ingestion_run'] = {
            'source': latest_run.source,
            'job_type': latest_run.job_type,
            'status': latest_run.status,
            'inserted': latest_run.records_inserted,
            'updated': latest_run.records_updated,
            'finished_at': latest_run.finished_at.isoformat() if latest_run.finished_at else None,
        }

    return {
        'status': 'ok',
        'tracked_cities': tracked_cities,
        'matched_cities': [l.city for l in matched],
        'intents': {
            'compare': wants_compare,
            'forecast': wants_forecast,
            'outside': wants_outside,
            'history': wants_history,
            'ml_meta': wants_ml_meta,
            'current': wants_current,
        },
        'latest_by_city': latest_by_city,
        'history_stats': history_stats,
        'forecast_info': forecast_info,
        'outdoor_info': outdoor_info,
        'ml_info': ml_info,
        'citations': citations,
    }


def _synthesize_deterministic_answer(facts: dict[str, Any]) -> tuple[str, bool]:
    """Generate an exact, strictly data-backed response (or honest refusal) without an LLM key."""
    status = facts['status']
    cities_str = ', '.join(facts.get('tracked_cities') or [])

    if status == 'unknown_location':
        return (
            f"I don't know — there is no stored data for {facts['unknown_city']}. "
            f'This platform currently tracks: {cities_str}.'
        ), False

    if status == 'out_of_horizon':
        return (
            "I don't have stored forecasts beyond the 24-hour forecast horizon. "
            'Please ask about historical readings, current conditions, or the next 24 hours.'
        ), False

    if status == 'out_of_scope':
        return (
            "I don't have stored air quality data to answer that question. "
            f'I can only answer from stored observations, 24-hour forecasts, anomalies, drift reports, and model benchmarks for: {cities_str}.'
        ), False

    latest = facts.get('latest_by_city') or {}
    if not latest and not facts.get('ml_info'):
        return (
            "I don't know — no stored observations or model records are currently in the database. "
            'Run the ingestion pipeline first to populate real readings.'
        ), False

    intents = facts['intents']
    parts: list[str] = []

    if intents['ml_meta'] and facts.get('ml_info'):
        ml = facts['ml_info']
        if 'active_model' in ml:
            am = ml['active_model']
            comp_str = '; '.join(
                f"{c['label']}: MAE={c['mae']:.2f}, RMSE={c['rmse']:.2f}"
                for c in am.get('comparison_summary', [])
            )
            parts.append(
                f"Active model is {am['version_tag']} ({am['model_family']}) with held-out Test MAE={am['mae']:.2f} "
                f"and RMSE={am['rmse']:.2f} (24h MAE={am['mae_24h']:.2f}, 24h RMSE={am['rmse_24h']:.2f}). "
                f'Benchmark comparison: {comp_str}.'
            )
        if 'latest_drift' in ml:
            dr = ml['latest_drift']
            parts.append(
                f"Latest drift check status is '{dr['overall_status']}' (target PSI={dr['target_psi']:.3f})."
            )
        if 'recent_anomalies' in ml:
            top_a = ml['recent_anomalies'][0]
            parts.append(
                f"Most recent anomaly: {top_a['city']} ({top_a['severity']}, {top_a['detector']}) — {top_a['reason']}."
            )

    if intents['compare'] and latest:
        ranked = sorted(
            [v for v in latest.values() if v.get('cpcb_aqi') is not None],
            key=lambda x: x['cpcb_aqi'],
        )
        if ranked:
            cleanest = ranked[0]
            most_polluted = ranked[-1]
            rows_txt = ', '.join(
                f"{item['city']}: AQI {item['cpcb_aqi']} ({item['cpcb_category']})"
                for item in ranked
            )
            parts.append(
                f'Based on stored real observations ({rows_txt}), '
                f"{cleanest['city']} is currently cleanest (AQI {cleanest['cpcb_aqi']}) and "
                f"{most_polluted['city']} is highest (AQI {most_polluted['cpcb_aqi']})."
            )

    if intents['outside'] and facts.get('outdoor_info'):
        out = facts['outdoor_info']
        if out.get('available'):
            win = out.get('best_3h_window')
            bh = out['best_hour']
            if win:
                parts.append(
                    f"Best 3-hour outdoor window in {facts['forecast_info']['city'] if facts.get('forecast_info') else 'selected city'}: "
                    f"{win['start_local']} to {win['end_local']} (forecast avg AQI {win['avg_aqi']}, {win['category']}). "
                    f"Cleanest hour: {bh['local_time']} (AQI {bh['predicted_aqi']}). {out['verdict']}"
                )
            else:
                parts.append(
                    f"Cleanest forecast hour is {bh['local_time']} (AQI {bh['predicted_aqi']}, {bh['category']}). {out['verdict']}"
                )
        else:
            parts.append(out.get('reason', "I don't have stored forecast data to recommend an outdoor window."))

    if intents['forecast'] and facts.get('forecast_info'):
        fc = facts['forecast_info']
        drivers = fc['next_1h'].get('drivers') or []
        drv_str = ', '.join(
            f"{d['label']} ({d['contribution']:+.1f})" for d in drivers[:3]
        )
        parts.append(
            f"24h forecast for {fc['city']} from origin {fc['forecast_origin']} using {fc['model_family']}: "
            f"+1h predicted AQI is {fc['next_1h']['predicted_aqi']:.1f} ({fc['next_1h']['category']}), "
            f"+24h is {fc['next_24h']['predicted_aqi']:.1f} ({fc['next_24h']['category']}), "
            f"range {fc['min_predicted_aqi']:.1f}–{fc['max_predicted_aqi']:.1f}. "
            + (f'Top SHAP drivers: {drv_str}.' if drv_str else '')
        )

    if intents['history'] and facts.get('history_stats') and not intents['compare']:
        for hs in facts['history_stats'][:3]:
            parts.append(
                f"{hs['city']} (trailing 7d stored history): avg AQI {hs['avg_aqi_7d']}, "
                f"min {hs['min_aqi_7d']}, max {hs['max_aqi_7d']}, avg PM2.5 {hs['avg_pm25_7d']} ug/m3."
            )

    if not parts and latest:
        # Default current summary for matched/primary city.
        sample = list(latest.values())[:3]
        summaries = []
        for s in sample:
            advice = get_cpcb_health_advice(s['cpcb_aqi'], s['dominant_pollutant'])
            summaries.append(
                f"{s['city']} at {s['observed_at']}: CPCB AQI {s['cpcb_aqi']} ({s['cpcb_category']}, "
                f"dominant {s['dominant_pollutant'] or 'N/A'}), PM2.5={s['pm25']} ug/m3, "
                f"Temp={s['temperature_c']} C, Wind={s['wind_speed_ms']} m/s. {advice['summary']}"
            )
        parts.append(' '.join(summaries))

    if not parts:
        return (
            "I don't have enough stored data matching that specific query. "
            f'Tracked cities: {cities_str}.'
        ), False

    return ' '.join(parts), True


def _optional_gemini_synthesis(question: str, facts: dict[str, Any]) -> str | None:
    """Optionally polish grounded facts via Gemini API if GEMINI_API_KEY env var is set."""
    api_key = os.getenv('GEMINI_API_KEY', '').strip()
    if not api_key or facts['status'] != 'ok':
        return None

    system_instruction = (
        'You are a strict data-grounded air quality assistant. '
        'Answer ONLY using the JSON facts supplied below. Never invent numbers, dates, or cities. '
        'If the JSON lacks the answer, explicitly say "I don\'t know based on the project\'s stored data."'
    )
    payload = {
        'contents': [
            {
                'parts': [
                    {
                        'text': f"{system_instruction}\n\nStored Data JSON:\n{json.dumps(facts, default=str)}\n\nQuestion: {question}"
                    }
                ]
            }
        ],
        'generationConfig': {'temperature': 0.1, 'maxOutputTokens': 350},
    }
    try:
        resp = httpx.post(
            'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent',
            params={'key': api_key},
            json=payload,
            timeout=10.0,
        )
        resp.raise_for_status()
        candidates = resp.json().get('candidates') or []
        if candidates:
            parts = (candidates[0].get('content') or {}).get('parts') or []
            if parts and parts[0].get('text'):
                return parts[0]['text'].strip()
    except Exception:
        return None
    return None


def answer_data_question(
    question: str,
    selected_city_slug: str | None = None,
    include_demo: bool = False,
) -> dict[str, Any]:
    """Answer a user question strictly from stored project records and return citations."""
    cleaned = (question or '').strip()
    if not cleaned:
        return {
            'answer': 'Please enter a question about stored air quality readings, forecasts, anomalies, or models.',
            'grounded': False,
            'citations': [],
            'engine': 'deterministic_grounded',
        }

    facts = _build_grounded_facts(
        cleaned,
        selected_city_slug=selected_city_slug,
        include_demo=include_demo,
    )
    det_answer, grounded = _synthesize_deterministic_answer(facts)
    llm_answer = _optional_gemini_synthesis(cleaned, facts) if grounded else None

    return {
        'answer': llm_answer or det_answer,
        'grounded': grounded,
        'citations': facts.get('citations', []),
        'engine': 'gemini_grounded' if llm_answer else 'deterministic_grounded',
    }
