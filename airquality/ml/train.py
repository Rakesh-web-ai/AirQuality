from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from django.conf import settings
from django.db import transaction

from airquality.models import AQIForecast, ModelVersion, MonitoringLocation
from airquality.pipeline.aqi import cpcb_category

from .explain import (
    explain_lightgbm_rows,
    explain_lstm_horizons,
    explain_persistence_rows,
)
from .features import (
    HORIZON_HOURS,
    SEQ_FEATURE_NAMES,
    TABULAR_FEATURE_NAMES,
    build_forecast_dataset,
    build_inference_inputs_for_location,
)
from .models_forecasters import LightGBMForecaster, LSTMForecaster, PersistenceForecaster

logger = logging.getLogger('airquality.ml.train')


def compute_horizon_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, Any]:
    """Compute overall 1-24h MAE/RMSE, exact 24h MAE/RMSE, and per-horizon error breakdown."""
    y_true = np.asarray(y_true, dtype=np.float64)
    y_pred = np.asarray(y_pred, dtype=np.float64)
    errors = y_pred - y_true

    overall_mae = float(np.mean(np.abs(errors)))
    overall_rmse = float(np.sqrt(np.mean(errors ** 2)))

    err_24h = errors[:, -1]
    mae_24h = float(np.mean(np.abs(err_24h)))
    rmse_24h = float(np.sqrt(np.mean(err_24h ** 2)))

    by_horizon: dict[str, dict[str, float]] = {}
    for h_idx in range(y_true.shape[1]):
        h_err = errors[:, h_idx]
        by_horizon[str(h_idx + 1)] = {
            'mae': round(float(np.mean(np.abs(h_err))), 4),
            'rmse': round(float(np.sqrt(np.mean(h_err ** 2))), 4),
        }

    return {
        'mae': round(overall_mae, 4),
        'rmse': round(overall_rmse, 4),
        'mae_24h': round(mae_24h, 4),
        'rmse_24h': round(rmse_24h, 4),
        'by_horizon': by_horizon,
    }


def _forecaster_dir() -> Path:
    path = settings.BASE_DIR / 'trained_models' / 'forecasters'
    path.mkdir(parents=True, exist_ok=True)
    return path


