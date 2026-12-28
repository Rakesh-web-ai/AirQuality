from __future__ import annotations

from datetime import date

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from airquality.pipeline.ingest import IngestionPipeline


class Command(BaseCommand):
    help = 'Collect, validate, deduplicate, and store air quality and weather observations.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--mode',
            choices=['poll', 'backfill', 'openaq', 'ingest-sensor', 'import-legacy-csv'],
            default='poll',
            help='Ingestion mode to execute.',
        )
        parser.add_argument('--city', type=str, default=None, help='Optional location slug filter.')
        parser.add_argument(
            '--days',
            type=int,
            default=settings.BACKFILL_DEFAULT_DAYS,
            help='Number of past days to backfill when --start-date/--end-date are omitted.',
        )
        parser.add_argument('--past-days', type=int, default=2, help='Past days for poll mode.')
        parser.add_argument('--forecast-days', type=int, default=2, help='Forecast days for poll mode.')
        parser.add_argument('--start-date', type=str, default=None, help='Backfill start date (YYYY-MM-DD).')
        parser.add_argument('--end-date', type=str, default=None, help='Backfill end date (YYYY-MM-DD).')
        parser.add_argument('--file', type=str, default=None, help='Path to sensor JSON/CSV or legacy CSV.')
        parser.add_argument('--limit', type=int, default=None, help='Optional row limit for legacy CSV import.')

    def handle(self, *args, **options):
        pipeline = IngestionPipeline()
        mode = options['mode']

        if mode == 'poll':
            run = pipeline.poll_open_meteo(
                city_slug=options['city'],
                past_days=options['past_days'],
                forecast_days=options['forecast_days'],
            )
        elif mode == 'backfill':
            start_dt = date.fromisoformat(options['start_date']) if options['start_date'] else None
            end_dt = date.fromisoformat(options['end_date']) if options['end_date'] else None
            if (start_dt is None) ^ (end_dt is None):
                raise CommandError('Both --start-date and --end-date must be provided together.')
            run = pipeline.backfill_open_meteo(
                days=options['days'],
                start_date=start_dt,
                end_date=end_dt,
                city_slug=options['city'],
            )
        elif mode == 'openaq':
            run = pipeline.poll_openaq(city_slug=options['city'])
        elif mode == 'ingest-sensor':
            if not options['file']:
                raise CommandError('--file is required for --mode ingest-sensor.')
            run = pipeline.ingest_sensor_payload(file_path=options['file'])
        elif mode == 'import-legacy-csv':
            run = pipeline.import_legacy_dataset(csv_path=options['file'], limit=options['limit'])
        else:
            raise CommandError(f'Unsupported mode: {mode}')

        summary = (
            f'IngestionRun #{run.id} [{run.source}/{run.job_type}] status={run.status} '
            f'locations={run.locations_processed} fetched={run.records_fetched} '
            f'inserted={run.records_inserted} updated={run.records_updated} '
            f'deduped={run.duplicates_skipped} rejected={run.records_rejected} '
            f'gaps={run.gaps_detected}'
        )
        if run.status == 'failed':
            raise CommandError(f'{summary}\n{run.error_summary}')
        self.stdout.write(self.style.SUCCESS(summary))
