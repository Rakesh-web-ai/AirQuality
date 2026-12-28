from datetime import datetime, timedelta, timezone

import pytest

from airquality.models import (
    AirQualityObservation,
    AQIForecast,
    ModelVersion,
    MonitoringLocation,
)
from airquality.services.assistant import answer_data_question
from airquality.services.product import compute_best_outdoor_windows, get_cpcb_health_advice


def _seed_product_data():
    delhi = MonitoringLocation.objects.create(
        slug='delhi',
        name='Delhi Central',
        city='Delhi',
        country='India',
        latitude=28.6139,
        longitude=77.2090,
        timezone_name='Asia/Kolkata',
        area_type='industrial',
    )
    zurich = MonitoringLocation.objects.create(
        slug='zurich',
        name='Zurich Central',
        city='Zurich',
        country='Switzerland',
        latitude=47.3769,
        longitude=8.5417,
        timezone_name='Europe/Zurich',
        area_type='residential',
    )

    now = datetime(2026, 12, 28, 6, 0, tzinfo=timezone.utc)
    AirQualityObservation.objects.create(
        location=delhi,
        observed_at=now,
        source='open_meteo',
        is_forecast=False,
        is_demo=False,
        pm25=115.0,
        pm10=180.0,
        no2=55.0,
        temperature_c=17.0,
        humidity_pct=65.0,
        wind_speed_ms=1.6,
        cpcb_aqi=260,
        cpcb_category='Poor',
        dominant_pollutant='PM2.5',
    )
    AirQualityObservation.objects.create(
        location=zurich,
        observed_at=now,
        source='open_meteo',
        is_forecast=False,
        is_demo=False,
        pm25=7.5,
        pm10=14.0,
        no2=18.0,
        temperature_c=5.0,
        humidity_pct=70.0,
        wind_speed_ms=3.8,
        cpcb_aqi=25,
        cpcb_category='Good',
        dominant_pollutant='NO2',
    )

    mv = ModelVersion.objects.create(
        version_tag='test-v1-lightgbm',
        model_family='lightgbm',
        is_active=True,
        is_winner=True,
        train_start=now - timedelta(days=30),
        train_end=now - timedelta(days=5),
        val_start=now - timedelta(days=4),
        val_end=now - timedelta(days=2),
        test_start=now - timedelta(days=1),
        test_end=now,
        mae=20.5,
        rmse=33.3,
        mae_24h=29.9,
        rmse_24h=46.5,
        comparison_summary=[
            {'model_family': 'persistence', 'label': 'Persistence Baseline', 'mae': 25.1, 'rmse': 45.9, 'mae_24h': 32.1, 'rmse_24h': 55.6, 'val_rmse': 44.0, 'is_winner': False},
            {'model_family': 'lightgbm', 'label': 'LightGBM Regressor', 'mae': 20.5, 'rmse': 33.3, 'mae_24h': 29.9, 'rmse_24h': 46.5, 'val_rmse': 32.0, 'is_winner': True},
        ],
    )

    # Create 24 forecast points for Delhi where hours +4..+6 UTC (09:30..11:30 IST) are cleanest (~75 AQI).
    fc_rows = []
    for h in range(1, 25):
        aqi_val = 75.0 if 4 <= h <= 6 else 220.0
        fc_rows.append(
            AQIForecast(
                location=delhi,
                model_version=mv,
                forecast_origin=now,
                target_at=now + timedelta(hours=h),
                horizon_hours=h,
                predicted_aqi=aqi_val,
                predicted_category='Satisfactory' if aqi_val < 100 else 'Poor',
                lower_bound=max(0.0, aqi_val - 20.0),
                upper_bound=min(500.0, aqi_val + 20.0),
                explanation_method='tree_shap',
                feature_drivers=[{'feature': 'aqi_lag_0h', 'label': 'Current AQI (t)', 'value': 260.0, 'contribution': 30.0, 'direction': 'up'}],
            )
        )
    AQIForecast.objects.bulk_create(fc_rows)
    return delhi, zurich


def test_cpcb_health_advice_covers_all_bands():
    good = get_cpcb_health_advice(35, 'O3')
    assert good['category'] == 'Good'
    assert 'Clean' in good['summary'] or 'safe' in good['summary'].lower()
    assert 'ozone' in good['pollutant_tip'].lower()

    severe = get_cpcb_health_advice(440, 'PM2.5')
    assert severe['category'] == 'Severe'
    assert 'n95' in severe['recommended_action'].lower()

    unknown = get_cpcb_health_advice(None, '')
    assert unknown['category'] == 'Insufficient Data'


@pytest.mark.django_db
def test_best_outdoor_windows_uses_actual_forecast_points():
    delhi, zurich = _seed_product_data()
    plan = compute_best_outdoor_windows(delhi)
    assert plan['available'] is True
    assert plan['best_3h_window']['avg_aqi'] == pytest.approx(75.0)
    assert plan['best_hour']['predicted_aqi'] == pytest.approx(75.0)
    assert plan['avoid_hour']['predicted_aqi'] == pytest.approx(220.0)

    no_fc = compute_best_outdoor_windows(zurich)
    assert no_fc['available'] is False


@pytest.mark.django_db
def test_grounded_ai_assistant_answers_stored_facts_and_refuses_unknowns():
    _seed_product_data()

    # Stored current AQI question.
    cur = answer_data_question('What is the current AQI in Delhi?')
    assert cur['grounded'] is True
    assert '260' in cur['answer']
    assert len(cur['citations']) >= 1

    # Stored comparison question.
    cmp_res = answer_data_question('Compare Delhi and Zurich air quality')
    assert cmp_res['grounded'] is True
    assert 'Zurich' in cmp_res['answer']
    assert 'Delhi' in cmp_res['answer']

    # Stored ML model benchmark question.
    ml_res = answer_data_question('Which forecasting model won and what was its RMSE?')
    assert ml_res['grounded'] is True
    assert '33.3' in ml_res['answer']
    assert 'lightgbm' in ml_res['answer'].lower()

    # Untracked city must honestly refuse.
    unknown_city = answer_data_question('What is the current AQI in Paris?')
    assert unknown_city['grounded'] is False
    assert "don't know" in unknown_city['answer'].lower()

    # Horizon beyond 24h must refuse.
    far_future = answer_data_question('What will the AQI in Delhi be next year?')
    assert far_future['grounded'] is False

    # Off-topic query must refuse.
    offtopic = answer_data_question('Who won the cricket world cup?')
    assert offtopic['grounded'] is False


@pytest.mark.django_db
def test_dashboard_page_and_product_endpoints(client):
    _seed_product_data()

    page = client.get('/')
    assert page.status_code == 200
    html = page.content.decode('utf-8')
    assert 'Skip to main content' in html
    assert 'themeToggleBtn' in html
    assert 'aqMap' in html
    assert 'assistantForm' in html

    bundle = client.get('/api/v1/insights/dashboard/delhi')
    assert bundle.status_code == 200
    payload = bundle.json()
    assert payload['latest']['cpcb_aqi'] == 260
    assert payload['health_advice']['category'] == 'Poor'
    assert payload['best_time_outside']['available'] is True
    assert len(payload['forecast']['points']) == 24

    advice = client.get('/api/v1/insights/health-advice?city=zurich')
    assert advice.status_code == 200
    assert advice.json()['category'] == 'Good'

    ask = client.post(
        '/api/v1/assistant/ask',
        data={'question': 'What is the current AQI in Paris?'},
        content_type='application/json',
    )
    assert ask.status_code == 200
    assert ask.json()['grounded'] is False
