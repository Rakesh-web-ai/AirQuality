from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd

from .validators import ValidatedObservation


def deduplicate_observations(
    records: list[ValidatedObservation],
) -> tuple[list[ValidatedObservation], int]:
    """Deduplicate observations within a batch by (location_id, observed_at, source, is_forecast).

    Retains the higher-completeness observation when duplicates share a key.
    """
    deduped: dict[tuple[int, datetime, str, bool], ValidatedObservation] = {}
    duplicates = 0

    for item in records:
        key = (item.location_id, item.observed_at, item.source, item.is_forecast)
        existing = deduped.get(key)
        if existing is None:
            deduped[key] = item
        else:
            duplicates += 1
            if item.completeness_score >= existing.completeness_score:
                deduped[key] = item

    return list(deduped.values()), duplicates


def detect_missing_hours(
    location,
    start_at: datetime,
    end_at: datetime,
    source: str,
    is_forecast: bool = False,
) -> list[datetime]:
    """Identify missing hourly UTC timestamps for a location/source within [start_at, end_at]."""
    from airquality.models import AirQualityObservation

    start_hour = start_at.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    end_hour = end_at.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    if end_hour < start_hour:
        return []

    existing = set(
        AirQualityObservation.objects.filter(
            location=location,
            source=source,
            is_forecast=is_forecast,
            observed_at__gte=start_hour,
            observed_at__lte=end_hour,
        ).values_list('observed_at', flat=True)
    )
    existing_utc = {
        dt.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        for dt in existing
    }

    missing: list[datetime] = []
    cursor = start_hour
    while cursor <= end_hour:
        if cursor not in existing_utc:
            missing.append(cursor)
        cursor += timedelta(hours=1)
    return missing


def prepare_gap_handled_dataframe(
    observations_qs,
    max_gap_hours: int = 3,
) -> pd.DataFrame:
    """Build an hourly UTC-indexed DataFrame with bounded short-gap interpolation.

    Short gaps (<= max_gap_hours) are linearly interpolated strictly between valid neighbors
    and flagged via `<col>_imputed`. Long outages remain NaN (`is_long_gap=True`) so no fake
    long-horizon measurements are ever invented.
    """
    columns = [
        'observed_at',
        'pm25',
        'pm10',
        'no2',
        'so2',
        'o3',
        'co_mg_m3',
        'temperature_c',
        'humidity_pct',
        'wind_speed_ms',
        'cpcb_aqi',
    ]
    rows = list(observations_qs.order_by('observed_at').values(*columns))
    if not rows:
        return pd.DataFrame(columns=columns[1:])

    df = pd.DataFrame(rows)
    df['observed_at'] = pd.to_datetime(df['observed_at'], utc=True)
    df = df.drop_duplicates(subset=['observed_at'], keep='last').set_index('observed_at').sort_index()

    full_index = pd.date_range(df.index.min(), df.index.max(), freq='1h', tz='UTC')
    df = df.reindex(full_index)

    numeric_cols = [c for c in columns[1:] if c != 'cpcb_aqi']
    for col in numeric_cols:
        df[col] = pd.to_numeric(df[col], errors='coerce').astype('float64')
        was_missing = df[col].isna()
        if max_gap_hours > 0 and was_missing.any():
            # Only interpolate contiguous gaps whose full length is <= max_gap_hours
            # and that are bounded by observed points on both sides.
            groups = (~was_missing).cumsum()
            run_lengths = was_missing.groupby(groups).transform('sum')
            has_left = (~was_missing).cummax()
            has_right = (~was_missing).iloc[::-1].cummax().iloc[::-1]
            eligible = was_missing & (run_lengths <= max_gap_hours) & has_left & has_right

            interpolated = df[col].interpolate(method='linear', limit_area='inside')
            df[col] = df[col].where(~eligible, interpolated)
        df[f'{col}_imputed'] = was_missing & df[col].notna()

    df['is_long_gap'] = df['pm25'].isna() & df['pm10'].isna()
    return df
