from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import shap

FEATURE_LABELS: dict[str, str] = {
    'aqi_lag_0h': 'Current AQI (t)',
    'aqi_lag_1h': 'AQI 1h ago',
    'aqi_lag_2h': 'AQI 2h ago',
    'aqi_lag_3h': 'AQI 3h ago',
    'aqi_lag_6h': 'AQI 6h ago',
    'aqi_lag_12h': 'AQI 12h ago',
    'aqi_lag_24h': 'AQI 24h ago (diurnal)',
    'aqi_lag_48h': 'AQI 48h ago',
    'aqi_roll_mean_6h': '6h Rolling Mean AQI',
    'aqi_roll_std_6h': '6h AQI Volatility',
    'aqi_roll_mean_24h': '24h Rolling Mean AQI',
    'aqi_roll_std_24h': '24h AQI Volatility',
    'aqi_diff_1h': '1h AQI Trend',
    'aqi_diff_24h': '24h AQI Change',
    'pm25_lag_0h': 'Current PM2.5 (ug/m3)',
    'pm25_lag_1h': 'PM2.5 1h ago',
    'pm25_lag_24h': 'PM2.5 24h ago',
    'pm25_roll_mean_24h': '24h Mean PM2.5',
    'pm10_lag_0h': 'Current PM10 (ug/m3)',
    'no2_lag_0h': 'Current NO2 (ug/m3)',
    'so2_lag_0h': 'Current SO2 (ug/m3)',
    'o3_lag_0h': 'Current O3 (ug/m3)',
    'co_lag_0h': 'Current CO (mg/m3)',
    'temperature_c': 'Temperature (C)',
    'humidity_pct': 'Humidity (%)',
    'wind_speed_ms': 'Wind Speed (m/s)',
    'wind_dir_sin': 'Wind Direction (N/S)',
    'wind_dir_cos': 'Wind Direction (E/W)',
    'surface_pressure_hpa': 'Surface Pressure (hPa)',
    'precipitation_mm': 'Precipitation (mm)',
    'latitude': 'Latitude',
    'longitude': 'Longitude',
    'area_type_industrial': 'Industrial Area Flag',
    'location_id': 'Location ID',
    'horizon_h': 'Forecast Horizon (h)',
    'target_hour_sin': 'Target Time of Day (sin)',
    'target_hour_cos': 'Target Time of Day (cos)',
    'target_dow_sin': 'Day of Week (sin)',
    'target_dow_cos': 'Day of Week (cos)',
    'cpcb_aqi': 'Past CPCB AQI Trajectory',
    'pm25': 'Past PM2.5 Trajectory',
    'pm10': 'Past PM10 Trajectory',
    'no2': 'Past NO2 Trajectory',
    'so2': 'Past SO2 Trajectory',
    'o3': 'Past O3 Trajectory',
    'hour_sin': 'Diurnal Cycle (sin)',
    'hour_cos': 'Diurnal Cycle (cos)',
    'dow_sin': 'Weekly Cycle (sin)',
    'dow_cos': 'Weekly Cycle (cos)',
}


def explain_lightgbm_rows(
    lgbm_forecaster,
    X_rows: pd.DataFrame,
    top_k: int = 5,
) -> list[list[dict[str, Any]]]:
    """Compute exact TreeSHAP feature drivers for each forecast row."""
    explainer = shap.TreeExplainer(lgbm_forecaster.model)
    shap_values = explainer.shap_values(X_rows)
    shap_arr = np.asarray(shap_values, dtype=np.float64)
    if shap_arr.ndim == 1:
        shap_arr = shap_arr[None, :]

    feature_names = list(X_rows.columns)
    drivers_per_row: list[list[dict[str, Any]]] = []

    for r_idx in range(len(X_rows)):
        row_shap = shap_arr[r_idx]
        order = np.argsort(np.abs(row_shap))[::-1][:top_k]
        row_drivers: list[dict[str, Any]] = []
        for f_idx in order:
            feat = feature_names[int(f_idx)]
            contrib = float(row_shap[int(f_idx)])
            val = float(X_rows.iloc[r_idx, int(f_idx)])
            row_drivers.append(
                {
                    'feature': feat,
                    'label': FEATURE_LABELS.get(feat, feat),
                    'value': round(val, 3),
                    'contribution': round(contrib, 3),
                    'direction': 'up' if contrib > 0 else ('down' if contrib < 0 else 'neutral'),
                }
            )
        drivers_per_row.append(row_drivers)

    return drivers_per_row


def explain_persistence_rows(origin_aqi: float, count: int) -> list[list[dict[str, Any]]]:
    """Explicit attribution for persistence baseline (single driver: last observed AQI)."""
    driver = [
        {
            'feature': 'aqi_lag_0h',
            'label': FEATURE_LABELS['aqi_lag_0h'],
            'value': round(float(origin_aqi), 3),
            'contribution': 0.0,
            'direction': 'neutral',
        }
    ]
    return [list(driver) for _ in range(count)]


def explain_lstm_horizons(
    lstm_forecaster,
    X_seq_one: np.ndarray,
    seq_feature_names: list[str],
    top_k: int = 5,
) -> list[list[dict[str, Any]]]:
    """Compute per-horizon input-channel attributions for one sequence sample (1, T, F)."""
    drivers_per_horizon: list[list[dict[str, Any]]] = []
    latest_step = X_seq_one[0, -1, :]

    for h_idx in range(24):
        attrs = lstm_forecaster.input_attributions(X_seq_one, h_idx)
        order = np.argsort(np.abs(attrs))[::-1][:top_k]
        drivers: list[dict[str, Any]] = []
        for f_idx in order:
            feat = seq_feature_names[int(f_idx)]
            contrib = float(attrs[int(f_idx)])
            drivers.append(
                {
                    'feature': feat,
                    'label': FEATURE_LABELS.get(feat, feat),
                    'value': round(float(latest_step[int(f_idx)]), 3),
                    'contribution': round(contrib, 3),
                    'direction': 'up' if contrib > 0 else ('down' if contrib < 0 else 'neutral'),
                }
            )
        drivers_per_horizon.append(drivers)
    return drivers_per_horizon
