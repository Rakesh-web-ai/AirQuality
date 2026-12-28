from django.conf import settings
from django.db import models


class MonitoringLocation(models.Model):
    """Geographic station, city grid, or personal sensor emitting air quality data."""

    AREA_CHOICES = [
        ('industrial', 'Industrial'),
        ('residential', 'Residential'),
        ('mixed', 'Mixed'),
        ('unknown', 'Unknown'),
    ]

    KIND_CHOICES = [
        ('public_api', 'Public API Grid'),
        ('reference_station', 'Reference Station'),
        ('personal_sensor', 'Personal Sensor'),
        ('legacy_dataset', 'Legacy Dataset'),
    ]

    slug = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=120)
    city = models.CharField(max_length=80, db_index=True)
    country = models.CharField(max_length=80, blank=True, default='')
    latitude = models.FloatField()
    longitude = models.FloatField()
    timezone_name = models.CharField(max_length=64, default='UTC')
    area_type = models.CharField(max_length=20, choices=AREA_CHOICES, default='unknown')
    location_kind = models.CharField(max_length=24, choices=KIND_CHOICES, default='public_api')
    sensor_id = models.CharField(max_length=80, null=True, blank=True, unique=True)
    is_active = models.BooleanField(default=True, db_index=True)
    is_demo = models.BooleanField(default=False, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['city', 'name']

    def __str__(self) -> str:
        return f'{self.name} ({self.city})'


class AirQualityObservation(models.Model):
    """Time-series observation of air pollutants, weather, and CPCB AQI."""

    SOURCE_CHOICES = [
        ('open_meteo', 'Open-Meteo'),
        ('openaq', 'OpenAQ'),
        ('personal_sensor', 'Personal Sensor'),
        ('legacy_csv', 'Legacy CSV (Demo)'),
    ]

    QUALITY_CHOICES = [
        ('complete', 'Complete'),
        ('partial', 'Partial'),
        ('suspect', 'Suspect'),
        ('imputed', 'Imputed'),
    ]

    AQI_BASIS_CHOICES = [
        ('rolling_24h_8h', 'Rolling 24h/8h CPCB'),
        ('hourly_reading', 'Hourly Snapshot Proxy'),
    ]

    location = models.ForeignKey(
        MonitoringLocation,
        on_delete=models.CASCADE,
        related_name='observations',
    )
    observed_at = models.DateTimeField(db_index=True)
    source = models.CharField(max_length=32, choices=SOURCE_CHOICES, db_index=True)
    is_forecast = models.BooleanField(default=False, db_index=True)
    is_demo = models.BooleanField(default=False, db_index=True)

    # Canonical pollutant units: PM/NO2/SO2/O3/NH3 in ug/m3, CO in mg/m3.
    pm25 = models.FloatField(null=True, blank=True)
    pm10 = models.FloatField(null=True, blank=True)
    no2 = models.FloatField(null=True, blank=True)
    so2 = models.FloatField(null=True, blank=True)
    o3 = models.FloatField(null=True, blank=True)
    co_mg_m3 = models.FloatField(null=True, blank=True)
    nh3 = models.FloatField(null=True, blank=True)

    # Canonical weather units.
    temperature_c = models.FloatField(null=True, blank=True)
    humidity_pct = models.FloatField(null=True, blank=True)
    wind_speed_ms = models.FloatField(null=True, blank=True)
    wind_direction_deg = models.FloatField(null=True, blank=True)
    surface_pressure_hpa = models.FloatField(null=True, blank=True)
    precipitation_mm = models.FloatField(null=True, blank=True)

    # CPCB IND-AQI breakdown.
    cpcb_aqi = models.IntegerField(null=True, blank=True, db_index=True)
    cpcb_category = models.CharField(max_length=24, blank=True, default='')
    dominant_pollutant = models.CharField(max_length=16, blank=True, default='')
    aqi_subindices = models.JSONField(default=dict, blank=True)
    aqi_is_official_criteria = models.BooleanField(default=False)
    aqi_basis = models.CharField(
        max_length=24,
        choices=AQI_BASIS_CHOICES,
        default='hourly_reading',
    )

    # Data quality & lineage.
    quality_status = models.CharField(
        max_length=20,
        choices=QUALITY_CHOICES,
        default='complete',
        db_index=True,
    )
    quality_flags = models.JSONField(default=list, blank=True)
    missing_fields = models.JSONField(default=list, blank=True)
    completeness_score = models.FloatField(default=1.0)
    raw_payload = models.JSONField(default=dict, blank=True)

    ingested_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-observed_at', 'location_id']
        constraints = [
            models.UniqueConstraint(
                fields=['location', 'observed_at', 'source', 'is_forecast'],
                name='uq_obs_location_time_source_forecast',
            ),
        ]
        indexes = [
            models.Index(fields=['location', '-observed_at'], name='idx_obs_loc_time_desc'),
            models.Index(fields=['source', 'is_demo', '-observed_at'], name='idx_obs_source_demo_time'),
            models.Index(fields=['is_forecast', '-observed_at'], name='idx_obs_forecast_time'),
        ]

    def __str__(self) -> str:
        tag = 'DEMO ' if self.is_demo else ''
        return f'{tag}{self.location.slug} @ {self.observed_at.isoformat()} (AQI={self.cpcb_aqi})'


class IngestionRun(models.Model):
    """Audit log for scheduled polls, historical backfills, and sensor imports."""

    JOB_TYPES = [
        ('scheduled_poll', 'Scheduled Poll'),
        ('historical_backfill', 'Historical Backfill'),
        ('sensor_ingest', 'Sensor Ingest'),
        ('csv_import', 'Legacy CSV Import'),
    ]

    STATUS_CHOICES = [
        ('running', 'Running'),
        ('success', 'Success'),
        ('partial', 'Partial'),
        ('failed', 'Failed'),
    ]

    source = models.CharField(max_length=32, db_index=True)
    job_type = models.CharField(max_length=32, choices=JOB_TYPES)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default='running', db_index=True)
    started_at = models.DateTimeField(auto_now_add=True, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    locations_processed = models.PositiveIntegerField(default=0)
    records_fetched = models.PositiveIntegerField(default=0)
    records_inserted = models.PositiveIntegerField(default=0)
    records_updated = models.PositiveIntegerField(default=0)
    duplicates_skipped = models.PositiveIntegerField(default=0)
    records_rejected = models.PositiveIntegerField(default=0)
    gaps_detected = models.PositiveIntegerField(default=0)
    error_summary = models.TextField(blank=True, default='')
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-started_at']

    def __str__(self) -> str:
        return f'{self.source}/{self.job_type} [{self.status}] @ {self.started_at}'


class APIKey(models.Model):
    """Hashed API keys for programmatic and personal sensor clients (plaintext never stored)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='api_keys',
    )
    name = models.CharField(max_length=80)
    prefix = models.CharField(max_length=16, db_index=True)
    key_hash = models.CharField(max_length=64, unique=True)
    is_active = models.BooleanField(default=True, db_index=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self) -> str:
        return f'{self.name} ({self.prefix}...)'


class AlertRule(models.Model):
    """User-defined threshold rule evaluated against incoming real observations."""

    METRIC_CHOICES = [
        ('cpcb_aqi', 'CPCB AQI'),
        ('pm25', 'PM2.5 (ug/m3)'),
        ('pm10', 'PM10 (ug/m3)'),
        ('no2', 'NO2 (ug/m3)'),
        ('so2', 'SO2 (ug/m3)'),
        ('o3', 'O3 (ug/m3)'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='alert_rules',
    )
    location = models.ForeignKey(
        MonitoringLocation,
        on_delete=models.CASCADE,
        related_name='alert_rules',
    )
    metric = models.CharField(max_length=16, choices=METRIC_CHOICES, default='cpcb_aqi')
    threshold = models.FloatField()
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self) -> str:
        return f'{self.user} | {self.location.slug} {self.metric} >= {self.threshold}'


class AlertEvent(models.Model):
    """Triggered alert record (avoids direct FK to TimescaleDB hypertable for partitioning compatibility)."""

    rule = models.ForeignKey(
        AlertRule,
        on_delete=models.CASCADE,
        related_name='events',
    )
    location = models.ForeignKey(
        MonitoringLocation,
        on_delete=models.CASCADE,
        related_name='alert_events',
    )
    observation_id_ref = models.BigIntegerField(null=True, blank=True)
    observed_at = models.DateTimeField(db_index=True)
    metric = models.CharField(max_length=16)
    observed_value = models.FloatField()
    threshold = models.FloatField()
    message = models.CharField(max_length=255)
    acknowledged = models.BooleanField(default=False, db_index=True)
    triggered_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-triggered_at']
        constraints = [
            models.UniqueConstraint(
                fields=['rule', 'observed_at'],
                name='uq_alert_rule_observed_at',
            ),
        ]

    def __str__(self) -> str:
        return self.message


class ModelVersion(models.Model):
    """Registered forecasting model version with chronological split metrics and artifacts."""

    FAMILY_CHOICES = [
        ('persistence', 'Persistence Baseline'),
        ('lightgbm', 'LightGBM'),
        ('lstm', 'LSTM'),
    ]

    version_tag = models.CharField(max_length=80, unique=True)
    model_family = models.CharField(max_length=24, choices=FAMILY_CHOICES, db_index=True)
    is_active = models.BooleanField(default=False, db_index=True)
    is_winner = models.BooleanField(default=False)
    artifact_path = models.CharField(max_length=255, blank=True, default='')
    feature_names = models.JSONField(default=list, blank=True)

    train_start = models.DateTimeField()
    train_end = models.DateTimeField()
    val_start = models.DateTimeField()
    val_end = models.DateTimeField()
    test_start = models.DateTimeField()
    test_end = models.DateTimeField()
    train_rows = models.PositiveIntegerField(default=0)
    val_rows = models.PositiveIntegerField(default=0)
    test_rows = models.PositiveIntegerField(default=0)

    mae = models.FloatField()
    rmse = models.FloatField()
    mae_24h = models.FloatField()
    rmse_24h = models.FloatField()
    metrics_by_horizon = models.JSONField(default=dict, blank=True)
    comparison_summary = models.JSONField(default=list, blank=True)
    training_config = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self) -> str:
        badge = 'ACTIVE ' if self.is_active else ''
        return f'{badge}{self.version_tag} ({self.model_family}, RMSE={self.rmse:.2f})'


class AQIForecast(models.Model):
    """24-hour-ahead hourly AQI forecast with uncertainty bounds and SHAP/feature drivers."""

    location = models.ForeignKey(
        MonitoringLocation,
        on_delete=models.CASCADE,
        related_name='forecasts',
    )
    model_version = models.ForeignKey(
        ModelVersion,
        on_delete=models.CASCADE,
        related_name='forecasts',
    )
    forecast_origin = models.DateTimeField(db_index=True)
    target_at = models.DateTimeField(db_index=True)
    horizon_hours = models.PositiveSmallIntegerField()
    predicted_aqi = models.FloatField()
    predicted_category = models.CharField(max_length=24)
    lower_bound = models.FloatField(null=True, blank=True)
    upper_bound = models.FloatField(null=True, blank=True)
    explanation_method = models.CharField(max_length=32, default='tree_shap')
    feature_drivers = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['location_id', 'target_at']
        constraints = [
            models.UniqueConstraint(
                fields=['location', 'model_version', 'forecast_origin', 'target_at'],
                name='uq_forecast_loc_ver_origin_target',
            ),
        ]
        indexes = [
            models.Index(fields=['location', '-forecast_origin', 'horizon_hours'], name='idx_fc_loc_origin_h'),
        ]

    def __str__(self) -> str:
        return f'{self.location.slug} +{self.horizon_hours}h @ {self.target_at}: {self.predicted_aqi:.1f}'


class AnomalyEvent(models.Model):
    """Detected air quality or sensor anomaly."""

    DETECTOR_CHOICES = [
        ('robust_zscore', 'Rolling Robust Z-Score'),
        ('isolation_forest', 'Isolation Forest'),
        ('forecast_residual', 'Forecast Residual Spike'),
    ]

    SEVERITY_CHOICES = [
        ('medium', 'Medium'),
        ('high', 'High'),
        ('critical', 'Critical'),
    ]

    location = models.ForeignKey(
        MonitoringLocation,
        on_delete=models.CASCADE,
        related_name='anomalies',
    )
    observed_at = models.DateTimeField(db_index=True)
    detector = models.CharField(max_length=32, choices=DETECTOR_CHOICES, db_index=True)
    metric = models.CharField(max_length=24)
    observed_value = models.FloatField()
    expected_value = models.FloatField(null=True, blank=True)
    anomaly_score = models.FloatField()
    severity = models.CharField(max_length=16, choices=SEVERITY_CHOICES, default='medium', db_index=True)
    reason = models.CharField(max_length=255)
    is_demo = models.BooleanField(default=False, db_index=True)
    acknowledged = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-observed_at']
        constraints = [
            models.UniqueConstraint(
                fields=['location', 'observed_at', 'detector', 'metric'],
                name='uq_anomaly_loc_time_det_metric',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.location.slug} {self.detector} ({self.severity}): {self.reason}'


class DriftReport(models.Model):
    """Data drift (PSI/KS) and realized prediction-error drift report."""

    STATUS_CHOICES = [
        ('healthy', 'Healthy'),
        ('warning', 'Warning'),
        ('drifted', 'Drifted'),
    ]

    model_version = models.ForeignKey(
        ModelVersion,
        on_delete=models.CASCADE,
        related_name='drift_reports',
    )
    checked_at = models.DateTimeField(auto_now_add=True, db_index=True)
    reference_start = models.DateTimeField()
    reference_end = models.DateTimeField()
    current_start = models.DateTimeField()
    current_end = models.DateTimeField()
    sample_count = models.PositiveIntegerField(default=0)
    overall_status = models.CharField(max_length=16, choices=STATUS_CHOICES, default='healthy', db_index=True)
    feature_psi = models.JSONField(default=dict, blank=True)
    target_psi = models.FloatField(default=0.0)
    baseline_test_rmse = models.FloatField()
    prediction_mae_recent = models.FloatField(null=True, blank=True)
    prediction_rmse_recent = models.FloatField(null=True, blank=True)
    error_drift_ratio = models.FloatField(null=True, blank=True)
    alerts = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ['-checked_at']

    def __str__(self) -> str:
        return f'DriftReport [{self.overall_status}] for {self.model_version.version_tag}'
