from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from airquality.models import AirQualityObservation, MonitoringLocation
from airquality.pipeline.aqi import compute_cpcb_aqi, compute_subindex, enrich_rolling_cpcb_aqi
from airquality.pipeline.validators import validate_observation


def test_cpcb_subindex_exact_breakpoints():
    assert compute_subindex('pm25', 0.0) == 0
    assert compute_subindex('pm25', 30.0) == 50
    assert compute_subindex('pm25', 60.0) == 100
    assert compute_subindex('pm25', 120.0) == 300
    assert compute_subindex('pm25', 250.0) == 400
    assert compute_subindex('pm25', 900.0) == 500
    assert compute_subindex('co_mg_m3', 1.0) == 50
    assert compute_subindex('co_mg_m3', 2.0) == 100


def test_cpcb_overall_aqi_and_official_criteria():
    res = compute_cpcb_aqi({'pm25': 75.0, 'pm10': 80.0, 'no2': 30.0})
    assert res.dominant_pollutant == 'PM2.5'
    assert res.aqi == 150
    assert res.category == 'Moderate'
    assert res.is_official_criteria is True

    partial = compute_cpcb_aqi({'no2': 60.0, 'so2': 20.0})
    assert partial.is_official_criteria is False
    assert partial.aqi == 76
    assert partial.category == 'Satisfactory'


def test_validation_normalizes_co_flags_anomalies_and_tracks_missing():
    obs = validate_observation(
        {
            'location_id': 1,
            'observed_at': '2025-05-01T10:00:00Z',
            'source': 'open_meteo',
            'pm25': 50.0,
            'pm10': 40.0,  # physically suspect: PM10 < PM2.5
            'co_ug_m3': 1500.0,  # converts to 1.5 mg/m3
            'temperature_c': 28.0,
        }
    )
    assert obs.co_mg_m3 == pytest.approx(1.5)
    assert obs.quality_status == 'suspect'
    assert 'pm10_below_pm25' in obs.quality_flags
    assert 'humidity_pct' in obs.missing_fields
    assert obs.cpcb_aqi is not None


def test_validation_rejects_impossible_values():
    with pytest.raises(ValidationError):
        validate_observation(
            {
                'location_id': 1,
                'observed_at': datetime(2025, 5, 1, tzinfo=timezone.utc),
                'source': 'personal_sensor',
                'pm25': -12.0,
            }
        )

    with pytest.raises(ValidationError):
        validate_observation(
            {
                'location_id': 1,
                'observed_at': datetime(2025, 5, 1, tzinfo=timezone.utc),
                'source': 'personal_sensor',
                'humidity_pct': 140.0,
            }
        )

    with pytest.raises(ValidationError):
        validate_observation(
            {
                'location_id': 1,
                'observed_at': datetime(2025, 5, 1, tzinfo=timezone.utc),
                'source': 'personal_sensor',
            }
        )


@pytest.mark.django_db
def test_rolling_cpcb_aqi_enrichment_uses_24h_window():
    loc = MonitoringLocation.objects.create(
        slug='test-city',
        name='Test City',
        city='Test City',
        latitude=28.6,
        longitude=77.2,
    )
    start = datetime(2025, 6, 1, 0, 0, tzinfo=timezone.utc)
    rows = []
    for h in range(24):
        rows.append(
            AirQualityObservation(
                location=loc,
                observed_at=start + timedelta(hours=h),
                source='open_meteo',
                is_forecast=False,
                is_demo=False,
                pm25=60.0 if h < 23 else 240.0,
                pm10=80.0,
                no2=30.0,
                cpcb_aqi=100,
                cpcb_category='Satisfactory',
                aqi_basis='hourly_reading',
            )
        )
    AirQualityObservation.objects.bulk_create(rows)

    updated = enrich_rolling_cpcb_aqi(loc, start, start + timedelta(hours=23), source='open_meteo')
    assert updated >= 1
    last_obs = AirQualityObservation.objects.get(location=loc, observed_at=start + timedelta(hours=23))
    assert last_obs.aqi_basis == 'rolling_24h_8h'
    # 24h mean of 23*60 + 240 = 67.5 -> Moderate (~126), not instantaneous 240 (~392).
    assert 120 <= last_obs.cpcb_aqi <= 135