def train_and_evaluate_pipeline(
    locations: list[MonitoringLocation] | None = None,
    lstm_epochs: int = 25,
    lstm_hidden_dim: int = 32,
    save_forecasts: bool = True,
) -> dict[str, Any]:
    """Train Persistence, LightGBM, and LSTM on identical leak-free chronological splits.

    Promotes whichever model achieves the lowest Test RMSE (even if it is the Persistence baseline).
    """
    dataset = build_forecast_dataset(locations=locations)
    run_stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')

    # 1. Persistence baseline
    persistence = PersistenceForecaster().fit()
    pers_val_pred = persistence.predict_horizons(dataset.val.origin_aqi)
    pers_test_pred = persistence.predict_horizons(dataset.test.origin_aqi)
    pers_metrics = compute_horizon_metrics(dataset.test.y_seq, pers_test_pred)
    pers_val_metrics = compute_horizon_metrics(dataset.val.y_seq, pers_val_pred)

    # 2. LightGBM gradient boosting
    lgbm = LightGBMForecaster(random_state=42).fit(
        dataset.train.X_tab,
        dataset.train.y_tab,
        dataset.val.X_tab,
        dataset.val.y_tab,
    )
    lgbm_val_pred = lgbm.predict_horizons(dataset.val.X_tab)
    lgbm_test_pred = lgbm.predict_horizons(dataset.test.X_tab)
    lgbm_metrics = compute_horizon_metrics(dataset.test.y_seq, lgbm_test_pred)
    lgbm_val_metrics = compute_horizon_metrics(dataset.val.y_seq, lgbm_val_pred)

    # 3. LSTM sequence forecaster
    lstm = LSTMForecaster(hidden_dim=lstm_hidden_dim, epochs=lstm_epochs, random_state=42).fit(
        dataset.train.X_seq,
        dataset.train.y_seq,
        dataset.train.origin_aqi,
        dataset.val.X_seq,
        dataset.val.y_seq,
        dataset.val.origin_aqi,
    )
    lstm_val_pred = lstm.predict_horizons(dataset.val.X_seq, dataset.val.origin_aqi)
    lstm_test_pred = lstm.predict_horizons(dataset.test.X_seq, dataset.test.origin_aqi)
    lstm_metrics = compute_horizon_metrics(dataset.test.y_seq, lstm_test_pred)
    lstm_val_metrics = compute_horizon_metrics(dataset.val.y_seq, lstm_val_pred)

    candidates = [
        {
            'family': 'persistence',
            'label': 'Persistence Baseline',
            'model': persistence,
            'test_metrics': pers_metrics,
            'val_metrics': pers_val_metrics,
            'feature_names': ['aqi_lag_0h'],
            'config': {'rule': 'y_hat(t+h) = y(t)'},
        },
        {
            'family': 'lightgbm',
            'label': 'LightGBM Regressor',
            'model': lgbm,
            'test_metrics': lgbm_metrics,
            'val_metrics': lgbm_val_metrics,
            'feature_names': TABULAR_FEATURE_NAMES,
            'config': {
                'n_estimators': int(getattr(lgbm.model, 'best_iteration_', None) or lgbm.model.n_estimators),
                'learning_rate': lgbm.model.learning_rate,
                'num_leaves': lgbm.model.num_leaves,
            },
        },
        {
            'family': 'lstm',
            'label': f'LSTM ({lstm.backend})',
            'model': lstm,
            'test_metrics': lstm_metrics,
            'val_metrics': lstm_val_metrics,
            'feature_names': SEQ_FEATURE_NAMES,
            'config': {
                'backend': lstm.backend,
                'hidden_dim': lstm.hidden_dim,
                'epochs': lstm.epochs,
                'seq_len': 48,
            },
        },
    ]

    # Select best model strictly by lowest held-out Test RMSE (tie-break: lowest Test MAE).
    winner = min(
        candidates,
        key=lambda c: (c['test_metrics']['rmse'], c['test_metrics']['mae']),
    )

    comparison_summary = [
        {
            'model_family': c['family'],
            'label': c['label'],
            'mae': c['test_metrics']['mae'],
            'rmse': c['test_metrics']['rmse'],
            'mae_24h': c['test_metrics']['mae_24h'],
            'rmse_24h': c['test_metrics']['rmse_24h'],
            'val_rmse': c['val_metrics']['rmse'],
            'is_winner': (c['family'] == winner['family']),
        }
        for c in candidates
    ]

    created_versions: list[ModelVersion] = []
    winner_version: ModelVersion | None = None

    with transaction.atomic():
        ModelVersion.objects.filter(is_active=True).update(is_active=False)

        for idx, cand in enumerate(candidates):
            is_win = cand['family'] == winner['family']
            version_tag = f'{run_stamp}-{cand["family"]}'
            # Guard against same-second duplicate tags during rapid test runs.
            if ModelVersion.objects.filter(version_tag=version_tag).exists():
                version_tag = f'{run_stamp}-{idx}-{cand["family"]}'

            art_dir = _forecaster_dir() / version_tag
            art_dir.mkdir(parents=True, exist_ok=True)
            artifact_file = art_dir / 'model.joblib'
            joblib.dump(cand['model'], artifact_file)
            (art_dir / 'metrics.json').write_text(
                json.dumps(
                    {
                        'version_tag': version_tag,
                        'model_family': cand['family'],
                        'test_metrics': cand['test_metrics'],
                        'val_metrics': cand['val_metrics'],
                        'config': cand['config'],
                    },
                    indent=2,
                ),
                encoding='utf-8',
            )

            rel_artifact = str(artifact_file.relative_to(settings.BASE_DIR)).replace('\\', '/')
            mv = ModelVersion.objects.create(
                version_tag=version_tag,
                model_family=cand['family'],
                is_active=is_win,
                is_winner=is_win,
                artifact_path=rel_artifact,
                feature_names=cand['feature_names'],
                train_start=dataset.train.start_at,
                train_end=dataset.train.end_at,
                val_start=dataset.val.start_at,
                val_end=dataset.val.end_at,
                test_start=dataset.test.start_at,
                test_end=dataset.test.end_at,
                train_rows=len(dataset.train.origins),
                val_rows=len(dataset.val.origins),
                test_rows=len(dataset.test.origins),
                mae=cand['test_metrics']['mae'],
                rmse=cand['test_metrics']['rmse'],
                mae_24h=cand['test_metrics']['mae_24h'],
                rmse_24h=cand['test_metrics']['rmse_24h'],
                metrics_by_horizon=cand['test_metrics']['by_horizon'],
                comparison_summary=comparison_summary,
                training_config={
                    **cand['config'],
                    'embargo_hours': dataset.embargo_hours,
                },
            )
            created_versions.append(mv)
            if is_win:
                winner_version = mv

    assert winner_version is not None
    forecasts_created = 0
    if save_forecasts:
        forecasts_created = generate_forecasts_for_active_model(
            model_version=winner_version,
            loaded_model=winner['model'],
            locations=locations,
        )

    return {
        'winner': winner_version,
        'versions': created_versions,
        'comparison': comparison_summary,
        'embargo_hours': dataset.embargo_hours,
        'train_origins': len(dataset.train.origins),
        'val_origins': len(dataset.val.origins),
        'test_origins': len(dataset.test.origins),
        'forecasts_created': forecasts_created,
    }


