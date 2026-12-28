from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx
from django.conf import settings


class OpenAQClient:
    """Optional OpenAQ v3 ground-station adapter when OPENAQ_API_KEY is configured."""

    BASE_URL = 'https://api.openaq.org/v3'

    PARAMETER_MAP = {
        'pm25': 'pm25',
        'pm10': 'pm10',
        'no2': 'no2',
        'so2': 'so2',
        'o3': 'o3',
        'co': 'co_mg_m3',
    }

    def __init__(
        self,
        api_key: str | None = None,
        client: httpx.Client | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.api_key = (api_key if api_key is not None else settings.OPENAQ_API_KEY).strip()
        if not self.api_key:
            raise RuntimeError('OPENAQ_API_KEY is not configured; skipping OpenAQ source.')
        self._owns_client = client is None
        self.client = client or httpx.Client(
            timeout=timeout,
            headers={'X-API-Key': self.api_key},
        )

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> OpenAQClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def fetch_nearest_latest(
        self,
        location,
        radius_meters: int = 25000,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Fetch latest measurements from OpenAQ stations near a MonitoringLocation."""
        loc_resp = self.client.get(
            f'{self.BASE_URL}/locations',
            params={
                'coordinates': f'{location.latitude},{location.longitude}',
                'radius': radius_meters,
                'limit': 5,
            },
        )
        loc_resp.raise_for_status()
        stations = loc_resp.json().get('results') or []
        if not stations:
            return []

        bucket: dict[datetime, dict[str, Any]] = {}
        for station in stations[:3]:
            station_id = station.get('id')
            sensors = {
                s['id']: (s.get('parameter') or {}).get('name', '').lower()
                for s in (station.get('sensors') or [])
                if s.get('id') is not None
            }
            if not station_id:
                continue

            meas_resp = self.client.get(
                f'{self.BASE_URL}/locations/{station_id}/latest',
                params={'limit': limit},
            )
            meas_resp.raise_for_status()
            for item in meas_resp.json().get('results') or []:
                param_name = sensors.get(item.get('sensorsId'))
                canonical_field = self.PARAMETER_MAP.get(param_name or '')
                if not canonical_field:
                    continue

                raw_dt = (item.get('datetime') or {}).get('utc')
                val = item.get('value')
                if not raw_dt or val is None:
                    continue

                obs_dt = datetime.fromisoformat(raw_dt.replace('Z', '+00:00')).astimezone(timezone.utc)
                obs_dt = obs_dt.replace(minute=0, second=0, microsecond=0)

                row = bucket.setdefault(
                    obs_dt,
                    {
                        'location_id': location.id,
                        'observed_at': obs_dt,
                        'source': 'openaq',
                        'is_forecast': False,
                        'is_demo': False,
                        'raw_payload': {'openaq_station_id': station_id},
                    },
                )
                row.setdefault(canonical_field, float(val))

        return list(bucket.values())
