from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd

from airquality.models import AirQualityObservation, MonitoringLocation
from airquality.pipeline.dedup_and_gaps import prepare_gap_handled_dataframe

SEQ_LEN = 48
HORIZON_HOURS = 24

SEQ_FEATURE_NAMES = [
    'cpcb_aqi',
    'pm25',
    'pm10',
    'no2',
    'so2',
    'o3',
    'temperature_c',
    'humidity_pct',
    'wind_speed_ms',
    'hour_sin',
    'hour_cos',
    'dow_sin',
    'dow_cos',
    'latitude',
    'longitude',
    'area_type_industrial',
]

TABULAR_FEATURE_NAMES = [
    'aqi_lag_0h',
    'aqi_lag_1h',
    'aqi_lag_2h',
    'aqi_lag_3h',
    'aqi_lag_6h',
    'aqi_lag_12h',
    'aqi_lag_24h',
    'aqi_lag_48h',
    'aqi_roll_mean_6h',
    'aqi_roll_std_6h',
    'aqi_roll_mean_24h',
    'aqi_roll_std_24h',
    'aqi_diff_1h',
    'aqi_diff_24h',
    'pm25_lag_0h',
    'pm25_lag_1h',
    'pm25_lag_24h',
    'pm25_roll_mean_24h',
    'pm10_lag_0h',
    'no2_lag_0h',
    'so2_lag_0h',
    'o3_lag_0h',
    'co_lag_0h',
    'temperature_c',
    'humidity_pct',
    'wind_speed_ms',
    'wind_dir_sin',
    'wind_dir_cos',
    'surface_pressure_hpa',
    'precipitation_mm',
    'latitude',
    'longitude',
    'area_type_industrial',
    'location_id',
    'horizon_h',
    'target_hour_sin',
    'target_hour_cos',
    'target_dow_sin',
    'target_dow_cos',
]


@dataclass
class SplitData:
    X_tab: pd.DataFrame
    y_tab: np.ndarray
    X_seq: np.ndarray
    y_seq: np.ndarray
    origin_aqi: np.ndarray
    origins: list[datetime]
    location_ids: list[int]
    start_at: datetime
    end_at: datetime


@dataclass
class ForecastDataset:
    train: SplitData
    val: SplitData
    test: SplitData
    tabular_feature_names: list[str]
    seq_feature_names: list[str]
    embargo_hours: int


def _prepare_location_frame(loc: MonitoringLocation) -> pd.DataFrame:
    """Load real non-forecast, non-demo hourly series for one location without leakage."""
    qs = AirQualityObservation.objects.filter(
        location=loc,
        is_forecast=False,
        is_demo=False,
    )
    rows = list(
        qs.order_by('observed_at').values(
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
            'wind_direction_deg',
            'surface_pressure_hpa',
            'precipitation_mm',
        )
    )
    if not rows:
        return pd.DataFrame()

    # Use shared bounded gap handler for core pollutants & weather first.
    base_df = prepare_gap_handled_dataframe(qs, max_gap_hours=3)
    extra = pd.DataFrame(rows)
    extra['observed_at'] = pd.to_datetime(extra['observed_at'], utc=True)
    extra = extra.drop_duplicates(subset=['observed_at'], keep='last').set_index('observed_at').sort_index()
    extra = extra.reindex(base_df.index)

    for col in ('wind_direction_deg', 'surface_pressure_hpa', 'precipitation_mm', 'cpcb_aqi'):
        s = pd.to_numeric(extra[col], errors='coerce').astype('float64')
        was_missing = s.isna()
        if was_missing.any():
            groups = (~was_missing).cumsum()
            run_lengths = was_missing.groupby(groups).transform('sum')
            has_left = (~was_missing).cummax()
            has_right = (~was_missing).iloc[::-1].cummax().iloc[::-1]
            eligible = was_missing & (run_lengths <= 3) & has_left & has_right
            s = s.where(~eligible, s.interpolate(method='linear', limit_area='inside'))
        base_df[col] = s

    # Add causal lag, rolling, cyclical, and location static features (strictly <= t).
    df = base_df.copy()
    for lag in (0, 1, 2, 3, 6, 12, 24, 48):
        df[f'aqi_lag_{lag}h'] = df['cpcb_aqi'].shift(lag)

    df['aqi_roll_mean_6h'] = df['cpcb_aqi'].rolling(6, min_periods=4).mean()
    df['aqi_roll_std_6h'] = df['cpcb_aqi'].rolling(6, min_periods=4).std().fillna(0.0)
    df['aqi_roll_mean_24h'] = df['cpcb_aqi'].rolling(24, min_periods=16).mean()
    df['aqi_roll_std_24h'] = df['cpcb_aqi'].rolling(24, min_periods=16).std().fillna(0.0)
    df['aqi_diff_1h'] = df['cpcb_aqi'] - df['cpcb_aqi'].shift(1)
    df['aqi_diff_24h'] = df['cpcb_aqi'] - df['cpcb_aqi'].shift(24)

    df['pm25_lag_0h'] = df['pm25']
    df['pm25_lag_1h'] = df['pm25'].shift(1)
    df['pm25_lag_24h'] = df['pm25'].shift(24)
    df['pm25_roll_mean_24h'] = df['pm25'].rolling(24, min_periods=16).mean()
    df['pm10_lag_0h'] = df['pm10']
    df['no2_lag_0h'] = df['no2']
    df['so2_lag_0h'] = df['so2']
    df['o3_lag_0h'] = df['o3']
    df['co_lag_0h'] = df['co_mg_m3']

    wind_rad = np.deg2rad(df['wind_direction_deg'].fillna(0.0))
    df['wind_dir_sin'] = np.sin(wind_rad)
    df['wind_dir_cos'] = np.cos(wind_rad)
    df['surface_pressure_hpa'] = df['surface_pressure_hpa'].fillna(1013.25)
    df['precipitation_mm'] = df['precipitation_mm'].fillna(0.0)

    hours = df.index.hour.to_numpy(dtype=float)
    dows = df.index.dayofweek.to_numpy(dtype=float)
    df['hour_sin'] = np.sin(2.0 * np.pi * hours / 24.0)
    df['hour_cos'] = np.cos(2.0 * np.pi * hours / 24.0)
    df['dow_sin'] = np.sin(2.0 * np.pi * dows / 7.0)
    df['dow_cos'] = np.cos(2.0 * np.pi * dows / 7.0)

    df['latitude'] = float(loc.latitude)
    df['longitude'] = float(loc.longitude)
    df['area_type_industrial'] = 1.0 if loc.area_type == 'industrial' else 0.0
    df['location_id'] = float(loc.id)
    return df


