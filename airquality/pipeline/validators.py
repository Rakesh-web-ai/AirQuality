from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .aqi import compute_cpcb_aqi

CORE_FIELDS = (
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

POLLUTANT_FIELDS = ('pm25', 'pm10', 'no2', 'so2', 'o3', 'co_mg_m3')


class RawObservationPayload(BaseModel):
    """Validates incoming raw air quality and weather readings from APIs, sensors, or CSV."""

    model_config = ConfigDict(extra='ignore')

    location_id: int
    observed_at: datetime
    source: str
    is_forecast: bool = False
    is_demo: bool = False

    pm25: float | None = Field(default=None, ge=0.0, le=3000.0)
    pm10: float | None = Field(default=None, ge=0.0, le=4000.0)
    no2: float | None = Field(default=None, ge=0.0, le=2000.0)
    so2: float | None = Field(default=None, ge=0.0, le=3000.0)
    o3: float | None = Field(default=None, ge=0.0, le=1500.0)
    co_mg_m3: float | None = Field(default=None, ge=0.0, le=100.0)
    co_ug_m3: float | None = Field(default=None, ge=0.0, le=100000.0)
    nh3: float | None = Field(default=None, ge=0.0, le=2000.0)

    temperature_c: float | None = Field(default=None, ge=-70.0, le=65.0)
    humidity_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    wind_speed_ms: float | None = Field(default=None, ge=0.0, le=120.0)
    wind_direction_deg: float | None = Field(default=None, ge=0.0, le=360.0)
    surface_pressure_hpa: float | None = Field(default=None, ge=500.0, le=1100.0)
    precipitation_mm: float | None = Field(default=None, ge=0.0, le=500.0)

    raw_payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator('observed_at')
    @classmethod
    def normalize_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @model_validator(mode='after')
    def normalize_units_and_check_presence(self) -> RawObservationPayload:
        if self.co_mg_m3 is None and self.co_ug_m3 is not None:
            self.co_mg_m3 = round(self.co_ug_m3 / 1000.0, 6)

        has_any_signal = any(
            getattr(self, field) is not None
            for field in (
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
        if not has_any_signal:
            raise ValueError('Observation must contain at least one non-null pollutant or weather measurement.')
        return self


class ValidatedObservation(BaseModel):
    """Normalized, quality-annotated observation ready for deduplication and persistence."""

    location_id: int
    observed_at: datetime
    source: str
    is_forecast: bool
    is_demo: bool

    pm25: float | None
    pm10: float | None
    no2: float | None
    so2: float | None
    o3: float | None
    co_mg_m3: float | None
    nh3: float | None

    temperature_c: float | None
    humidity_pct: float | None
    wind_speed_ms: float | None
    wind_direction_deg: float | None
    surface_pressure_hpa: float | None
    precipitation_mm: float | None

    cpcb_aqi: int | None
    cpcb_category: str
    dominant_pollutant: str
    aqi_subindices: dict[str, int]
    aqi_is_official_criteria: bool
    aqi_basis: str

    quality_status: str
    quality_flags: list[str]
    missing_fields: list[str]
    completeness_score: float
    raw_payload: dict[str, Any]


def validate_observation(raw: dict[str, Any]) -> ValidatedObservation:
    """Validate raw payload, calculate quality flags & completeness, and compute snapshot CPCB AQI."""
    parsed = RawObservationPayload.model_validate(raw)

    quality_flags: list[str] = []
    if parsed.pm25 is not None and parsed.pm10 is not None and (parsed.pm10 + 1e-6) < parsed.pm25:
        quality_flags.append('pm10_below_pm25')

    if all(getattr(parsed, field) is None for field in POLLUTANT_FIELDS):
        quality_flags.append('all_pollutants_missing')

    missing_fields = [field for field in CORE_FIELDS if getattr(parsed, field) is None]
    completeness_score = round((len(CORE_FIELDS) - len(missing_fields)) / len(CORE_FIELDS), 4)

    if quality_flags:
        quality_status = 'suspect'
    elif missing_fields:
        quality_status = 'partial'
    else:
        quality_status = 'complete'

    aqi_result = compute_cpcb_aqi(
        {
            'pm25': parsed.pm25,
            'pm10': parsed.pm10,
            'no2': parsed.no2,
            'so2': parsed.so2,
            'o3': parsed.o3,
            'co_mg_m3': parsed.co_mg_m3,
            'nh3': parsed.nh3,
        }
    )

    return ValidatedObservation(
        location_id=parsed.location_id,
        observed_at=parsed.observed_at,
        source=parsed.source,
        is_forecast=parsed.is_forecast,
        is_demo=parsed.is_demo,
        pm25=parsed.pm25,
        pm10=parsed.pm10,
        no2=parsed.no2,
        so2=parsed.so2,
        o3=parsed.o3,
        co_mg_m3=parsed.co_mg_m3,
        nh3=parsed.nh3,
        temperature_c=parsed.temperature_c,
        humidity_pct=parsed.humidity_pct,
        wind_speed_ms=parsed.wind_speed_ms,
        wind_direction_deg=parsed.wind_direction_deg,
        surface_pressure_hpa=parsed.surface_pressure_hpa,
        precipitation_mm=parsed.precipitation_mm,
        cpcb_aqi=aqi_result.aqi,
        cpcb_category=aqi_result.category,
        dominant_pollutant=aqi_result.dominant_pollutant,
        aqi_subindices=aqi_result.subindices,
        aqi_is_official_criteria=aqi_result.is_official_criteria,
        aqi_basis='hourly_reading',
        quality_status=quality_status,
        quality_flags=quality_flags,
        missing_fields=missing_fields,
        completeness_score=completeness_score,
        raw_payload=parsed.raw_payload,
    )
