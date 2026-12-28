from __future__ import annotations

import logging
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd

from .features import HORIZON_HOURS

logger = logging.getLogger('airquality.ml.forecasters')


def _try_import_torch():
    """Attempt to import PyTorch cleanly; falls back cleanly if blocked by OS DLL policy."""
    try:
        import torch
        import torch.nn as nn

        return torch, nn
    except (ImportError, OSError) as exc:
        logger.warning('PyTorch unavailable (%s); using pure-NumPy BPTT LSTM backend.', exc)
        return None, None


class PersistenceForecaster:
    """Naive persistence baseline: y_hat(t + h) = AQI(t) for h = 1..24."""

    model_family = 'persistence'

    def fit(self, *args: Any, **kwargs: Any) -> PersistenceForecaster:
        return self

    def predict_tabular(self, X_tab: pd.DataFrame) -> np.ndarray:
        return X_tab['aqi_lag_0h'].to_numpy(dtype=np.float64)

    def predict_horizons(self, origin_aqi: np.ndarray) -> np.ndarray:
        return np.repeat(origin_aqi[:, None], HORIZON_HOURS, axis=1)


class LightGBMForecaster:
    """Direct multi-horizon gradient boosting regressor with early stopping on validation."""

    model_family = 'lightgbm'

    def __init__(self, random_state: int = 42) -> None:
        self.random_state = random_state
        self.model = lgb.LGBMRegressor(
            n_estimators=700,
            learning_rate=0.04,
            num_leaves=31,
            min_child_samples=25,
            subsample=0.8,
            subsample_freq=1,
            colsample_bytree=0.8,
            reg_alpha=0.1,
            reg_lambda=1.0,
            random_state=random_state,
            n_jobs=-1,
            verbose=-1,
        )

    def fit(
        self,
        X_train: pd.DataFrame,
        y_train: np.ndarray,
        X_val: pd.DataFrame,
        y_val: np.ndarray,
    ) -> LightGBMForecaster:
        self.model.fit(
            X_train,
            y_train,
            eval_set=[(X_val, y_val)],
            eval_metric='rmse',
            callbacks=[lgb.early_stopping(stopping_rounds=40, verbose=False)],
        )
        return self

    def predict_tabular(self, X_tab: pd.DataFrame) -> np.ndarray:
        preds = self.model.predict(X_tab)
        return np.clip(preds, 0.0, 500.0)

    def predict_horizons(self, X_tab: pd.DataFrame) -> np.ndarray:
        preds = self.predict_tabular(X_tab)
        return preds.reshape(-1, HORIZON_HOURS)


