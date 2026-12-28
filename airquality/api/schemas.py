from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class HealthOut(BaseModel):
    status: str
    database: str
    cache: str
    latest_observation_at: datetime | None = None
    active_locations: int


class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=150)
    password: str = Field(min_length=8, max_length=128)
    email: str = ''


class TokenRequestIn(BaseModel):
    username: str
    password: str


class RefreshTokenIn(BaseModel):
    refresh_token: str


class TokenPairOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str
    expires_in: int


class UserOut(BaseModel):
    id: int
    username: str
    email: str
    is_staff: bool


class APIKeyCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)


class APIKeyOut(BaseModel):
    id: int
    name: str
    prefix: str
    is_active: bool
    last_used_at: datetime | None = None
    created_at: datetime


class APIKeyCreatedOut(APIKeyOut):
    key: str


class LocationOut(BaseModel):
    id: int
    slug: str
    name: str
    city: str
    country: str
    latitude: float
    longitude: float
    timezone_name: str
    area_type: str
    location_kind: str
    sensor_id: str | None = None
    is_active: bool
    is_demo: bool


class ObservationOut(BaseModel):
    id: int
    location_slug: str
    city: str
    observed_at: datetime
    source: str
    is_forecast: bool
    is_demo: bool
    pm25: float | None = None
    pm10: float | None = None
    no2: float | None = None
    so2: float | None = None
    o3: float | None = None
    co_mg_m3: float | None = None
    temperature_c: float | None = None
    humidity_pct: float | None = None
    wind_speed_ms: float | None = None
    wind_direction_deg: float | None = None
    surface_pressure_hpa: float | None = None
    precipitation_mm: float | None = None
    cpcb_aqi: int | None = None
    cpcb_category: str
    dominant_pollutant: str
    aqi_subindices: dict[str, int]
    aqi_is_official_criteria: bool
    aqi_basis: str
    quality_status: str
    quality_flags: list[str]
    completeness_score: float


class HistoryBucketOut(BaseModel):
    timestamp: datetime
    cpcb_aqi_avg: float | None = None
    cpcb_aqi_max: int | None = None
    pm25_avg: float | None = None
    pm10_avg: float | None = None
    no2_avg: float | None = None
    so2_avg: float | None = None
    o3_avg: float | None = None
    co_mg_m3_avg: float | None = None
    temperature_c_avg: float | None = None
    humidity_pct_avg: float | None = None
    wind_speed_ms_avg: float | None = None
    sample_count: int


class HistoryResponseOut(BaseModel):
    location: LocationOut
    granularity: Literal['hourly', 'daily']
    include_demo: bool
    include_forecast: bool
    count: int
    observations: list[ObservationOut] | None = None
    aggregates: list[HistoryBucketOut] | None = None


class CompareLocationSummaryOut(BaseModel):
    location: LocationOut
    latest: ObservationOut | None = None
    avg_aqi_24h: float | None = None
    max_aqi_24h: int | None = None
    avg_pm25_24h: float | None = None
    samples_24h: int


class AQICalculateOut(BaseModel):
    cpcb_aqi: int | None = None
    cpcb_category: str
    dominant_pollutant: str
    subindices: dict[str, int]
    is_official_criteria: bool


class ClassifyIn(BaseModel):
    city: str = Field(min_length=1, max_length=100)
    co: float = Field(ge=0.0)
    no2: float = Field(ge=0.0)
    so2: float = Field(ge=0.0)
    o3: float = Field(ge=0.0)
    pm25: float = Field(ge=0.0)
    pm10: float = Field(ge=0.0)


class ClassifyOut(BaseModel):
    city: str
    predicted_area_type: Literal['Industrial', 'Residential']
    model_name: str
    reference_accuracies: dict[str, str]
    is_legacy_reference_metrics: bool = True


class SensorReadingIn(BaseModel):
    sensor_id: str | None = None
    location_slug: str | None = None
    location_name: str | None = None
    city: str | None = None
    country: str | None = ''
    latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    area_type: Literal['industrial', 'residential', 'mixed', 'unknown'] = 'unknown'
    observed_at: datetime
    pm25: float | None = Field(default=None, ge=0.0, le=3000.0)
    pm10: float | None = Field(default=None, ge=0.0, le=4000.0)
    no2: float | None = Field(default=None, ge=0.0, le=2000.0)
    so2: float | None = Field(default=None, ge=0.0, le=3000.0)
    o3: float | None = Field(default=None, ge=0.0, le=1500.0)
    co_mg_m3: float | None = Field(default=None, ge=0.0, le=100.0)
    co_ug_m3: float | None = Field(default=None, ge=0.0, le=100000.0)
    temperature_c: float | None = Field(default=None, ge=-70.0, le=65.0)
    humidity_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    wind_speed_ms: float | None = Field(default=None, ge=0.0, le=120.0)


