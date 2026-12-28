from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from django.contrib.auth.models import User
from django.core.management import call_command

from airquality.ml.anomaly import detect_anomalies
from airquality.ml.drift import compute_psi, run_drift_check
from airquality.ml.explain import explain_lightgbm_rows
from airquality.ml.features import HORIZON_HOURS, SEQ_LEN, build_forecast_dataset
from airquality.ml.models_forecasters import LightGBMForecaster, NumpyLSTMRegressor
from airquality.ml.train import train_and_evaluate_pipeline
from airquality.models import (
    AirQualityObservation,
    AnomalyEvent,
    AQIForecast,
    DriftReport,
    ModelVersion,
    MonitoringLocation,
)


def _seed_hourly_series(hours: int = 240, inject_spike: bool = False):
    loc = MonitoringLocation.objects.create(
        slug='ml-city',
        name='ML Test City',
        city='ML City',
        country='India',
        latitude=28.6,
        longitude=77.2,
        area_type='industrial',
    )
    base = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)
    rows = []
    for h in range(hours):
        ts = base + timedelta(hours=h)
        diurnal = 30.0 * np.sin(2.0 * np.pi * ts.hour / 24.0)
        aqi = 120.0 + diurnal + 5.0 * np.cos(h / 12.0)
        if inject_spike and h == hours - 2:
            aqi = 420.0
        pm25 = max(5.0, aqi * 0.55)
        rows.append(
            AirQualityObservation(
                location=loc,
                observed_at=ts,
                source='open_meteo',
                is_forecast=False,
                is_demo=False,
                pm25=round(float(pm25), 2),
                pm10=round(float(pm25 * 1.4), 2),
                no2=35.0 + (h % 24) * 0.8,
                so2=14.0,
                o3=42.0,
                co_mg_m3=1.1,
                temperature_c=24.0 + 4.0 * np.sin(2.0 * np.pi * ts.hour / 24.0),
                humidity_pct=55.0,
                wind_speed_ms=2.5,
                wind_direction_deg=180.0,
                surface_pressure_hpa=1010.0,
                precipitation_mm=0.0,
                cpcb_aqi=int(round(aqi)),
                cpcb_category='Moderate',
                dominant_pollutant='PM2.5',
            )
        )
    # Poison rows that MUST NEVER leak into ML training/evaluation:
    rows.append(
        AirQualityObservation(
            location=loc,
            observed_at=base + timedelta(hours=hours),
            source='open_meteo',
            is_forecast=True,
            is_demo=False,
            pm25=450.0,
            cpcb_aqi=499,
            cpcb_category='Severe',
        )
    )
    rows.append(
        AirQualityObservation(
            location=loc,
            observed_at=base + timedelta(hours=50),
            source='legacy_csv',
            is_forecast=False,
            is_demo=True,
            pm25=450.0,
            cpcb_aqi=499,
            cpcb_category='Severe',
        )
    )
    AirQualityObservation.objects.bulk_create(rows)
    return loc


def test_numpy_lstm_bptt_gradient_matches_finite_differences():
    rng = np.random.default_rng(7)
    lstm = NumpyLSTMRegressor(input_dim=4, hidden_dim=3, output_dim=2, l2_reg=1e-3, seed=7)
    X = rng.normal(size=(2, 5, 4))
    y = rng.normal(size=(2, 2))

    pred, cache = lstm.forward(X)
    _, grads, _ = lstm.backward(pred, y, cache)

    eps = 1e-6
    for param_name in ('W', 'b', 'W_out', 'b_out'):
        param = lstm.params[param_name]
        it = np.nditer(param, flags=['multi_index'], op_flags=['readwrite'])
        checked = 0
        while not it.finished and checked < 6:
            idx = it.multi_index
            orig = float(param[idx])

            param[idx] = orig + eps
            p_plus, _ = lstm.forward(X)
            l_plus = float(np.mean((p_plus - y) ** 2)) + lstm.l2_reg * float(
                np.sum(lstm.params['W'] ** 2) + np.sum(lstm.params['W_out'] ** 2)
            )

            param[idx] = orig - eps
            p_minus, _ = lstm.forward(X)
            l_minus = float(np.mean((p_minus - y) ** 2)) + lstm.l2_reg * float(
                np.sum(lstm.params['W'] ** 2) + np.sum(lstm.params['W_out'] ** 2)
            )

            param[idx] = orig
            num_grad = (l_plus - l_minus) / (2.0 * eps)
            ana_grad = float(grads[param_name][idx])
            assert abs(num_grad - ana_grad) < 1e-6
            checked += 1
            it.iternext()