def _build_origin_rows(
    loc: MonitoringLocation,
    df: pd.DataFrame,
    idx_pos: int,
) -> tuple[list[dict[str, Any]], np.ndarray]:
    """Construct 24 tabular horizon rows and one (48, F_seq) sequence tensor at origin idx_pos."""
    origin_ts = df.index[idx_pos]
    row = df.iloc[idx_pos]

    base_tab = {
        col: float(row[col])
        for col in TABULAR_FEATURE_NAMES
        if col not in {'horizon_h', 'target_hour_sin', 'target_hour_cos', 'target_dow_sin', 'target_dow_cos'}
    }

    tab_rows: list[dict[str, Any]] = []
    for h in range(1, HORIZON_HOURS + 1):
        target_ts = origin_ts + timedelta(hours=h)
        t_hour = float(target_ts.hour)
        t_dow = float(target_ts.weekday())
        item = dict(base_tab)
        item['horizon_h'] = float(h)
        item['target_hour_sin'] = float(np.sin(2.0 * np.pi * t_hour / 24.0))
        item['target_hour_cos'] = float(np.cos(2.0 * np.pi * t_hour / 24.0))
        item['target_dow_sin'] = float(np.sin(2.0 * np.pi * t_dow / 7.0))
        item['target_dow_cos'] = float(np.cos(2.0 * np.pi * t_dow / 7.0))
        tab_rows.append(item)

    seq_slice = df.iloc[idx_pos - SEQ_LEN + 1 : idx_pos + 1][SEQ_FEATURE_NAMES].to_numpy(dtype=np.float32)
    return tab_rows, seq_slice


