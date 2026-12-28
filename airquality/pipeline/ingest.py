from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import transaction
from pydantic import ValidationError

from airquality.models import AirQualityObservation, IngestionRun, MonitoringLocation

from .aqi import enrich_rolling_cpcb_aqi
from .dedup_and_gaps import deduplicate_observations, detect_missing_hours
from .locations import ensure_default_locations
from .sources.legacy_csv import load_legacy_csv_batches
from .sources.open_meteo import OpenMeteoClient
from .sources.openaq import OpenAQClient
from .sources.sensors import load_sensor_file, normalize_sensor_records
from .validators import ValidatedObservation, validate_observation

logger = logging.getLogger('airquality.pipeline.ingest')


class IngestionPipeline:
    """Validates, deduplicates, persists, and audits air quality & weather time-series data."""

    UPDATE_FIELDS = [
        'is_demo',
        'pm25',
        'pm10',
        'no2',
        'so2',
        'o3',
        'co_mg_m3',
        'nh3',
        'temperature_c',
        'humidity_pct',
        'wind_speed_ms',
        'wind_direction_deg',
        'surface_pressure_hpa',
        'precipitation_mm',
        'cpcb_aqi',
        'cpcb_category',
        'dominant_pollutant',
        'aqi_subindices',
        'aqi_is_official_criteria',
        'aqi_basis',
        'quality_status',
        'quality_flags',
        'missing_fields',
        'completeness_score',
        'raw_payload',
    ]

    def persist_batch(
        self,
        raw_records: list[dict[str, Any]],
        run: IngestionRun | None = None,
    ) -> dict[str, int]:
        """Validate, deduplicate, and idempotently upsert a batch of raw payloads."""
        validated: list[ValidatedObservation] = []
        rejected = 0

        for raw in raw_records:
            try:
                validated.append(validate_observation(raw))
            except (ValidationError, ValueError) as exc:
                rejected += 1
                logger.warning('Rejected invalid observation: %s', exc)

        unique_records, duplicates_skipped = deduplicate_observations(validated)
        if not unique_records:
            if run:
                run.records_fetched += len(raw_records)
                run.records_rejected += rejected
                run.duplicates_skipped += duplicates_skipped
                run.save(update_fields=['records_fetched', 'records_rejected', 'duplicates_skipped'])
            return {
                'fetched': len(raw_records),
                'inserted': 0,
                'updated': 0,
                'duplicates_skipped': duplicates_skipped,
                'rejected': rejected,
            }

        loc_ids = {r.location_id for r in unique_records}
        min_dt = min(r.observed_at for r in unique_records)
        max_dt = max(r.observed_at for r in unique_records)
        sources = {r.source for r in unique_records}

        existing_keys = set(
            AirQualityObservation.objects.filter(
                location_id__in=loc_ids,
                source__in=sources,
                observed_at__gte=min_dt,
                observed_at__lte=max_dt,
            ).values_list('location_id', 'observed_at', 'source', 'is_forecast')
        )
        existing_keys_utc = {
            (
                loc_id,
                dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc),
                src,
                fc,
            )
            for loc_id, dt, src, fc in existing_keys
        }

        objs: list[AirQualityObservation] = []
        inserted = 0
        updated = 0
        for item in unique_records:
            key = (item.location_id, item.observed_at, item.source, item.is_forecast)
            if key in existing_keys_utc:
                updated += 1
            else:
                inserted += 1

            objs.append(
                AirQualityObservation(
                    location_id=item.location_id,
                    observed_at=item.observed_at,
                    source=item.source,
                    is_forecast=item.is_forecast,
                    is_demo=item.is_demo,
                    pm25=item.pm25,
                    pm10=item.pm10,
                    no2=item.no2,
                    so2=item.so2,
                    o3=item.o3,
                    co_mg_m3=item.co_mg_m3,
                    nh3=item.nh3,
                    temperature_c=item.temperature_c,
                    humidity_pct=item.humidity_pct,
                    wind_speed_ms=item.wind_speed_ms,
                    wind_direction_deg=item.wind_direction_deg,
                    surface_pressure_hpa=item.surface_pressure_hpa,
                    precipitation_mm=item.precipitation_mm,
                    cpcb_aqi=item.cpcb_aqi,
                    cpcb_category=item.cpcb_category,
                    dominant_pollutant=item.dominant_pollutant,
                    aqi_subindices=item.aqi_subindices,
                    aqi_is_official_criteria=item.aqi_is_official_criteria,
                    aqi_basis=item.aqi_basis,
                    quality_status=item.quality_status,
                    quality_flags=item.quality_flags,
                    missing_fields=item.missing_fields,
                    completeness_score=item.completeness_score,
                    raw_payload=item.raw_payload,
                )
            )

        with transaction.atomic():
            AirQualityObservation.objects.bulk_create(
                objs,
                batch_size=500,
                update_conflicts=True,
                unique_fields=['location', 'observed_at', 'source', 'is_forecast'],
                update_fields=self.UPDATE_FIELDS,
            )

        self._after_persist_notify(unique_records)

        if run:
            run.records_fetched += len(raw_records)
            run.records_inserted += inserted
            run.records_updated += updated
            run.duplicates_skipped += duplicates_skipped
            run.records_rejected += rejected
            run.save(
                update_fields=[
                    'records_fetched',
                    'records_inserted',
                    'records_updated',
                    'duplicates_skipped',
                    'records_rejected',
                ]
            )

        return {
            'fetched': len(raw_records),
            'inserted': inserted,
            'updated': updated,
            'duplicates_skipped': duplicates_skipped,
            'rejected': rejected,
        }

    def _after_persist_notify(self, unique_records: list[ValidatedObservation]) -> None:
        """Invalidate read caches, evaluate alert rules, and broadcast newest non-demo readings."""
        from airquality.api.alerts import evaluate_alerts_for_observations
        from airquality.api.cache import bump_cache_version
        from airquality.api.stream import live_broker, serialize_observation

        bump_cache_version()

        real_records = [r for r in unique_records if not r.is_forecast and not r.is_demo]
        if not real_records:
            return

        # Fetch stored rows (with location preloaded) for the latest observation per location,
        # plus recent points when batch is small (e.g. live poll or sensor push).
        loc_ids = {r.location_id for r in real_records}
        min_dt = min(r.observed_at for r in real_records)
        max_dt = max(r.observed_at for r in real_records)

        if len(real_records) <= 48:
            persisted = list(
                AirQualityObservation.objects.select_related('location')
                .filter(
                    location_id__in=loc_ids,
                    observed_at__gte=min_dt,
                    observed_at__lte=max_dt,
                    is_forecast=False,
                    is_demo=False,
                )
                .order_by('observed_at')
            )
            evaluate_alerts_for_observations(persisted)
        else:
            # For large historical backfills, evaluate alerts only on the newest 24h window.
            recent_cutoff = max_dt.timestamp() - 86400
            persisted = list(
                AirQualityObservation.objects.select_related('location')
                .filter(
                    location_id__in=loc_ids,
                    observed_at__gte=datetime.fromtimestamp(recent_cutoff, tz=timezone.utc),
                    observed_at__lte=max_dt,
                    is_forecast=False,
                    is_demo=False,
                )
                .order_by('observed_at')
            )
            evaluate_alerts_for_observations(persisted)

        # Publish the newest persisted non-forecast observation per location to SSE listeners.
        latest_by_loc: dict[int, AirQualityObservation] = {}
        for obs in persisted:
            latest_by_loc[obs.location_id] = obs
        for obs in latest_by_loc.values():
            live_broker.publish('observation', serialize_observation(obs))

    def poll_open_meteo(
        self,
        city_slug: str | None = None,
        past_days: int = 2,
        forecast_days: int = 2,
        client: OpenMeteoClient | None = None,
    ) -> IngestionRun:
        """Poll recent hourly air quality + weather from Open-Meteo for active locations."""
        return self._run_open_meteo_job(
            job_type='scheduled_poll',
            city_slug=city_slug,
            past_days=past_days,
            forecast_days=forecast_days,
            client=client,
        )

    def backfill_open_meteo(
        self,
        days: int = 30,
        start_date: date | None = None,
        end_date: date | None = None,
        city_slug: str | None = None,
        client: OpenMeteoClient | None = None,
    ) -> IngestionRun:
        """Backfill historical hourly air quality + weather data from Open-Meteo."""
        return self._run_open_meteo_job(
            job_type='historical_backfill',
            city_slug=city_slug,
            past_days=days,
            forecast_days=1,
            start_date=start_date,
            end_date=end_date,
            client=client,
        )

    def _run_open_meteo_job(
        self,
        job_type: str,
        city_slug: str | None = None,
        past_days: int = 2,
        forecast_days: int = 2,
        start_date: date | None = None,
        end_date: date | None = None,
        client: OpenMeteoClient | None = None,
    ) -> IngestionRun:
        ensure_default_locations()
        locations_qs = MonitoringLocation.objects.filter(
            is_active=True,
            is_demo=False,
            location_kind__in=['public_api', 'reference_station'],
        )
        if city_slug:
            locations_qs = locations_qs.filter(slug=city_slug)
        locations = list(locations_qs)

        run = IngestionRun.objects.create(
            source='open_meteo',
            job_type=job_type,
            status='running',
            metadata={
                'city_slug': city_slug,
                'past_days': past_days,
                'forecast_days': forecast_days,
                'start_date': start_date.isoformat() if start_date else None,
                'end_date': end_date.isoformat() if end_date else None,
            },
        )

        errors: list[str] = []
        owns_client = client is None
        om_client = client or OpenMeteoClient()

        try:
            for loc in locations:
                try:
                    if start_date and end_date:
                        raw_rows = om_client.fetch_range(loc, start_date, end_date)
                    else:
                        raw_rows = om_client.fetch_recent(
                            loc,
                            past_days=past_days,
                            forecast_days=forecast_days,
                        )
                    self.persist_batch(raw_rows, run=run)

                    actual_dts = [r['observed_at'] for r in raw_rows if not r.get('is_forecast')]
                    if actual_dts:
                        min_dt, max_dt = min(actual_dts), max(actual_dts)
                        enrich_rolling_cpcb_aqi(loc, min_dt, max_dt, source='open_meteo', is_forecast=False)
                        gaps = detect_missing_hours(loc, min_dt, max_dt, source='open_meteo', is_forecast=False)
                        run.gaps_detected += len(gaps)

                    run.locations_processed += 1
                    run.save(update_fields=['locations_processed', 'gaps_detected'])
                except Exception as exc:
                    msg = f'{loc.slug}: {exc}'
                    errors.append(msg)
                    logger.exception('Open-Meteo ingestion failed for %s', loc.slug)

            if errors and run.locations_processed == 0:
                run.status = 'failed'
            elif errors:
                run.status = 'partial'
            else:
                run.status = 'success'
            run.error_summary = '\n'.join(errors)
        finally:
            if owns_client:
                om_client.close()
            run.finished_at = datetime.now(timezone.utc)
            run.save(update_fields=['status', 'error_summary', 'finished_at'])

        return run

    def poll_openaq(
        self,
        city_slug: str | None = None,
        client: OpenAQClient | None = None,
    ) -> IngestionRun:
        """Poll nearest OpenAQ v3 reference stations (requires OPENAQ_API_KEY)."""
        ensure_default_locations()
        locations_qs = MonitoringLocation.objects.filter(is_active=True, is_demo=False)
        if city_slug:
            locations_qs = locations_qs.filter(slug=city_slug)
        locations = list(locations_qs)

        run = IngestionRun.objects.create(source='openaq', job_type='scheduled_poll', status='running')
        errors: list[str] = []
        owns_client = client is None
        oaq_client = client or OpenAQClient()

        try:
            for loc in locations:
                try:
                    raw_rows = oaq_client.fetch_nearest_latest(loc)
                    self.persist_batch(raw_rows, run=run)
                    run.locations_processed += 1
                    run.save(update_fields=['locations_processed'])
                except Exception as exc:
                    errors.append(f'{loc.slug}: {exc}')
                    logger.exception('OpenAQ ingestion failed for %s', loc.slug)

            run.status = 'failed' if (errors and run.locations_processed == 0) else ('partial' if errors else 'success')
            run.error_summary = '\n'.join(errors)
        finally:
            if owns_client:
                oaq_client.close()
            run.finished_at = datetime.now(timezone.utc)
            run.save(update_fields=['status', 'error_summary', 'finished_at'])
        return run

    def ingest_sensor_payload(
        self,
        records: list[dict[str, Any]] | None = None,
        file_path: str | Path | None = None,
    ) -> IngestionRun:
        """Validate, deduplicate, and store personal sensor readings."""
        run = IngestionRun.objects.create(
            source='personal_sensor',
            job_type='sensor_ingest',
            status='running',
        )
        try:
            normalized = (
                load_sensor_file(file_path)
                if file_path is not None
                else normalize_sensor_records(records or [])
            )
            self.persist_batch(normalized, run=run)
            loc_ids = {r['location_id'] for r in normalized}
            run.locations_processed = len(loc_ids)
            for loc in MonitoringLocation.objects.filter(id__in=loc_ids):
                dts = [r['observed_at'] for r in normalized if r['location_id'] == loc.id]
                if dts:
                    enrich_rolling_cpcb_aqi(
                        loc, min(dts), max(dts), source='personal_sensor', is_forecast=False
                    )
            run.status = 'success'
        except Exception as exc:
            run.status = 'failed'
            run.error_summary = str(exc)
            logger.exception('Sensor ingestion failed')
        finally:
            run.finished_at = datetime.now(timezone.utc)
            run.save(update_fields=['status', 'locations_processed', 'error_summary', 'finished_at'])
        return run

    def import_legacy_dataset(
        self,
        csv_path: str | Path | None = None,
        limit: int | None = None,
    ) -> IngestionRun:
        """Import the existing static CSV dataset tagged explicitly as is_demo=True."""
        path = Path(csv_path) if csv_path else (settings.BASE_DIR / 'dataset' / 'air_quality.csv')
        run = IngestionRun.objects.create(
            source='legacy_csv',
            job_type='csv_import',
            status='running',
            metadata={'csv_path': str(path), 'limit': limit},
        )
        try:
            loc_ids: set[int] = set()
            for batch in load_legacy_csv_batches(path, batch_size=2000, limit=limit):
                self.persist_batch(batch, run=run)
                loc_ids.update(r['location_id'] for r in batch)
            run.locations_processed = len(loc_ids)
            run.status = 'success'
        except Exception as exc:
            run.status = 'failed'
            run.error_summary = str(exc)
            logger.exception('Legacy CSV import failed')
        finally:
            run.finished_at = datetime.now(timezone.utc)
            run.save(update_fields=['status', 'locations_processed', 'error_summary', 'finished_at'])
        return run
