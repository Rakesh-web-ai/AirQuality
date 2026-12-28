from __future__ import annotations

from datetime import timedelta
from typing import Any

import numpy as np
from scipy.stats import ks_2samp

from airquality.models import AirQualityObservation, AQIForecast, DriftReport, ModelVersion

DRIFT_FEATURES = (
    'pm25',
    'pm10',
    'no2',
    'o3',
    'temperature_c',
    'humidity_pct',
    'wind_speed_ms',
)


def compute_psi(reference: np.ndarray, current: np.ndarray, bins: int = 10) -> float:
    """Compute Population Stability Index (PSI) between reference and current arrays."""
    ref = np.asarray(reference, dtype=np.float64)
    cur = np.asarray(current, dtype=np.float64)
    ref = ref[~np.isnan(ref)]
    cur = cur[~np.isnan(cur)]
    if len(ref) < 20 or len(cur) < 10:
        return 0.0

    quantiles = np.linspace(0.0, 1.0, bins + 1)
    edges = np.unique(np.quantile(ref, quantiles))
    if len(edges) < 3:
        return 0.0
    edges[0] = -np.inf
    edges[-1] = np.inf

    ref_counts, _ = np.histogram(ref, bins=edges)
    cur_counts, _ = np.histogram(cur, bins=edges)

    eps = 1e-4
    ref_pct = np.clip(ref_counts / max(len(ref), 1), eps, None)
    cur_pct = np.clip(cur_counts / max(len(cur), 1), eps, None)
    psi = float(np.sum((cur_pct - ref_pct) * np.log(cur_pct / ref_pct)))
    return round(max(0.0, psi), 4)


def run_drift_check(
    model_version: ModelVersion | None = None,
    recent_hours: int = 72,
) -> DriftReport:
    """Evaluate feature/target distribution drift (PSI + KS) and realized forecast error drift."""
    if model_version is None:
        model_version = ModelVersion.objects.filter(is_active=True).order_by('-created_at').first()
    if model_version is None:
        raise RuntimeError('No active ModelVersion found for drift monitoring.')

    ref_qs = AirQualityObservation.objects.filter(
        is_forecast=False,
        is_demo=False,
        observed_at__gte=model_version.train_start,
        observed_at__lte=model_version.train_end,
    )
    latest_obs_dt = (
        AirQualityObservation.objects.filter(is_forecast=False, is_demo=False)
        .order_by('-observed_at')
        .values_list('observed_at', flat=True)
        .first()
    )
    if latest_obs_dt is None:
        raise RuntimeError('No real observations available for drift comparison.')

    current_start = latest_obs_dt - timedelta(hours=recent_hours)
    cur_qs = AirQualityObservation.objects.filter(
        is_forecast=False,
        is_demo=False,
        observed_at__gte=current_start,
        observed_at__lte=latest_obs_dt,
    )

    cols = list(DRIFT_FEATURES) + ['cpcb_aqi']
    ref_rows = list(ref_qs.values(*cols))
    cur_rows = list(cur_qs.values(*cols))

    feature_psi: dict[str, dict[str, Any]] = {}
    alerts: list[str] = []
    max_psi = 0.0

    for feat in DRIFT_FEATURES:
        ref_vals = np.array([r[feat] for r in ref_rows if r[feat] is not None], dtype=np.float64)
        cur_vals = np.array([r[feat] for r in cur_rows if r[feat] is not None], dtype=np.float64)
        psi_val = compute_psi(ref_vals, cur_vals)
        max_psi = max(max_psi, psi_val)

        if len(ref_vals) >= 10 and len(cur_vals) >= 10:
            ks_res = ks_2samp(ref_vals, cur_vals)
            ks_stat = round(float(ks_res.statistic), 4)
            ks_p = round(float(ks_res.pvalue), 4)
        else:
            ks_stat, ks_p = 0.0, 1.0

        f_status = 'drifted' if psi_val >= 0.25 else ('warning' if psi_val >= 0.10 else 'healthy')
        if f_status != 'healthy':
            alerts.append(f'{feat} distribution {f_status} (PSI={psi_val:.3f}, KS={ks_stat:.3f})')

        feature_psi[feat] = {
            'psi': psi_val,
            'ks_stat': ks_stat,
            'ks_pvalue': ks_p,
            'status': f_status,
        }

    ref_aqi = np.array([r['cpcb_aqi'] for r in ref_rows if r['cpcb_aqi'] is not None], dtype=np.float64)
    cur_aqi = np.array([r['cpcb_aqi'] for r in cur_rows if r['cpcb_aqi'] is not None], dtype=np.float64)
    target_psi = compute_psi(ref_aqi, cur_aqi)
    if target_psi >= 0.25:
        alerts.append(f'Target CPCB AQI distribution shifted significantly (PSI={target_psi:.3f})')
    elif target_psi >= 0.10:
        alerts.append(f'Target CPCB AQI distribution shows moderate shift (PSI={target_psi:.3f})')

    # Realized forecast accuracy check against actual observations.
    actual_lookup = {
        (o['location_id'], o['observed_at']): float(o['cpcb_aqi'])
        for o in cur_qs.filter(cpcb_aqi__isnull=False).values('location_id', 'observed_at', 'cpcb_aqi')
    }
    fc_pairs = list(
        AQIForecast.objects.filter(
            model_version=model_version,
            target_at__gte=current_start,
            target_at__lte=latest_obs_dt,
        ).values('location_id', 'target_at', 'predicted_aqi')
    )
    sq_errs: list[float] = []
    abs_errs: list[float] = []
    for fc in fc_pairs:
        actual = actual_lookup.get((fc['location_id'], fc['target_at']))
        if actual is not None:
            err = fc['predicted_aqi'] - actual
            abs_errs.append(abs(err))
            sq_errs.append(err ** 2)

    recent_mae = round(float(np.mean(abs_errs)), 4) if abs_errs else None
    recent_rmse = round(float(np.sqrt(np.mean(sq_errs))), 4) if sq_errs else None
    error_ratio = (
        round(recent_rmse / max(model_version.rmse, 1e-6), 4)
        if recent_rmse is not None
        else None
    )
    if error_ratio is not None and error_ratio >= 1.5:
        alerts.append(
            f'Recent forecast RMSE ({recent_rmse:.2f}) exceeded baseline ({model_version.rmse:.2f}) by {error_ratio:.2f}x'
        )
    elif error_ratio is not None and error_ratio >= 1.25:
        alerts.append(
            f'Recent forecast RMSE ({recent_rmse:.2f}) is elevated ({error_ratio:.2f}x baseline)'
        )

    if max_psi >= 0.25 or target_psi >= 0.25 or (error_ratio is not None and error_ratio >= 1.5):
        overall_status = 'drifted'
    elif max_psi >= 0.10 or target_psi >= 0.10 or (error_ratio is not None and error_ratio >= 1.25):
        overall_status = 'warning'
    else:
        overall_status = 'healthy'

    return DriftReport.objects.create(
        model_version=model_version,
        reference_start=model_version.train_start,
        reference_end=model_version.train_end,
        current_start=current_start,
        current_end=latest_obs_dt,
        sample_count=len(cur_rows),
        overall_status=overall_status,
        feature_psi=feature_psi,
        target_psi=target_psi,
        baseline_test_rmse=model_version.rmse,
        prediction_mae_recent=recent_mae,
        prediction_rmse_recent=recent_rmse,
        error_drift_ratio=error_ratio,
        alerts=alerts,
    )
