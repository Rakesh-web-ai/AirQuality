from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx
from django.core.management import call_command

from airquality.models import AirQualityObservation, IngestionRun, MonitoringLocation
from airquality.pipeline.dedup_and_gaps import deduplicate_observations, prepare_gap_handled_dataframe
from airquality.pipeline.ingest import IngestionPipeline
from airquality.pipeline.locations import ensure_default_locations
from airquality.pipeline.sources.open_meteo import OpenMeteoClient
from airquality.pipeline.validators import validate_observation


def test_deduplication_prefers_more_complete_record():
    dt = datetime(2025, 5, 1, 12, 0, tzinfo=timezone.utc)
    sparse = validate_observation(
        {'location_id': 1, 'observed_at': dt, 'source': 'personal_sensor', 'pm25': 25.0}
    )
    rich = validate_observation(
        {
            'location_id': 1,
            'observed_at': dt,
            'source': 'personal_sensor',
            'pm25': 26.0,
            'pm10': 40.0,
            'no2': 18.0,
            'temperature_c': 24.0,
            'humidity_pct': 55.0,
        }
    )
    deduped, skipped = deduplicate_observations([sparse, rich])
    assert skipped == 1
    assert len(deduped) == 1
    assert deduped[0].pm25 == 26.0


@pytest.mark.django_db
def test_missing_value_handler_interpolates_short_gaps_only():
    loc = MonitoringLocation.objects.create(
        slug='gap-city',
        name='Gap City',
        city='Gap City',
        latitude=19.0,
        longitude=72.8,
    )
    base = datetime(2025, 5, 1, 0, 0, tzinfo=timezone.utc)
    # Present at h=0, h=3 (2h gap -> interpolated), and h=10 (6h gap -> NOT interpolated).
    for h, pm in [(0, 20.0), (3, 50.0), (10, 90.0)]:
        AirQualityObservation.objects.create(
            location=loc,
            observed_at=base + timedelta(hours=h),
            source='open_meteo',
            pm25=pm,
        )

    df = prepare_gap_handled_dataframe(AirQualityObservation.objects.filter(location=loc), max_gap_hours=3)
    assert df.loc[base + timedelta(hours=1), 'pm25'] == pytest.approx(30.0)
    assert bool(df.loc[base + timedelta(hours=1), 'pm25_imputed']) is True
    assert bool(df.loc[base + timedelta(hours=4), 'is_long_gap']) is True
    assert bool(df.loc[base + timedelta(hours=6), 'is_long_gap']) is True
    assert df.loc[base + timedelta(hours=4), 'pm25'] != df.loc[base + timedelta(hours=4), 'pm25']  # NaN
    assert df.loc[base + timedelta(hours=6), 'pm25'] != df.loc[base + timedelta(hours=6), 'pm25']  # NaN


@pytest.mark.django_db
@respx.mock
def test_open_meteo_poll_idempotent_with_gap_detection():
    ensure_default_locations()
    respx.get(OpenMeteoClient.AIR_QUALITY_URL).mock(
        return_value=httpx.Response(
            200,
            headers={'Date': 'Thu, 01 May 2025 13:00:00 GMT'},
            json={
                'hourly': {
                    # Missing 12:00 creates 1 missing hour gap between 11:00 and 13:00.
                    'time': ['2025-05-01T11:00', '2025-05-01T13:00', '2025-05-01T14:00'],
                    'pm10': [80.0, 90.0, 85.0],
                    'pm2_5': [42.0, 48.0, 44.0],
                    'carbon_monoxide': [900.0, 1100.0, 1000.0],
                    'nitrogen_dioxide': [32.0, 35.0, 30.0],
                    'sulphur_dioxide': [12.0, 14.0, 11.0],
                    'ozone': [45.0, 50.0, 52.0],
                }
            },
        )
    )
    respx.get(OpenMeteoClient.WEATHER_FORECAST_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                'hourly': {
                    'time': ['2025-05-01T11:00', '2025-05-01T13:00', '2025-05-01T14:00'],
                    'temperature_2m': [30.0, 32.0, 33.0],
                    'relative_humidity_2m': [45.0, 40.0, 38.0],
                    'wind_speed_10m': [2.5, 3.0, 3.2],
                    'wind_direction_10m': [180.0, 190.0, 195.0],
                    'surface_pressure': [1008.0, 1007.5, 1007.0],
                    'precipitation': [0.0, 0.0, 0.0],
                }
            },
        )
    )

    pipeline = IngestionPipeline()
    run1 = pipeline.poll_open_meteo(city_slug='delhi')
    assert run1.status == 'success'
    assert run1.records_inserted == 3
    assert run1.records_updated == 0
    assert run1.gaps_detected == 1

    actual_obs = AirQualityObservation.objects.filter(location__slug='delhi', is_forecast=False)
    forecast_obs = AirQualityObservation.objects.filter(location__slug='delhi', is_forecast=True)
    assert actual_obs.count() == 2
    assert forecast_obs.count() == 1
    assert actual_obs.first().is_demo is False
    assert actual_obs.first().co_mg_m3 in (0.9, 1.1)

    # Re-running the same window must update without creating duplicates.
    run2 = pipeline.poll_open_meteo(city_slug='delhi')
    assert run2.records_inserted == 0
    assert run2.records_updated == 3
    assert AirQualityObservation.objects.filter(location__slug='delhi').count() == 3


