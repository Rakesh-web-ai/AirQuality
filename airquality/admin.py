from django.contrib import admin

from .models import (
    AirQualityObservation,
    AlertEvent,
    AlertRule,
    AnomalyEvent,
    APIKey,
    AQIForecast,
    DriftReport,
    IngestionRun,
    ModelVersion,
    MonitoringLocation,
)


@admin.register(MonitoringLocation)
class MonitoringLocationAdmin(admin.ModelAdmin):
    list_display = ('name', 'city', 'country', 'area_type', 'location_kind', 'is_active', 'is_demo')
    list_filter = ('area_type', 'location_kind', 'is_active', 'is_demo')
    search_fields = ('name', 'city', 'country', 'slug', 'sensor_id')


@admin.register(AirQualityObservation)
class AirQualityObservationAdmin(admin.ModelAdmin):
    list_display = (
        'location',
        'observed_at',
        'source',
        'cpcb_aqi',
        'cpcb_category',
        'dominant_pollutant',
        'quality_status',
        'is_forecast',
        'is_demo',
    )
    list_filter = ('source', 'quality_status', 'is_forecast', 'is_demo', 'cpcb_category')
    search_fields = ('location__name', 'location__city', 'dominant_pollutant')
    date_hierarchy = 'observed_at'


@admin.register(IngestionRun)
class IngestionRunAdmin(admin.ModelAdmin):
    list_display = (
        'source',
        'job_type',
        'status',
        'started_at',
        'records_fetched',
        'records_inserted',
        'records_updated',
        'duplicates_skipped',
        'records_rejected',
        'gaps_detected',
    )
    list_filter = ('source', 'job_type', 'status')
    date_hierarchy = 'started_at'


@admin.register(APIKey)
class APIKeyAdmin(admin.ModelAdmin):
    list_display = ('name', 'prefix', 'user', 'is_active', 'last_used_at', 'created_at')
    list_filter = ('is_active',)
    search_fields = ('name', 'prefix', 'user__username')


@admin.register(AlertRule)
class AlertRuleAdmin(admin.ModelAdmin):
    list_display = ('user', 'location', 'metric', 'threshold', 'is_active', 'created_at')
    list_filter = ('metric', 'is_active')


@admin.register(AlertEvent)
class AlertEventAdmin(admin.ModelAdmin):
    list_display = ('location', 'metric', 'observed_value', 'threshold', 'acknowledged', 'triggered_at')
    list_filter = ('metric', 'acknowledged')


@admin.register(ModelVersion)
class ModelVersionAdmin(admin.ModelAdmin):
    list_display = ('version_tag', 'model_family', 'is_active', 'is_winner', 'mae', 'rmse', 'mae_24h', 'rmse_24h', 'created_at')
    list_filter = ('model_family', 'is_active', 'is_winner')


@admin.register(AQIForecast)
class AQIForecastAdmin(admin.ModelAdmin):
    list_display = ('location', 'model_version', 'forecast_origin', 'horizon_hours', 'predicted_aqi', 'predicted_category')
    list_filter = ('model_version', 'predicted_category')


@admin.register(AnomalyEvent)
class AnomalyEventAdmin(admin.ModelAdmin):
    list_display = ('location', 'observed_at', 'detector', 'metric', 'observed_value', 'severity', 'acknowledged')
    list_filter = ('detector', 'severity', 'acknowledged', 'is_demo')


@admin.register(DriftReport)
class DriftReportAdmin(admin.ModelAdmin):
    list_display = ('model_version', 'checked_at', 'overall_status', 'target_psi', 'baseline_test_rmse', 'prediction_rmse_recent')
    list_filter = ('overall_status',)
