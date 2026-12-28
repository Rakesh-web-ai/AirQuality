web: sh entrypoint.sh uvicorn AirQualityProject.asgi:application --host 0.0.0.0 --port ${PORT:-8000}
worker: sh entrypoint.sh python manage.py run_scheduler
