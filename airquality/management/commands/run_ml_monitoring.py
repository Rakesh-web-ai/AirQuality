from __future__ import annotations

from django.core.management.base import BaseCommand

from airquality.ml.anomaly import detect_anomalies
from airquality.ml.drift import run_drift_check
from airquality.ml.train import generate_forecasts_for_active_model


class Command(BaseCommand):
    help = 'Generate fresh 24h forecasts from active model, detect anomalies, and compute drift report.'

    def handle(self, *args, **options):
        fc_count = generate_forecasts_for_active_model()
        anomalies = detect_anomalies()
        drift = run_drift_check()
        self.stdout.write(
            self.style.SUCCESS(
                f'ML monitoring complete: forecasts={fc_count}, '
                f'anomalies={len(anomalies)}, drift={drift.overall_status}'
            )
        )
