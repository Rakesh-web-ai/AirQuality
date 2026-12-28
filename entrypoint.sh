#!/usr/bin/env sh
set -eu

python manage.py migrate --noinput

if [ "${AUTO_SEED_ON_BOOT:-false}" = "true" ]; then
    python -c "
import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'AirQualityProject.settings')
django.setup()
from airquality.pipeline.locations import ensure_default_locations
from airquality.models import AirQualityObservation, ModelVersion
ensure_default_locations()
if not AirQualityObservation.objects.filter(is_demo=False).exists():
    from airquality.pipeline.ingest import IngestionPipeline
    IngestionPipeline().backfill_open_meteo(days=14)
if ModelVersion.objects.filter(is_active=True).exists():
    from airquality.ml.train import generate_forecasts_for_active_model
    try:
        generate_forecasts_for_active_model()
    except Exception as exc:
        print('Forecast refresh skipped on boot:', exc)
"
fi

exec "$@"
