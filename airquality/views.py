from functools import lru_cache

import joblib
import pandas as pd
from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect, render

from .models import ModelVersion, MonitoringLocation


@lru_cache(maxsize=1)
def _get_legacy_classifier():
    """Lazily load the legacy area-type classifier artifacts using BASE_DIR."""
    models_dir = settings.BASE_DIR / 'trained_models'
    model = joblib.load(models_dir / 'RandomForest.pkl')
    scaler = joblib.load(models_dir / 'scaler.pkl')
    return model, scaler


def dashboard(request):
    """Primary responsive air quality intelligence dashboard."""
    city = request.GET.get('city', 'delhi').strip() or 'delhi'
    return render(
        request,
        'dashboard.html',
        {
            'active_page': 'dashboard',
            'default_city': city,
        },
    )


@login_required
def home(request):
    """Preserved area-type classification form."""
    return render(request, 'home.html', {'active_page': 'classifier'})


def register(request):
    form = UserCreationForm()
    if request.method == 'POST':
        form = UserCreationForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('/accounts/login/')
    return render(request, 'register.html', {'form': form})


def logout_view(request):
    logout(request)
    return redirect('/accounts/login/')


@login_required
def predict(request):
    if request.method == 'POST':
        try:
            city = request.POST['city'].strip()
            co = float(request.POST['co'])
            no2 = float(request.POST['no2'])
            so2 = float(request.POST['so2'])
            o3 = float(request.POST['o3'])
            pm25 = float(request.POST['pm25'])
            pm10 = float(request.POST['pm10'])

            randomforest, scaler = _get_legacy_classifier()
            data = pd.DataFrame(
                [[co, no2, so2, o3, pm25, pm10]],
                columns=['CO', 'NO2', 'SO2', 'O3', 'PM2.5', 'PM10'],
            )
            scaled_data = scaler.transform(data)
            result = randomforest.predict(scaled_data)

            output = 'Industrial' if result[0] == 0 else 'Residential'

            # Historical reference evaluation scores from original train_model.py run.
            accuracies = {
                'Logistic Regression': '97.32%',
                'Decision Tree': '98.29%',
                'Random Forest': '98.90%',
                'SVM': '97.90%',
            }
            pollution_data = {
                'CO': co,
                'NO2': no2,
                'SO2': so2,
                'O3': o3,
                'PM2.5': pm25,
                'PM10': pm10,
            }
            return render(
                request,
                'result.html',
                {
                    'active_page': 'classifier',
                    'result': output,
                    'city': city,
                    'accuracies': accuracies,
                    'pollution_data': pollution_data,
                },
            )
        except Exception as exc:
            return render(
                request,
                'home.html',
                {'active_page': 'classifier', 'error': str(exc)},
            )

    return redirect('/classifier/')


def custom_404(request, exception):
    return render(request, '404.html', status=404)


def healthz(request):
    """Lightweight liveness probe for container orchestrators."""
    return JsonResponse({'status': 'alive'})


def readyz(request):
    """Readiness probe verifying database, cache, locations, and active ML model."""
    db_ok = True
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1;')
    except Exception:
        db_ok = False

    cache_ok = True
    try:
        cache.set('readyz_probe', '1', timeout=5)
        cache_ok = cache.get('readyz_probe') == '1'
    except Exception:
        cache_ok = False

    active_model = None
    active_locations = 0
    if db_ok:
        active_locations = MonitoringLocation.objects.filter(is_active=True).count()
        active_model = (
            ModelVersion.objects.filter(is_active=True)
            .order_by('-created_at')
            .values_list('version_tag', flat=True)
            .first()
        )

    status_code = 200 if db_ok else 503
    return JsonResponse(
        {
            'status': 'ready' if db_ok else 'not_ready',
            'database': 'ok' if db_ok else 'error',
            'cache': 'ok' if cache_ok else 'degraded',
            'active_locations': active_locations,
            'active_model': active_model,
        },
        status=status_code,
    )