class NumpyLSTMRegressor:
    """Genuine 4-gate LSTM cell trained with exact BPTT and Adam (residual over origin AQI).

    Used automatically whenever PyTorch native DLLs are blocked or unavailable,
    and unit-tested directly against finite-difference numerical gradients.
    """

    def __init__(
        self,
        input_dim: int,
        hidden_dim: int = 32,
        output_dim: int = HORIZON_HOURS,
        lr: float = 3e-3,
        l2_reg: float = 1e-4,
        seed: int = 42,
    ) -> None:
        rng = np.random.default_rng(seed)
        self.input_dim = input_dim
        self.hidden_dim = hidden_dim
        self.output_dim = output_dim
        self.lr = lr
        self.l2_reg = l2_reg

        # Xavier / Glorot initialization; forget-gate bias initialized to +1.0.
        scale_lstm = np.sqrt(2.0 / (input_dim + 2 * hidden_dim))
        scale_out = np.sqrt(2.0 / (hidden_dim + output_dim))
        self.params: dict[str, np.ndarray] = {
            'W': rng.normal(0.0, scale_lstm, size=(input_dim + hidden_dim, 4 * hidden_dim)).astype(np.float64),
            'b': np.zeros(4 * hidden_dim, dtype=np.float64),
            'W_out': rng.normal(0.0, scale_out, size=(hidden_dim, output_dim)).astype(np.float64),
            'b_out': np.zeros(output_dim, dtype=np.float64),
        }
        self.params['b'][hidden_dim : 2 * hidden_dim] = 1.0

        self.adam_m = {k: np.zeros_like(v) for k, v in self.params.items()}
        self.adam_v = {k: np.zeros_like(v) for k, v in self.params.items()}
        self.adam_t = 0

    @staticmethod
    def _sigmoid(x: np.ndarray) -> np.ndarray:
        x_clipped = np.clip(x, -30.0, 30.0)
        return 1.0 / (1.0 + np.exp(-x_clipped))

    def forward(self, X: np.ndarray) -> tuple[np.ndarray, dict[str, Any]]:
        batch_size, seq_len, _ = X.shape
        H = self.hidden_dim
        W = self.params['W']
        b = self.params['b']

        h = np.zeros((batch_size, H), dtype=np.float64)
        c = np.zeros((batch_size, H), dtype=np.float64)
        steps_cache: list[tuple[np.ndarray, ...]] = []

        for t in range(seq_len):
            z = np.concatenate([X[:, t, :], h], axis=1)
            gates = z @ W + b
            i_gate = self._sigmoid(gates[:, 0:H])
            f_gate = self._sigmoid(gates[:, H : 2 * H])
            g_gate = np.tanh(gates[:, 2 * H : 3 * H])
            o_gate = self._sigmoid(gates[:, 3 * H : 4 * H])

            c_prev = c
            c = f_gate * c_prev + i_gate * g_gate
            tanh_c = np.tanh(c)
            h = o_gate * tanh_c
            steps_cache.append((z, i_gate, f_gate, g_gate, o_gate, c_prev, tanh_c))

        out = h @ self.params['W_out'] + self.params['b_out']
        cache = {'X': X, 'h_last': h, 'steps': steps_cache}
        return out, cache

    def backward(
        self,
        pred: np.ndarray,
        target: np.ndarray,
        cache: dict[str, Any],
    ) -> tuple[float, dict[str, np.ndarray], np.ndarray]:
        batch_size, seq_len, input_dim = cache['X'].shape
        H = self.hidden_dim
        W = self.params['W']
        W_out = self.params['W_out']

        diff = pred - target
        data_loss = float(np.mean(diff ** 2))
        reg_loss = self.l2_reg * float(np.sum(W ** 2) + np.sum(W_out ** 2))
        loss = data_loss + reg_loss

        d_out = (2.0 / (batch_size * self.output_dim)) * diff
        dW_out = cache['h_last'].T @ d_out + 2.0 * self.l2_reg * W_out
        db_out = np.sum(d_out, axis=0)
        dh = d_out @ W_out.T

        dW = 2.0 * self.l2_reg * W
        db = np.zeros_like(self.params['b'])
        dc_next = np.zeros((batch_size, H), dtype=np.float64)
        dX = np.zeros((batch_size, seq_len, input_dim), dtype=np.float64)

        for t in range(seq_len - 1, -1, -1):
            z, i_g, f_g, g_g, o_g, c_prev, tanh_c = cache['steps'][t]
            do = dh * tanh_c
            dtanh_c = dh * o_g
            dc = dtanh_c * (1.0 - tanh_c ** 2) + dc_next

            di = dc * g_g
            dg = dc * i_g
            df = dc * c_prev
            dc_next = dc * f_g

            d_gates = np.concatenate(
                [
                    di * i_g * (1.0 - i_g),
                    df * f_g * (1.0 - f_g),
                    dg * (1.0 - g_g ** 2),
                    do * o_g * (1.0 - o_g),
                ],
                axis=1,
            )
            dW += z.T @ d_gates
            db += np.sum(d_gates, axis=0)
            dz = d_gates @ W.T
            dX[:, t, :] = dz[:, :input_dim]
            dh = dz[:, input_dim:]

        grads = {'W': dW, 'b': db, 'W_out': dW_out, 'b_out': db_out}
        return loss, grads, dX

    def step_adam(self, grads: dict[str, np.ndarray], max_norm: float = 5.0) -> None:
        total_norm = np.sqrt(sum(float(np.sum(g ** 2)) for g in grads.values()))
        clip_coef = min(1.0, max_norm / (total_norm + 1e-12))

        self.adam_t += 1
        beta1, beta2, eps = 0.9, 0.999, 1e-8
        for name, param in self.params.items():
            g = grads[name] * clip_coef
            self.adam_m[name] = beta1 * self.adam_m[name] + (1.0 - beta1) * g
            self.adam_v[name] = beta2 * self.adam_v[name] + (1.0 - beta2) * (g ** 2)
            m_hat = self.adam_m[name] / (1.0 - beta1 ** self.adam_t)
            v_hat = self.adam_v[name] / (1.0 - beta2 ** self.adam_t)
            param -= self.lr * m_hat / (np.sqrt(v_hat) + eps)