@pytest.mark.django_db
def test_chronological_split_has_zero_leakage_and_embargo():
    loc = _seed_hourly_series(hours=240)
    ds = build_forecast_dataset(locations=[loc], embargo_hours=24)

    assert len(ds.train.X_tab) == len(ds.train.X_seq) * HORIZON_HOURS
    assert len(ds.val.X_tab) == len(ds.val.X_seq) * HORIZON_HOURS
    assert len(ds.test.X_tab) == len(ds.test.X_seq) * HORIZON_HOURS
    assert ds.train.X_seq.shape[1] == SEQ_LEN

    # Verify strict chronological ordering + embargo gap so targets never overlap next split.
    assert ds.val.start_at > ds.train.end_at
    assert ds.test.start_at > ds.val.end_at
    embargo_gap_train_val = (ds.val.start_at - ds.train.end_at).total_seconds() / 3600.0
    embargo_gap_val_test = (ds.test.start_at - ds.val.end_at).total_seconds() / 3600.0
    assert embargo_gap_train_val >= ds.embargo_hours
    assert embargo_gap_val_test >= ds.embargo_hours

    # Poison rows (cpcb_aqi=499) from demo/forecast must never appear in targets or features.
    assert float(ds.train.y_seq.max()) < 300.0
    assert float(ds.test.y_seq.max()) < 300.0


@pytest.mark.django_db
def test_training_comparison_selects_best_model_and_explains_shap(tmp_path, settings):
    settings.BASE_DIR = tmp_path
    loc = _seed_hourly_series(hours=240)

    res = train_and_evaluate_pipeline(
        locations=[loc],
        lstm_epochs=8,
        lstm_hidden_dim=16,
        save_forecasts=True,
    )
    assert len(res['comparison']) == 3
    families = {c['model_family'] for c in res['comparison']}
    assert families == {'persistence', 'lightgbm', 'lstm'}
    for c in res['comparison']:
        assert c['mae'] >= 0.0
        assert c['rmse'] >= c['mae']

    # Winner must strictly match lowest Test RMSE.
    best_row = min(res['comparison'], key=lambda c: (c['rmse'], c['mae']))
    winner: ModelVersion = res['winner']
    assert winner.model_family == best_row['model_family']
    assert winner.is_active is True
    assert ModelVersion.objects.filter(is_active=True).count() == 1
    assert AQIForecast.objects.filter(location=loc, model_version=winner).count() == HORIZON_HOURS

    # Verify TreeSHAP directly on LightGBM.
    ds = build_forecast_dataset(locations=[loc])
    lgbm = LightGBMForecaster(random_state=42).fit(
        ds.train.X_tab, ds.train.y_tab, ds.val.X_tab, ds.val.y_tab
    )
    drivers = explain_lightgbm_rows(lgbm, ds.test.X_tab.iloc[:3], top_k=5)
    assert len(drivers) == 3
    assert len(drivers[0]) == 5
    assert all(np.isfinite(d['contribution']) for d in drivers[0])


@pytest.mark.django_db
def test_anomaly_detection_drift_monitoring_and_ml_api(client, tmp_path, settings):
    settings.BASE_DIR = tmp_path
    loc = _seed_hourly_series(hours=220, inject_spike=True)
    train_and_evaluate_pipeline(locations=[loc], lstm_epochs=5, lstm_hidden_dim=12, save_forecasts=True)

    anomalies = detect_anomalies(locations=[loc], lookback_hours=72)
    assert len(anomalies) >= 1
    assert AnomalyEvent.objects.filter(location=loc, detector='robust_zscore').exists()

    # PSI check on identical vs shifted arrays.
    ref = np.linspace(10.0, 100.0, 200)
    assert compute_psi(ref, ref) == pytest.approx(0.0, abs=1e-4)
    assert compute_psi(ref, ref + 80.0) >= 0.25

    # Shift recent observations up sharply to trigger drifted report.
    recent_cutoff = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc) + timedelta(hours=190)
    AirQualityObservation.objects.filter(location=loc, observed_at__gte=recent_cutoff).update(
        pm25=260.0,
        cpcb_aqi=390,
    )
    drift = run_drift_check(recent_hours=30)
    assert isinstance(drift, DriftReport)
    assert drift.overall_status == 'drifted'
    assert drift.target_psi >= 0.25

    # Verify ML v1 API endpoints.
    models_resp = client.get('/api/v1/ml/models')
    assert models_resp.status_code == 200
    assert len(models_resp.json()) == 3

    fc_resp = client.get('/api/v1/ml/forecasts/ml-city')
    assert fc_resp.status_code == 200
    assert len(fc_resp.json()['points']) == 24
    assert len(fc_resp.json()['points'][0]['feature_drivers']) >= 1

    anom_resp = client.get('/api/v1/ml/anomalies?city=ml-city')
    assert anom_resp.status_code == 200
    assert len(anom_resp.json()) >= 1

    User.objects.create_user(username='ml_ops', password='Str0ngApiPass!99')
    token = client.post(
        '/api/v1/auth/token',
        data={'username': 'ml_ops', 'password': 'Str0ngApiPass!99'},
        content_type='application/json',
    ).json()['access_token']
    ack = client.post(
        f"/api/v1/ml/anomalies/{anom_resp.json()[0]['id']}/acknowledge",
        HTTP_AUTHORIZATION=f'Bearer {token}',
    )
    assert ack.status_code == 200
    assert ack.json()['acknowledged'] is True

    drift_resp = client.get('/api/v1/ml/drift')
    assert drift_resp.status_code == 200
    assert drift_resp.json()[0]['overall_status'] == 'drifted'

    # Run monitoring management command cleanly.
    call_command('run_ml_monitoring')
