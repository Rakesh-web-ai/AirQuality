from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from airquality.models import MonitoringLocation


def normalize_sensor_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map raw personal sensor payloads (JSON/CSV dicts) to canonical observation payloads.

    Each item must reference either `sensor_id` (linked to MonitoringLocation.sensor_id,
    auto-creating the sensor location if metadata is provided) or `location_slug`.
    """
    normalized: list[dict[str, Any]] = []
    location_cache: dict[str, MonitoringLocation] = {}

    for row in records:
        sensor_id = (row.get('sensor_id') or '').strip()
        location_slug = (row.get('location_slug') or '').strip()
        cache_key = sensor_id or location_slug
        if not cache_key:
            raise ValueError('Sensor payload must provide sensor_id or location_slug.')

        location = location_cache.get(cache_key)
        if location is None:
            if sensor_id:
                location = MonitoringLocation.objects.filter(sensor_id=sensor_id).first()
                if location is None:
                    lat = row.get('latitude')
                    lon = row.get('longitude')
                    if lat is None or lon is None:
                        raise ValueError(
                            f'Unknown sensor_id={sensor_id}; provide latitude & longitude to register.'
                        )
                    slug = f'sensor-{sensor_id}'.lower().replace('_', '-')[:80]
                    location, _ = MonitoringLocation.objects.update_or_create(
                        sensor_id=sensor_id,
                        defaults={
                            'slug': slug,
                            'name': row.get('location_name') or f'Sensor {sensor_id}',
                            'city': row.get('city') or 'Custom Sensor',
                            'country': row.get('country') or '',
                            'latitude': float(lat),
                            'longitude': float(lon),
                            'location_kind': 'personal_sensor',
                            'area_type': row.get('area_type', 'unknown'),
                            'is_active': True,
                            'is_demo': False,
                        },
                    )
            else:
                location = MonitoringLocation.objects.get(slug=location_slug)
            location_cache[cache_key] = location

        obs_raw = row.get('observed_at') or row.get('timestamp')
        if isinstance(obs_raw, datetime):
            observed_at = obs_raw
        elif isinstance(obs_raw, str) and obs_raw.strip():
            observed_at = datetime.fromisoformat(obs_raw.strip().replace('Z', '+00:00'))
        else:
            raise ValueError('Sensor payload missing observed_at/timestamp.')

        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=timezone.utc)

        payload: dict[str, Any] = {
            'location_id': location.id,
            'observed_at': observed_at.astimezone(timezone.utc),
            'source': 'personal_sensor',
            'is_forecast': False,
            'is_demo': False,
            'pm25': _to_float(row.get('pm25') if row.get('pm25') is not None else row.get('PM2.5')),
            'pm10': _to_float(row.get('pm10') if row.get('pm10') is not None else row.get('PM10')),
            'no2': _to_float(row.get('no2') if row.get('no2') is not None else row.get('NO2')),
            'so2': _to_float(row.get('so2') if row.get('so2') is not None else row.get('SO2')),
            'o3': _to_float(row.get('o3') if row.get('o3') is not None else row.get('O3')),
            'co_mg_m3': _to_float(row.get('co_mg_m3')),
            'co_ug_m3': _to_float(row.get('co_ug_m3')),
            'nh3': _to_float(row.get('nh3')),
            'temperature_c': _to_float(row.get('temperature_c')),
            'humidity_pct': _to_float(row.get('humidity_pct')),
            'wind_speed_ms': _to_float(row.get('wind_speed_ms')),
            'wind_direction_deg': _to_float(row.get('wind_direction_deg')),
            'surface_pressure_hpa': _to_float(row.get('surface_pressure_hpa')),
            'precipitation_mm': _to_float(row.get('precipitation_mm')),
            'raw_payload': json.loads(json.dumps(dict(row), default=str)),
        }
        normalized.append(payload)

    return normalized


def load_sensor_file(file_path: str | Path) -> list[dict[str, Any]]:
    """Load personal sensor records from a .json, .ndjson, or .csv file."""
    path = Path(file_path)
    suffix = path.suffix.lower()
    if suffix == '.json':
        data = json.loads(path.read_text(encoding='utf-8'))
        rows = data if isinstance(data, list) else data.get('readings', [])
    elif suffix in {'.ndjson', '.jsonl'}:
        rows = [
            json.loads(line)
            for line in path.read_text(encoding='utf-8').splitlines()
            if line.strip()
        ]
    elif suffix == '.csv':
        with path.open('r', encoding='utf-8', newline='') as f:
            rows = list(csv.DictReader(f))
    else:
        raise ValueError(f'Unsupported sensor file format: {suffix}')

    return normalize_sensor_records(rows)


def _to_float(value: Any) -> float | None:
    if value is None or value == '':
        return None
    return float(value)
