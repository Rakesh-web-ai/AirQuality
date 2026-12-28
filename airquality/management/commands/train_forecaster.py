from __future__ import annotations

from django.core.management.base import BaseCommand

from airquality.ml.anomaly import detect_anomalies
from airquality.ml.drift import run_drift_check
from airquality.ml.train import train_and_evaluate_pipeline


class Command(BaseCommand):
    help = 'Train and compare Persistence, LightGBM, and LSTM 24h AQI forecasters without data leakage.'

    def add_arguments(self, parser):
        parser.add_argument('--lstm-epochs', type=int, default=25, help='Max LSTM training epochs.')
        parser.add_argument('--lstm-hidden', type=int, default=32, help='LSTM hidden state size.')
        parser.add_argument('--skip-monitoring', action='store_true', help='Skip post-train anomaly/drift run.')

    def handle(self, *args, **options):
        result = train_and_evaluate_pipeline(
            lstm_epochs=options['lstm_epochs'],
            lstm_hidden_dim=options['lstm_hidden'],
            save_forecasts=True,
        )

        self.stdout.write(
            f"Chronological Split (embargo={result['embargo_hours']}h): "
            f"train={result['train_origins']} origins, "
            f"val={result['val_origins']} origins, "
            f"test={result['test_origins']} origins"
        )
        self.stdout.write('--- Held-Out Test Comparison (24h Multi-Step Forecast) ---')
        for row in result['comparison']:
            badge = ' [WINNER -> ACTIVE]' if row['is_winner'] else ''
            self.stdout.write(
                f"{row['label']:32s} | MAE={row['mae']:.2f} | RMSE={row['rmse']:.2f} "
                f"| 24h MAE={row['mae_24h']:.2f} | 24h RMSE={row['rmse_24h']:.2f}{badge}"
            )

        winner = result['winner']
        self.stdout.write(
            self.style.SUCCESS(
                f"Active Model: {winner.version_tag} ({winner.model_family}) | "
                f"Forecasts saved: {result['forecasts_created']}"
            )
        )

        if not options['skip_monitoring']:
            anomalies = detect_anomalies()
            drift = run_drift_check(model_version=winner)
            self.stdout.write(
                f'Monitoring initialized: anomalies_detected={len(anomalies)}, '
                f'drift_status={drift.overall_status} (target_psi={drift.target_psi:.3f})'
            )
