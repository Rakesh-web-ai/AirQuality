from __future__ import annotations

import logging

from apscheduler.schedulers.blocking import BlockingScheduler
from django.conf import settings
from django.core.management.base import BaseCommand

from airquality.ml.anomaly import detect_anomalies
from airquality.ml.train import generate_forecasts_for_active_model
from airquality.models import ModelVersion
from airquality.pipeline.ingest import IngestionPipeline

logger = logging.getLogger('airquality.scheduler')


def run_scheduled_poll() -> None:
    """Execute one scheduled Open-Meteo poll cycle and refresh active ML forecasts/anomalies."""
    pipeline = IngestionPipeline()
    run = pipeline.poll_open_meteo(past_days=2, forecast_days=2)
    logger.info(
        'Scheduled poll finished: status=%s inserted=%s updated=%s gaps=%s',
        run.status,
        run.records_inserted,
        run.records_updated,
        run.gaps_detected,
    )
    if ModelVersion.objects.filter(is_active=True).exists():
        fc_count = generate_forecasts_for_active_model()
        anomalies = detect_anomalies(lookback_hours=48)
        logger.info('ML refresh complete: forecasts=%s anomalies=%s', fc_count, len(anomalies))


class Command(BaseCommand):
    help = 'Run periodic air quality and weather data collection on a schedule.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--interval-minutes',
            type=int,
            default=settings.INGEST_INTERVAL_MINUTES,
            help='Polling cadence in minutes.',
        )
        parser.add_argument(
            '--run-once',
            action='store_true',
            help='Execute a single poll cycle and exit immediately.',
        )

    def handle(self, *args, **options):
        if options['run_once']:
            run_scheduled_poll()
            self.stdout.write(self.style.SUCCESS('Completed single scheduled poll cycle.'))
            return

        interval = max(1, options['interval_minutes'])
        scheduler = BlockingScheduler(timezone='UTC')
        scheduler.add_job(
            run_scheduled_poll,
            trigger='interval',
            minutes=interval,
            id='open_meteo_poll',
            replace_existing=True,
        )
        self.stdout.write(
            self.style.SUCCESS(f'Starting ingestion scheduler (interval={interval}m). Running initial poll...')
        )
        run_scheduled_poll()
        try:
            scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            self.stdout.write('Scheduler stopped cleanly.')