class LSTMForecaster:
    """Sequence-to-horizon LSTM forecaster (PyTorch nn.LSTM with verified NumPy BPTT fallback).

    Feature standardization is fitted strictly on the training split.
    """

    model_family = 'lstm'

    def __init__(
        self,
        hidden_dim: int = 32,
        epochs: int = 25,
        batch_size: int = 128,
        lr: float = 3e-3,
        random_state: int = 42,
    ) -> None:
        self.hidden_dim = hidden_dim
        self.epochs = epochs
        self.batch_size = batch_size
        self.lr = lr
        self.random_state = random_state

        self.x_mean: np.ndarray | None = None
        self.x_std: np.ndarray | None = None
        self.y_std: float = 1.0
        self.backend: str = 'uninitialized'
        self.numpy_model: NumpyLSTMRegressor | None = None
        self.torch_state: dict[str, Any] | None = None
        self.input_dim: int = 0

    def _fit_scalers(self, X_train: np.ndarray, y_train: np.ndarray, origin_train: np.ndarray) -> None:
        # Strict Train-only normalization statistics.
        self.x_mean = X_train.mean(axis=(0, 1), keepdims=True).astype(np.float64)
        self.x_std = np.where(
            X_train.std(axis=(0, 1), keepdims=True) < 1e-6,
            1.0,
            X_train.std(axis=(0, 1), keepdims=True),
        ).astype(np.float64)
        residuals = y_train - origin_train[:, None]
        std_val = float(np.std(residuals))
        self.y_std = std_val if std_val > 1e-6 else 1.0

    def _scale_x(self, X: np.ndarray) -> np.ndarray:
        return (X.astype(np.float64) - self.x_mean) / self.x_std

    def fit(
        self,
        X_train: np.ndarray,
        y_train: np.ndarray,
        origin_train: np.ndarray,
        X_val: np.ndarray,
        y_val: np.ndarray,
        origin_val: np.ndarray,
    ) -> LSTMForecaster:
        self.input_dim = X_train.shape[2]
        self._fit_scalers(X_train, y_train, origin_train)

        X_tr = self._scale_x(X_train)
        y_tr_res = (y_train - origin_train[:, None]) / self.y_std
        X_va = self._scale_x(X_val)
        y_va_res = (y_val - origin_val[:, None]) / self.y_std

        torch, nn = _try_import_torch()
        if torch is not None and nn is not None:
            self._fit_pytorch(torch, nn, X_tr, y_tr_res, X_va, y_va_res)
        else:
            self._fit_numpy(X_tr, y_tr_res, X_va, y_va_res)
        return self

    def _fit_pytorch(self, torch, nn, X_tr, y_tr, X_va, y_va) -> None:
        self.backend = 'pytorch_lstm'
        torch.manual_seed(self.random_state)

        class _Net(nn.Module):
            def __init__(self, in_dim: int, hid: int, out_dim: int) -> None:
                super().__init__()
                self.lstm = nn.LSTM(in_dim, hid, num_layers=1, batch_first=True)
                self.head = nn.Linear(hid, out_dim)

            def forward(self, x):
                out, _ = self.lstm(x)
                return self.head(out[:, -1, :])

        net = _Net(self.input_dim, self.hidden_dim, HORIZON_HOURS)
        optimizer = torch.optim.AdamW(net.parameters(), lr=self.lr, weight_decay=1e-4)
        loss_fn = nn.MSELoss()

        x_tr_t = torch.tensor(X_tr, dtype=torch.float32)
        y_tr_t = torch.tensor(y_tr, dtype=torch.float32)
        x_va_t = torch.tensor(X_va, dtype=torch.float32)
        y_va_t = torch.tensor(y_va, dtype=torch.float32)

        best_val = float('inf')
        best_weights = {k: v.detach().cpu().clone() for k, v in net.state_dict().items()}
        patience = 0
        rng = np.random.default_rng(self.random_state)

        for _ in range(self.epochs):
            net.train()
            perm = rng.permutation(len(X_tr))
            for start in range(0, len(X_tr), self.batch_size):
                idx = perm[start : start + self.batch_size]
                optimizer.zero_grad()
                pred = net(x_tr_t[idx])
                loss = loss_fn(pred, y_tr_t[idx])
                loss.backward()
                torch.nn.utils.clip_grad_norm_(net.parameters(), 5.0)
                optimizer.step()

            net.eval()
            with torch.no_grad():
                val_loss = float(loss_fn(net(x_va_t), y_va_t).item())
            if val_loss < best_val - 1e-5:
                best_val = val_loss
                best_weights = {k: v.detach().cpu().clone() for k, v in net.state_dict().items()}
                patience = 0
            else:
                patience += 1
                if patience >= 5:
                    break

        self.torch_state = {k: v.numpy() for k, v in best_weights.items()}

    def _fit_numpy(self, X_tr, y_tr, X_va, y_va) -> None:
        self.backend = 'numpy_bptt_lstm'
        model = NumpyLSTMRegressor(
            input_dim=self.input_dim,
            hidden_dim=self.hidden_dim,
            output_dim=HORIZON_HOURS,
            lr=self.lr,
            seed=self.random_state,
        )
        best_val = float('inf')
        best_params = {k: v.copy() for k, v in model.params.items()}
        patience = 0
        rng = np.random.default_rng(self.random_state)

        for _ in range(self.epochs):
            perm = rng.permutation(len(X_tr))
            for start in range(0, len(X_tr), self.batch_size):
                idx = perm[start : start + self.batch_size]
                pred, cache = model.forward(X_tr[idx])
                _, grads, _ = model.backward(pred, y_tr[idx], cache)
                model.step_adam(grads)

            val_pred, _ = model.forward(X_va)
            val_loss = float(np.mean((val_pred - y_va) ** 2))
            if val_loss < best_val - 1e-5:
                best_val = val_loss
                best_params = {k: v.copy() for k, v in model.params.items()}
                patience = 0
            else:
                patience += 1
                if patience >= 5:
                    break

        model.params = best_params
        self.numpy_model = model

    def predict_horizons(self, X_seq: np.ndarray, origin_aqi: np.ndarray) -> np.ndarray:
        X_scaled = self._scale_x(X_seq)
        if self.backend == 'pytorch_lstm':
            torch, nn = _try_import_torch()
            if torch is not None and self.torch_state is not None:
                class _Net(nn.Module):
                    def __init__(self, in_dim: int, hid: int, out_dim: int) -> None:
                        super().__init__()
                        self.lstm = nn.LSTM(in_dim, hid, num_layers=1, batch_first=True)
                        self.head = nn.Linear(hid, out_dim)

                    def forward(self, x):
                        out, _ = self.lstm(x)
                        return self.head(out[:, -1, :])

                net = _Net(self.input_dim, self.hidden_dim, HORIZON_HOURS)
                net.load_state_dict({k: torch.tensor(v) for k, v in self.torch_state.items()})
                net.eval()
                with torch.no_grad():
                    res = net(torch.tensor(X_scaled, dtype=torch.float32)).numpy()
                return np.clip(origin_aqi[:, None] + res * self.y_std, 0.0, 500.0)

        assert self.numpy_model is not None
        res, _ = self.numpy_model.forward(X_scaled)
        return np.clip(origin_aqi[:, None] + res * self.y_std, 0.0, 500.0)

    def input_attributions(self, X_seq_one: np.ndarray, horizon_idx: int) -> np.ndarray:
        """Compute per-channel gradient * input attribution for one sequence sample (1, T, F)."""
        X_scaled = self._scale_x(X_seq_one)
        if self.backend == 'numpy_bptt_lstm' and self.numpy_model is not None:
            pred, cache = self.numpy_model.forward(X_scaled)
            target = pred.copy()
            # Pull gradient solely from the target horizon output neuron.
            target[:, horizon_idx] = pred[:, horizon_idx] - 1.0
            _, _, dX = self.numpy_model.backward(pred, target, cache)
            # Sum gradient * scaled_input across the 48-hour lookback window -> (F,).
            return np.sum(dX[0] * X_scaled[0], axis=0) * self.y_std

        # Finite-difference channel perturbation fallback for PyTorch state portability.
        base_pred = self.predict_horizons(X_seq_one, np.array([0.0]))[0, horizon_idx]
        attrs = np.zeros(X_seq_one.shape[2], dtype=np.float64)
        for ch in range(X_seq_one.shape[2]):
            perturbed = X_seq_one.copy()
            perturbed[:, :, ch] = self.x_mean[0, 0, ch]
            p_pred = self.predict_horizons(perturbed, np.array([0.0]))[0, horizon_idx]
            attrs[ch] = base_pred - p_pred
        return attrs