def load_model_artifact(model_version: ModelVersion):
    """Load serialized forecaster artifact from disk relative to BASE_DIR."""
    path = settings.BASE_DIR / model_version.artifact_path
    return joblib.load(path)


def generate_forecasts_for_active_model(
    model_version: ModelVersion | None = None,
    loaded_model: Any = None,
    locations: list[MonitoringLocation] | None = None,
) -> int:
    """Generate 24-hour-ahead forecasts with uncertainty bounds and feature drivers."""
    if model_version is None:
        model_version = ModelVersion.objects.filter(is_active=True).order_by('-created_at').first()
    if model_version is None:
        raise RuntimeError('No active ModelVersion exists. Run train_forecaster first.')

    if loaded_model is None:
        loaded_model = load_model_artifact(model_version)

    if locations is None:
        locations = list(
            MonitoringLocation.objects.filter(
                is_active=True,
                is_demo=False,
                location_kind__in=['public_api', 'reference_station', 'personal_sensor'],
            ).order_by('id')
        )

    by_horizon = model_version.metrics_by_horizon or {}
    to_persist: list[AQIForecast] = []

    for loc in locations:
        inputs = build_inference_inputs_for_location(loc)
        if inputs is None:
            continue
        origin_dt, origin_aqi, X_tab, X_seq = inputs

        if model_version.model_family == 'lightgbm':
            preds = loaded_model.predict_tabular(X_tab)
            drivers_list = explain_lightgbm_rows(loaded_model, X_tab, top_k=5)
            expl_method = 'tree_shap'
        elif model_version.model_family == 'lstm':
            preds = loaded_model.predict_horizons(X_seq, np.array([origin_aqi]))[0]
            drivers_list = explain_lstm_horizons(loaded_model, X_seq, SEQ_FEATURE_NAMES, top_k=5)
            expl_method = 'gradient_attribution'
        else:
            preds = loaded_model.predict_horizons(np.array([origin_aqi]))[0]
            drivers_list = explain_persistence_rows(origin_aqi, HORIZON_HOURS)
            expl_method = 'persistence'

        for h_idx in range(HORIZON_HOURS):
            h = h_idx + 1
            pred_val = round(float(np.clip(preds[h_idx], 0.0, 500.0)), 2)
            h_rmse = float((by_horizon.get(str(h)) or {}).get('rmse', model_version.rmse))
            margin = 1.645 * h_rmse  # ~90% empirical interval from held-out error
            lower = round(max(0.0, pred_val - margin), 2)
            upper = round(min(500.0, pred_val + margin), 2)

            to_persist.append(
                AQIForecast(
                    location=loc,
                    model_version=model_version,
                    forecast_origin=origin_dt,
                    target_at=origin_dt + timedelta(hours=h),
                    horizon_hours=h,
                    predicted_aqi=pred_val,
                    predicted_category=cpcb_category(int(round(pred_val))),
                    lower_bound=lower,
                    upper_bound=upper,
                    explanation_method=expl_method,
                    feature_drivers=drivers_list[h_idx],
                )
            )

    if to_persist:
        AQIForecast.objects.bulk_create(
            to_persist,
            batch_size=500,
            update_conflicts=True,
            unique_fields=['location', 'model_version', 'forecast_origin', 'target_at'],
            update_fields=[
                'horizon_hours',
                'predicted_aqi',
                'predicted_category',
                'lower_bound',
                'upper_bound',
                'explanation_method',
                'feature_drivers',
            ],
        )
    return len(to_persist)
