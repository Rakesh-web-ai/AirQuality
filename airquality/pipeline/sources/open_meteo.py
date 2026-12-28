from __future__ import annotations

import email.utils
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

logger = logging.getLogger('airquality.pipeline.open_meteo')


class OpenMeteoClient:
    """Client for Open-Meteo hourly Air Quality and Weather APIs (real public data)."""

    AIR_QUALITY_URL = 'https://air-quality-api.open-meteo.com/v1/air-quality'
    WEATHER_FORECAST_URL = 'https://api.open-meteo.com/v1/forecast'
    WEATHER_ARCHIVE_URL = 'https://archive-api.open-meteo.com/v1/archive'

    AQ_HOURLY_FIELDS = 'pm10,pm2_5,carbon_monoxide,nitrogen_dioxide,sulphur_dioxide,ozone'
    WEATHER_HOURLY_FIELDS = (
        'temperature_2m,relative_humidity_2m,wind_speed_10m,'
        'wind_direction_10m,surface_pressure,precipitation'
    )

    def __init__(
        self,
        client: httpx.Client | None = None,
        timeout: float = 20.0,
        max_retries: int = 3,
    ) -> None:
        self._owns_client = client is None
        self.client = client or httpx.Client(timeout=timeout)
        self.max_retries = max_retries

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> OpenMeteoClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _get_json(self, url: str, params: dict[str, Any]) -> tuple[dict[str, Any], datetime]:
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.client.get(url, params=params)
                if resp.status_code in {429, 500, 502, 503, 504}:
                    raise httpx.HTTPStatusError(
                        f'Transient Open-Meteo status {resp.status_code}',
                        request=resp.request,
                        response=resp,
                    )
                resp.raise_for_status()
                server_now = _parse_http_date(resp.headers.get('Date'))
                return resp.json(), server_now
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(0.5 * (2 ** (attempt - 1)))
        raise RuntimeError(f'Open-Meteo request failed for {url}: {last_exc}')

    def fetch_recent(
        self,
        location,
        past_days: int = 2,
        forecast_days: int = 2,
    ) -> list[dict[str, Any]]:
        """Fetch recent actual hours and short-range reference forecasts via past_days/forecast_days."""
        past_days = max(1, min(past_days, 92))
        forecast_days = max(0, min(forecast_days, 5))

        aq_params = {
            'latitude': location.latitude,
            'longitude': location.longitude,
            'hourly': self.AQ_HOURLY_FIELDS,
            'past_days': past_days,
            'forecast_days': forecast_days,
            'timezone': 'UTC',
        }
        weather_params = {
            'latitude': location.latitude,
            'longitude': location.longitude,
            'hourly': self.WEATHER_HOURLY_FIELDS,
            'wind_speed_unit': 'ms',
            'past_days': past_days,
            'forecast_days': forecast_days,
            'timezone': 'UTC',
        }

        aq_json, server_now = self._get_json(self.AIR_QUALITY_URL, aq_params)
        weather_json, _ = self._get_json(self.WEATHER_FORECAST_URL, weather_params)
        return self._merge_hourly_payloads(location, aq_json, weather_json, server_now)

    def fetch_range(
        self,
        location,
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        """Fetch historical hourly air quality and weather between explicit dates (inclusive)."""
        if end_date < start_date:
            raise ValueError('end_date must be >= start_date')

        aq_params = {
            'latitude': location.latitude,
            'longitude': location.longitude,
            'hourly': self.AQ_HOURLY_FIELDS,
            'start_date': start_date.isoformat(),
            'end_date': end_date.isoformat(),
            'timezone': 'UTC',
        }
        aq_json, server_now = self._get_json(self.AIR_QUALITY_URL, aq_params)

        # Open-Meteo archive API covers historical weather > 5 days old; forecast API covers recent days.
        cutoff = server_now.date() - timedelta(days=5)
        weather_by_time: dict[str, dict[str, Any]] = {}

        if start_date <= cutoff:
            archive_end = min(end_date, cutoff)
            archive_params = {
                'latitude': location.latitude,
                'longitude': location.longitude,
                'hourly': self.WEATHER_HOURLY_FIELDS,
                'wind_speed_unit': 'ms',
                'start_date': start_date.isoformat(),
                'end_date': archive_end.isoformat(),
                'timezone': 'UTC',
            }
            archive_json, _ = self._get_json(self.WEATHER_ARCHIVE_URL, archive_params)
            weather_by_time.update(_hourly_rows_by_timestamp(archive_json))

        if end_date > cutoff:
            recent_start = max(start_date, cutoff + timedelta(days=1))
            recent_params = {
                'latitude': location.latitude,
                'longitude': location.longitude,
                'hourly': self.WEATHER_HOURLY_FIELDS,
                'wind_speed_unit': 'ms',
                'start_date': recent_start.isoformat(),
                'end_date': end_date.isoformat(),
                'timezone': 'UTC',
            }
            recent_json, _ = self._get_json(self.WEATHER_FORECAST_URL, recent_params)
            weather_by_time.update(_hourly_rows_by_timestamp(recent_json))

        return self._merge_hourly_dicts(
            location,
            _hourly_rows_by_timestamp(aq_json),
            weather_by_time,
            server_now,
        )

    def _merge_hourly_payloads(
        self,
        location,
        aq_json: dict[str, Any],
        weather_json: dict[str, Any],
        reference_now: datetime,
    ) -> list[dict[str, Any]]:
        return self._merge_hourly_dicts(
            location,
            _hourly_rows_by_timestamp(aq_json),
            _hourly_rows_by_timestamp(weather_json),
            reference_now,
        )

    def _merge_hourly_dicts(
        self,
        location,
        aq_by_time: dict[str, dict[str, Any]],
        weather_by_time: dict[str, dict[str, Any]],
        reference_now: datetime,
    ) -> list[dict[str, Any]]:
        all_timestamps = sorted(set(aq_by_time) | set(weather_by_time))
        records: list[dict[str, Any]] = []

        for ts in all_timestamps:
            observed_at = _parse_iso_utc(ts)
            aq = aq_by_time.get(ts, {})
            wx = weather_by_time.get(ts, {})
            is_forecast = observed_at > reference_now

            record = {
                'location_id': location.id,
                'observed_at': observed_at,
                'source': 'open_meteo',
                'is_forecast': is_forecast,
                'is_demo': False,
                'pm25': aq.get('pm2_5'),
                'pm10': aq.get('pm10'),
                'no2': aq.get('nitrogen_dioxide'),
                'so2': aq.get('sulphur_dioxide'),
                'o3': aq.get('ozone'),
                'co_ug_m3': aq.get('carbon_monoxide'),
                'temperature_c': wx.get('temperature_2m'),
                'humidity_pct': wx.get('relative_humidity_2m'),
                'wind_speed_ms': wx.get('wind_speed_10m'),
                'wind_direction_deg': wx.get('wind_direction_10m'),
                'surface_pressure_hpa': wx.get('surface_pressure'),
                'precipitation_mm': wx.get('precipitation'),
                'raw_payload': {'air_quality': aq, 'weather': wx},
            }
            # Skip timestamps where every pollutant & weather field is null (e.g. unpopulated trailing hours).
            if any(
                record.get(k) is not None
                for k in (
                    'pm25',
                    'pm10',
                    'no2',
                    'so2',
                    'o3',
                    'co_ug_m3',
                    'temperature_c',
                    'humidity_pct',
                    'wind_speed_ms',
                )
            ):
                records.append(record)

        return records


def _hourly_rows_by_timestamp(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    hourly = payload.get('hourly') or {}
    times = hourly.get('time') or []
    field_names = [k for k in hourly if k != 'time']
    rows: dict[str, dict[str, Any]] = {}
    for idx, ts in enumerate(times):
        row: dict[str, Any] = {}
        for name in field_names:
            series = hourly.get(name) or []
            row[name] = series[idx] if idx < len(series) else None
        rows[ts] = row
    return rows


def _parse_iso_utc(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_http_date(header_value: str | None) -> datetime:
    if header_value:
        try:
            dt = email.utils.parsedate_to_datetime(header_value)
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except (TypeError, ValueError):
            pass
    return datetime.now(timezone.utc)