def build_forecast_dataset(
    locations: list[MonitoringLocation] | None = None,
    train_frac: float = 0.70,
    val_frac: float = 0.15,
    embargo_hours: int = 24,
) -> ForecastDataset:
    """Build chronologically split Train/Val/Test datasets with zero data leakage and 24h embargo."""
    if locations is None:
        locations = list(
            MonitoringLocation.objects.filter(
                is_active=True,
                is_demo=False,
                location_kind__in=['public_api', 'reference_station', 'personal_sensor'],
            ).order_by('id')
        )

    base_tab_cols = [
        c
        for c in TABULAR_FEATURE_NAMES
        if c not in {'horizon_h', 'target_hour_sin', 'target_hour_cos', 'target_dow_sin', 'target_dow_cos'}
    ]

    samples: list[dict[str, Any]] = []
    for loc in locations:
        df = _prepare_location_frame(loc)
        if len(df) < SEQ_LEN + HORIZON_HOURS + 10:
            continue

        # Precompute validity masks so no NaN enters sequence window, tabular origin, or 24h targets.
        seq_valid = df[SEQ_FEATURE_NAMES].notna().all(axis=1).to_numpy()
        tab_valid = df[base_tab_cols].notna().all(axis=1).to_numpy()
        aqi_arr = df['cpcb_aqi'].to_numpy(dtype=np.float64)

        for idx in range(SEQ_LEN - 1, len(df) - HORIZON_HOURS):
            if not tab_valid[idx]:
                continue
            if not seq_valid[idx - SEQ_LEN + 1 : idx + 1].all():
                continue
            target_window = aqi_arr[idx + 1 : idx + HORIZON_HOURS + 1]
            if np.isnan(target_window).any():
                continue

            tab_rows, seq_arr = _build_origin_rows(loc, df, idx)
            samples.append(
                {
                    'origin_ts': df.index[idx].to_pydatetime(),
                    'location_id': loc.id,
                    'origin_aqi': float(aqi_arr[idx]),
                    'tab_rows': tab_rows,
                    'seq_arr': seq_arr,
                    'y_vec': target_window.astype(np.float64),
                }
            )

    if not samples:
        raise ValueError('Not enough continuous real observations to construct forecasting dataset.')

    unique_origins = sorted({s['origin_ts'] for s in samples})
    n_times = len(unique_origins)
    if n_times < 12:
        raise ValueError(f'Need at least 12 distinct origin timestamps for chronological split; got {n_times}.')

    effective_embargo = min(embargo_hours, max(1, n_times // 20))
    train_end_idx = max(1, int(n_times * train_frac))
    val_start_idx = train_end_idx + effective_embargo
    val_end_idx = max(val_start_idx + 1, int(n_times * (train_frac + val_frac)))
    test_start_idx = val_end_idx + effective_embargo

    if test_start_idx >= n_times:
        raise ValueError(
            f'Insufficient timeline ({n_times} hours) after {effective_embargo}h embargo gaps.'
        )

    train_end_dt = unique_origins[train_end_idx - 1]
    val_start_dt = unique_origins[val_start_idx]
    val_end_dt = unique_origins[val_end_idx - 1]
    test_start_dt = unique_origins[test_start_idx]

    train_samples = [s for s in samples if s['origin_ts'] <= train_end_dt]
    val_samples = [s for s in samples if val_start_dt <= s['origin_ts'] <= val_end_dt]
    test_samples = [s for s in samples if s['origin_ts'] >= test_start_dt]

    if not train_samples or not val_samples or not test_samples:
        raise ValueError('One of train/val/test chronological splits ended up empty.')

    return ForecastDataset(
        train=_pack_split(train_samples),
        val=_pack_split(val_samples),
        test=_pack_split(test_samples),
        tabular_feature_names=TABULAR_FEATURE_NAMES,
        seq_feature_names=SEQ_FEATURE_NAMES,
        embargo_hours=effective_embargo,
    )


def _pack_split(split_samples: list[dict[str, Any]]) -> SplitData:
    tab_rows: list[dict[str, Any]] = []
    y_tab_list: list[np.ndarray] = []
    seq_list: list[np.ndarray] = []
    y_seq_list: list[np.ndarray] = []
    origin_aqi_list: list[float] = []
    origins: list[datetime] = []
    location_ids: list[int] = []

    for s in split_samples:
        tab_rows.extend(s['tab_rows'])
        y_tab_list.append(s['y_vec'])
        seq_list.append(s['seq_arr'])
        y_seq_list.append(s['y_vec'])
        origin_aqi_list.append(s['origin_aqi'])
        origins.append(s['origin_ts'])
        location_ids.append(s['location_id'])

    X_tab = pd.DataFrame(tab_rows, columns=TABULAR_FEATURE_NAMES)
    y_tab = np.concatenate(y_tab_list, axis=0)
    X_seq = np.stack(seq_list, axis=0)
    y_seq = np.stack(y_seq_list, axis=0)
    origin_aqi = np.array(origin_aqi_list, dtype=np.float64)

    return SplitData(
        X_tab=X_tab,
        y_tab=y_tab,
        X_seq=X_seq,
        y_seq=y_seq,
        origin_aqi=origin_aqi,
        origins=origins,
        location_ids=location_ids,
        start_at=min(origins),
        end_at=max(origins),
    )


def build_inference_inputs_for_location(
    loc: MonitoringLocation,
) -> tuple[datetime, float, pd.DataFrame, np.ndarray] | None:
    """Construct inference features (tabular 24h rows + sequence tensor) for latest valid origin."""
    df = _prepare_location_frame(loc)
    if len(df) < SEQ_LEN:
        return None

    base_tab_cols = [
        c
        for c in TABULAR_FEATURE_NAMES
        if c not in {'horizon_h', 'target_hour_sin', 'target_hour_cos', 'target_dow_sin', 'target_dow_cos'}
    ]
    seq_valid = df[SEQ_FEATURE_NAMES].notna().all(axis=1).to_numpy()
    tab_valid = df[base_tab_cols].notna().all(axis=1).to_numpy()

    for idx in range(len(df) - 1, SEQ_LEN - 2, -1):
        if tab_valid[idx] and seq_valid[idx - SEQ_LEN + 1 : idx + 1].all():
            tab_rows, seq_arr = _build_origin_rows(loc, df, idx)
            origin_dt = df.index[idx].to_pydatetime().astimezone(timezone.utc)
            origin_aqi = float(df.iloc[idx]['cpcb_aqi'])
            return origin_dt, origin_aqi, pd.DataFrame(tab_rows, columns=TABULAR_FEATURE_NAMES), seq_arr[None, :, :]
    return None
