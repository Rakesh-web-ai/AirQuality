from django.contrib import admin

from .models import AirQualityObservation, IngestionRun, MonitoringLocation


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