@pytest.mark.django_db
def test_sensor_ingest_and_legacy_csv_demo_labeling(tmp_path: Path):
    pipeline = IngestionPipeline()

    sensor_file = tmp_path / 'sensor.json'
    sensor_file.write_text(
        """
        [
          {
            "sensor_id": "pms5003-lab-01",
            "location_name": "Home Rooftop Sensor",
            "city": "Bengaluru",
            "country": "India",
            "latitude": 12.9716,
            "longitude": 77.5946,
            "observed_at": "2025-05-01T10:00:00Z",
            "pm25": 35.5,
            "pm10": 62.0,
            "temperature_c": 27.4,
            "humidity_pct": 58.0
          }
        ]
        """,
        encoding='utf-8',
    )
    call_command('ingest_air_quality', mode='ingest-sensor', file=str(sensor_file))
    sensor_obs = AirQualityObservation.objects.get(source='personal_sensor')
    assert sensor_obs.is_demo is False
    assert sensor_obs.location.sensor_id == 'pms5003-lab-01'
    assert sensor_obs.cpcb_aqi is not None

    csv_run = pipeline.import_legacy_dataset(limit=50)
    assert csv_run.status == 'success'
    assert csv_run.records_inserted == 50
    legacy_obs = AirQualityObservation.objects.filter(source='legacy_csv')
    assert legacy_obs.count() == 50
    assert len(legacy_obs) == 50
    assert all(o.is_demo is True for o in legacy_obs)
    assert IngestionRun.objects.count() >= 2


@pytest.mark.django_db
@respx.mock
def test_management_commands_backfill_and_scheduler_run_once():
    respx.get(OpenMeteoClient.AIR_QUALITY_URL).mock(
        return_value=httpx.Response(
            200,
            headers={'Date': 'Thu, 01 May 2025 13:00:00 GMT'},
            json={
                'hourly': {
                    'time': ['2025-05-01T11:00', '2025-05-01T12:00'],
                    'pm10': [60.0, 62.0],
                    'pm2_5': [30.0, 31.0],
                    'carbon_monoxide': [500.0, 520.0],
                    'nitrogen_dioxide': [20.0, 21.0],
                    'sulphur_dioxide': [8.0, 9.0],
                    'ozone': [40.0, 42.0],
                }
            },
        )
    )
    respx.get(OpenMeteoClient.WEATHER_FORECAST_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                'hourly': {
                    'time': ['2025-05-01T11:00', '2025-05-01T12:00'],
                    'temperature_2m': [25.0, 26.0],
                    'relative_humidity_2m': [50.0, 48.0],
                    'wind_speed_10m': [2.0, 2.2],
                    'wind_direction_10m': [120.0, 125.0],
                    'surface_pressure': [1010.0, 1009.5],
                    'precipitation': [0.0, 0.0],
                }
            },
        )
    )

    call_command('ingest_air_quality', mode='backfill', days=7, city='delhi')
    assert AirQualityObservation.objects.filter(location__slug='delhi').count() == 2

    call_command('run_scheduler', run_once=True)
    assert IngestionRun.objects.filter(job_type='scheduled_poll', status='success').exists()
