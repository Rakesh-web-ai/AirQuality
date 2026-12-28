from __future__ import annotations

import csv
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from airquality.pipeline.locations import ensure_default_locations


def load_legacy_csv_batches(
    csv_path: str | Path,
    batch_size: int = 2000,
    limit: int | None = None,
) -> Iterator[list[dict[str, Any]]]:
    """Stream dataset/air_quality.csv in batches tagged explicitly as is_demo=True."""
    locations = ensure_default_locations()
    city_map = {loc.city.lower(): loc for loc in locations}

    path = Path(csv_path)
    batch: list[dict[str, Any]] = []
    yielded = 0

    with path.open('r', encoding='utf-8', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            if limit is not None and yielded >= limit:
                break

            city_name = (row.get('City') or '').strip()
            location = city_map.get(city_name.lower())
            if location is None:
                continue

            observed_at = datetime.fromisoformat(row['Date'].replace('Z', '+00:00'))
            if observed_at.tzinfo is None:
                observed_at = observed_at.replace(tzinfo=timezone.utc)

            batch.append(
                {
                    'location_id': location.id,
                    'observed_at': observed_at.astimezone(timezone.utc),
                    'source': 'legacy_csv',
                    'is_forecast': False,
                    'is_demo': True,
                    'co_ug_m3': _float_or_none(row.get('CO')),
                    'no2': _float_or_none(row.get('NO2')),
                    'so2': _float_or_none(row.get('SO2')),
                    'o3': _float_or_none(row.get('O3')),
                    'pm25': _float_or_none(row.get('PM2.5')),
                    'pm10': _float_or_none(row.get('PM10')),
                    'raw_payload': {'legacy_type': row.get('Type', '')},
                }
            )
            yielded += 1

            if len(batch) >= batch_size:
                yield batch
                batch = []

    if batch:
        yield batch


def _float_or_none(raw: str | None) -> float | None:
    if raw is None or raw == '':
        return None
    return float(raw)
