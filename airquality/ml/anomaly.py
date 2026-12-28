from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from airquality.models import (
    AirQualityObservation,
    AnomalyEvent,
    AQIForecast,
    MonitoringLocation,
)


def _severity_from_z(abs_z: float) -> str:
    if abs_z >= 6.0:
        return 'critical'
    if abs_z >= 4.5:
        return 'high'
    return 'medium'


def detect_anomalies(
    locations: list[MonitoringLocation] | None = None,
    lookback_hours: int = 168,
    z_threshold: float = 3.5,
) -> list[AnomalyEvent]:
    """Detect anomalies using trailing Robust Z-Score, Isolation Forest, and Forecast Residuals."""
    if locations is None:
        locations = list(
            MonitoringLocation.objects.filter(is_active=True, is_demo=False).order_by('id')
        )

    candidates: list[AnomalyEvent] = []

    for loc in locations:
        obs_qs = (
            AirQualityObservation.objects.filter(location=loc, is_forecast=False, is_demo=False)
            .order_by('-observed_at')[: lookback_hours + 72]
        )
        rows = list(
            obs_qs.values(
                'observed_at',
                'cpcb_aqi',
                'pm25',
                'pm10',
                'no2',
                'so2',
                'o3',
                'co_mg_m3',
                'temperature_c',
                'humidity_pct',
                'wind_speed_ms',
            )
        )
        if len(rows) < 30:
            continue

        rows.reverse()
        df = pd.DataFrame(rows)
        df['observed_at'] = pd.to_datetime(df['observed_at'], utc=True)
        df = df.set_index('observed_at').sort_index()

        eval_cutoff = df.index.max() - timedelta(hours=lookback_hours)

        # 1. Causal trailing Robust Z-Score (Median / MAD over trailing 72h, excluding point t).
        for metric in ('cpcb_aqi', 'pm25'):
            series = pd.to_numeric(df[metric], errors='coerce')
            for idx in range(24, len(df)):
                ts = df.index[idx]
                if ts < eval_cutoff:
                    continue
                val = series.iloc[idx]
                if pd.isna(val):
                    continue
                history = series.iloc[max(0, idx - 72) : idx].dropna()
                if len(history) < 20:
                    continue
                med = float(np.median(history))
                mad = float(np.median(np.abs(history - med)))
                scale = max(1.4826 * mad, 5.0 if metric == 'cpcb_aqi' else 3.0)
                robust_z = abs(float(val) - med) / scale
                if robust_z >= z_threshold:
                    candidates.append(
                        AnomalyEvent(
                            location=loc,
                            observed_at=ts.to_pydatetime(),
                            detector='robust_zscore',
                            metric=metric,
                            observed_value=round(float(val), 2),
                            expected_value=round(med, 2),
                            anomaly_score=round(float(robust_z), 3),
                            severity=_severity_from_z(robust_z),
                            reason=(
                                f'{metric.upper()}={float(val):.1f} vs trailing 72h median '
                                f'{med:.1f} (robust z={robust_z:.2f})'
                            )[:255],
                            is_demo=False,
                        )
                    )

        # 2. Multivariate IsolationForest on pollutant + weather profiles.
        iso_cols = ['pm25', 'pm10', 'no2', 'o3', 'temperature_c', 'humidity_pct', 'wind_speed_ms']
        iso_df = df[iso_cols].apply(pd.to_numeric, errors='coerce').dropna()
        if len(iso_df) >= 48:
            iso = IsolationForest(contamination=0.02, random_state=42)
            labels = iso.fit_predict(iso_df.to_numpy(dtype=np.float64))
            scores = -iso.score_samples(iso_df.to_numpy(dtype=np.float64))
            for pos, (ts, lbl) in enumerate(zip(iso_df.index, labels)):
                if ts < eval_cutoff or lbl != -1:
                    continue
                aqi_val = df.loc[ts, 'cpcb_aqi']
                obs_val = float(aqi_val) if pd.notna(aqi_val) else float(iso_df.iloc[pos]['pm25'])
                score = float(scores[pos])
                candidates.append(
                    AnomalyEvent(
                        location=loc,
                        observed_at=ts.to_pydatetime(),
                        detector='isolation_forest',
                        metric='multivariate',
                        observed_value=round(obs_val, 2),
                        expected_value=None,
                        anomaly_score=round(score, 4),
                        severity='high' if score >= 0.65 else 'medium',
                        reason=(
                            f'Multivariate pollutant/weather outlier (PM2.5={iso_df.iloc[pos]["pm25"]:.1f}, '
                            f'NO2={iso_df.iloc[pos]["no2"]:.1f}, wind={iso_df.iloc[pos]["wind_speed_ms"]:.1f} m/s)'
                        )[:255],
                        is_demo=False,
                    )
                )

        # 3. Forecast residual spikes comparing stored forecasts against realized observations.
        realized_map = {
            ts.to_pydatetime(): float(val)
            for ts, val in df['cpcb_aqi'].dropna().items()
            if ts >= eval_cutoff
        }
        if realized_map:
            fc_qs = (
                AQIForecast.objects.select_related('model_version')
                .filter(location=loc, target_at__in=list(realized_map.keys()))
                .order_by('-forecast_origin')
            )
            seen_targets: set[datetime] = set()
            for fc in fc_qs:
                t_utc = fc.target_at.astimezone(timezone.utc)
                if t_utc in seen_targets:
                    continue
                seen_targets.add(t_utc)
                actual = realized_map.get(t_utc)
                if actual is None:
                    continue
                residual = abs(actual - fc.predicted_aqi)
                threshold = max(45.0, 2.5 * float(fc.model_version.rmse))
                if residual >= threshold:
                    ratio = residual / max(float(fc.model_version.rmse), 1.0)
                    candidates.append(
                        AnomalyEvent(
                            location=loc,
                            observed_at=t_utc,
                            detector='forecast_residual',
                            metric='cpcb_aqi',
                            observed_value=round(actual, 2),
                            expected_value=round(fc.predicted_aqi, 2),
                            anomaly_score=round(ratio, 3),
                            severity='critical' if ratio >= 4.0 else 'high',
                            reason=(
                                f'Observed AQI {actual:.0f} diverged from forecast {fc.predicted_aqi:.0f} '
                                f'by {residual:.1f} pts'
                            )[:255],
                            is_demo=False,
                        )
                    )

    if not candidates:
        return []

    AnomalyEvent.objects.bulk_create(
        candidates,
        batch_size=500,
        update_conflicts=True,
        unique_fields=['location', 'observed_at', 'detector', 'metric'],
        update_fields=['observed_value', 'expected_value', 'anomaly_score', 'severity', 'reason'],
    )
    return candidates