class SensorIngestBatchIn(BaseModel):
    readings: list[SensorReadingIn] = Field(min_length=1, max_length=500)


class SensorIngestResultOut(BaseModel):
    run_id: int
    status: str
    records_fetched: int
    records_inserted: int
    records_updated: int
    duplicates_skipped: int
    records_rejected: int


class AlertRuleIn(BaseModel):
    location_slug: str
    metric: Literal['cpcb_aqi', 'pm25', 'pm10', 'no2', 'so2', 'o3'] = 'cpcb_aqi'
    threshold: float = Field(gt=0.0)


class AlertRuleOut(BaseModel):
    id: int
    location_slug: str
    city: str
    metric: str
    threshold: float
    is_active: bool
    created_at: datetime


class AlertEventOut(BaseModel):
    id: int
    rule_id: int
    location_slug: str
    city: str
    observed_at: datetime
    metric: str
    observed_value: float
    threshold: float
    message: str
    acknowledged: bool
    triggered_at: datetime


class IngestionRunOut(BaseModel):
    id: int
    source: str
    job_type: str
    status: str
    started_at: datetime
    finished_at: datetime | None = None
    locations_processed: int
    records_fetched: int
    records_inserted: int
    records_updated: int
    duplicates_skipped: int
    records_rejected: int
    gaps_detected: int
    error_summary: str
    metadata: dict[str, Any]


class FeatureDriverOut(BaseModel):
    feature: str
    label: str
    value: float
    contribution: float
    direction: Literal['up', 'down', 'neutral']


class ModelCandidateSummaryOut(BaseModel):
    model_family: str
    label: str
    mae: float
    rmse: float
    mae_24h: float
    rmse_24h: float
    val_rmse: float
    is_winner: bool


class ModelVersionOut(BaseModel):
    id: int
    version_tag: str
    model_family: str
    is_active: bool
    is_winner: bool
    train_start: datetime
    train_end: datetime
    val_start: datetime
    val_end: datetime
    test_start: datetime
    test_end: datetime
    train_rows: int
    val_rows: int
    test_rows: int
    mae: float
    rmse: float
    mae_24h: float
    rmse_24h: float
    comparison_summary: list[ModelCandidateSummaryOut]
    training_config: dict[str, Any]
    created_at: datetime


class ForecastPointOut(BaseModel):
    horizon_hours: int
    target_at: datetime
    predicted_aqi: float
    predicted_category: str
    lower_bound: float | None = None
    upper_bound: float | None = None
    explanation_method: str
    feature_drivers: list[FeatureDriverOut]


class LocationForecastOut(BaseModel):
    location: LocationOut
    model_version: str
    model_family: str
    forecast_origin: datetime
    points: list[ForecastPointOut]


class AnomalyEventOut(BaseModel):
    id: int
    location_slug: str
    city: str
    observed_at: datetime
    detector: str
    metric: str
    observed_value: float
    expected_value: float | None = None
    anomaly_score: float
    severity: str
    reason: str
    acknowledged: bool


class DriftReportOut(BaseModel):
    id: int
    model_version: str
    checked_at: datetime
    reference_start: datetime
    reference_end: datetime
    current_start: datetime
    current_end: datetime
    sample_count: int
    overall_status: str
    target_psi: float
    baseline_test_rmse: float
    prediction_mae_recent: float | None = None
    prediction_rmse_recent: float | None = None
    error_drift_ratio: float | None = None
    feature_psi: dict[str, Any]
    alerts: list[str]


class HealthAdviceOut(BaseModel):
    aqi: int | None = None
    category: str
    level: str
    summary: str
    general_public: str
    sensitive_groups: str
    recommended_action: str
    pollutant_tip: str


class BestTimeOut(BaseModel):
    available: bool
    timezone_name: str
    reason: str | None = None
    forecast_origin: str | None = None
    model_version: str | None = None
    verdict: str | None = None
    best_hour: dict[str, Any] | None = None
    best_3h_window: dict[str, Any] | None = None
    avoid_hour: dict[str, Any] | None = None


class AssistantAskIn(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    city_slug: str | None = None
    include_demo: bool = False


class AssistantCitationOut(BaseModel):
    table: str
    location: str
    timestamp: str
    summary: str


class AssistantAskOut(BaseModel):
    answer: str
    grounded: bool
    citations: list[AssistantCitationOut]
    engine: str
