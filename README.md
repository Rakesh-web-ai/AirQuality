# AirPulse AI — End-to-End Air Quality Telemetry, CPCB AQI & 24h Forecasting Platform

AirPulse AI is a production-structured full-stack, data engineering, and machine learning platform for monitoring urban air quality, calculating Indian CPCB IND-AQI, forecasting AQI 24 hours ahead with explainability and drift monitoring, and answering questions strictly from stored observations.

---

## Architecture

```mermaid
flowchart LR
    Sources["Public APIs (Open-Meteo AQ & Weather, OpenAQ)\n+ Personal Sensors + Legacy CSV (Demo)"] --> Pipeline["Ingestion & Validation Pipeline\n(Pydantic, Dedup, Bounded Gap Handling, CPCB AQI)"]
    Pipeline --> DB[("TimescaleDB / PostgreSQL\n(SQLite local fallback)")]
    Pipeline --> Cache["Redis Cache & Live Pub/Sub\n(LocMem fallback)"]
    Pipeline --> ML["ML Pipeline\n(Persistence vs LightGBM vs LSTM,\nTreeSHAP, Anomaly & PSI/KS Drift)"]
    ML --> DB
    DB --> API["Django 6 + Django Ninja\nVersioned /api/v1/ + OpenAPI\nJWT / API Key / Session Auth + Rate Limiter"]
    Cache --> API
    API --> SSE["Async ASGI SSE Streams\n/stream/observations/ & /stream/alerts/"]
    API --> UI["Accessible Dark/Light Dashboard\n(Chart.js, Leaflet Map, Outdoor Planner,\nAlerts, Grounded AI Assistant)"]
    SSE --> UI
```

---

## Key Capabilities

- **Data Pipeline (Phase 1)**:
  - Scheduled and historical backfill ingestion from **Open-Meteo Air Quality & Weather APIs**, optional **OpenAQ v3** (`OPENAQ_API_KEY`), personal sensor JSON/NDJSON/CSV feeds, and legacy CSV (`dataset/air_quality.csv`, tagged explicitly as `is_demo=True`).
  - Pydantic physical range checks, CO unit normalization (µg/m³ → mg/m³), `(location, observed_at, source, is_forecast)` deduplication, bounded short-gap (`<= 3h`) interpolation flagged via `_imputed` columns (long outages remain masked), and official **CPCB IND-AQI** rolling 24h/8h calculation.
  - TimescaleDB hypertable migration (`7-day` chunks + compression policy) with automatic BRIN fallback on standard PostgreSQL and zero-config SQLite fallback locally.
- **Backend API & Streaming (Phase 2)**:
  - Versioned `/api/v1/` REST API with Swagger UI (`/api/v1/docs`) and OpenAPI JSON (`/api/v1/openapi.json`).
  - HS256 JWT access/refresh tokens, SHA-256 hashed `X-API-Key` credentials, and Django session auth.
  - Sliding-window rate limiting (`X-RateLimit-*` headers + `429 Retry-After`), `O(1)` versioned response caching (`X-Cache: HIT|MISS`), and async ASGI Server-Sent Events (`/api/v1/stream/observations/`, `/api/v1/stream/alerts/`).
- **Machine Learning & MLOps (Phase 3)**:
  - Strictly causal, zero-leakage feature pipeline (`48h` sequence tensors and `24h` tabular horizon rows aligned on identical origins) with a **70% / 15% / 15% chronological split** and **24-hour embargo purge** between splits.
  - Benchmarks **Persistence Baseline**, **LightGBM**, and **LSTM** (`PyTorch nn.LSTM` with verified pure-NumPy 4-gate BPTT fallback) on identical held-out test samples, automatically promoting the lowest-RMSE model.
  - Per-prediction **TreeSHAP** drivers (`shap.TreeExplainer`), trailing 72h Robust Z-Score + `IsolationForest` + forecast-residual anomaly detection, model versioning (`ModelVersion`), and PSI/KS + realized-error drift monitoring (`DriftReport`).
- **Product & Preserved Features (Phase 4)**:
  - Mobile-friendly, accessible dashboard with Dark/Light mode (`localStorage` + `prefers-color-scheme`), live CPCB AQI cards, historical trends (`24h`/`7d`/`30d`/`90d`), interactive Leaflet map, multi-city comparison, CPCB health advisory, local-timezone **Best Time to Go Outside** planner, custom alert rules, and a **strictly data-grounded AI assistant** that attaches stored database citations and says `"I don't know"` for untracked cities or out-of-scope queries.
  - Preserved user registration, login/logout, and the legacy area-type classifier (`/classifier/` and `POST /predict/`).
- **Engineering & CI/CD (Phase 5)**:
  - Structured JSON logging with `X-Request-ID` tracing, `/healthz` & `/readyz` probes, WhiteNoise static serving, `Dockerfile` + multi-service `docker-compose.yml`, `render.yaml` Blueprint, and GitHub Actions CI/CD testing against live **TimescaleDB** and **Redis** service containers plus Playwright E2E browser tests.

---

## Real Held-Out Forecast Benchmark Results

Evaluated on **21,840 real hourly observations** backfilled from Open-Meteo across 10 cities (`Beijing`, `Bengaluru`, `Chennai`, `Delhi`, `Kolkata`, `Moscow`, `Mumbai`, `Stockholm`, `Vancouver`, `Zurich`), split chronologically with a **24-hour embargo gap** (`14,700` Train / `2,910` Validation / `2,920` Test origins):

| Model | Overall 1–24h MAE | Overall 1–24h RMSE | Exact 24h MAE | Exact 24h RMSE | Status |
|---|---:|---:|---:|---:|---|
| **Persistence Baseline** | 25.09 | 45.87 | 32.15 | 55.66 | Baseline |
| **LightGBM Regressor** | **20.50** | **33.32** | **29.92** | **46.57** | **Winner (Active: `20261228T125302Z-lightgbm`)** |
| **LSTM (`numpy_bptt_lstm`)** | 21.24 | 35.04 | 33.19 | 50.80 | Candidate |

> **Drift Observation:** On the same dataset, comparing late-December observations against the Oct–early Dec training window immediately triggered `DriftReport` (`status=drifted`, `target_psi=0.172`, `temperature_c PSI=0.705`), demonstrating seasonal covariate shift detection in practice.

---

## Screenshots

### Professional Split-Glass Login with Atmospheric City Skyline
![Split-screen frosted glass sign-in page with twilight city skyline](docs/screenshots/login-pro.png)

### Dark Mode Dashboard — Live CPCB AQI, Pollutants, Health Advisory & Outdoor Planner
![Dark mode dashboard showing Delhi CPCB AQI, pollutant cards, health advisory, and outdoor window planner](docs/screenshots/dashboard-dark-hero.png)

### Historical Trends, Interactive Leaflet Map & Multi-Location Comparison
![Historical trends chart, interactive Leaflet map, and city comparison table](docs/screenshots/dashboard-trends-map.png)

### Light Mode — Model Benchmark, Drift Status, Anomalies & Data-Grounded Assistant
![Light mode showing model comparison table, drift status, anomalies, and grounded AI assistant](docs/screenshots/dashboard-assistant-light.png)

### Mobile Responsive Layout (`390×844`)
![Mobile responsive dashboard view](docs/screenshots/dashboard-mobile.png)

---

## Quick Start (Local Development)

1. **Clone & install dependencies**:
   ```bash
   python -m venv .venv
   # Windows: .venv\Scripts\activate | Linux/macOS: source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Configure environment variables**:
   ```bash
   cp .env.example .env
   # Set a strong DJANGO_SECRET_KEY in .env (SQLite is used automatically if DATABASE_URL is omitted)
   ```

3. **Migrate database, backfill real historical data & train forecasters**:
   ```bash
   python manage.py migrate
   python manage.py ingest_air_quality --mode backfill --days 30
   python manage.py train_forecaster
   ```

4. **Run the ASGI server (enables live SSE streams)**:
   ```bash
   uvicorn AirQualityProject.asgi:application --host 127.0.0.1 --port 8000
   ```
   Open `http://127.0.0.1:8000/` for the dashboard, `http://127.0.0.1:8000/classifier/` for the legacy classifier, and `http://127.0.0.1:8000/api/v1/docs` for Swagger API docs.

5. **Run all tests (unit, integration & Playwright E2E)**:
   ```bash
   pytest
   ```

---

## Docker Compose & Cloud Deployment

### Full Stack with TimescaleDB + Redis + Scheduler Worker
```bash
docker compose up --build
```
This launches:
- `timescaledb` (`timescale/timescaledb:latest-pg16`) with automatic hypertable & chunk compression migration
- `redis` (`redis:7-alpine`) for versioned API caching, sliding-window rate limits, and live pub/sub
- `web` (`uvicorn` ASGI serving `/healthz`, `/readyz`, `/api/v1/`, and dashboard)
- `worker` (`python manage.py run_scheduler` running periodic polls & ML refreshes)

### Public Demo Deployment (Render Blueprint)
1. Push this repository to GitHub (`git remote add origin <repo-url> && git push -u origin main`).
2. In Render, choose **New Blueprint** and select this repository — [render.yaml](render.yaml) provisions the Dockerized `airpulse-web` ASGI service, PostgreSQL database, Redis key-value store, `/readyz` health check, and auto-seeded initial Open-Meteo backfill (`AUTO_SEED_ON_BOOT=true`).
3. Optional: Add `RENDER_DEPLOY_HOOK_URL` as a GitHub repository secret so pushes to `main` automatically redeploy after CI passes.

---

## Limitations & Honest Engineering Notes

- **Model / Grid Data vs. Physical Reference Stations**: Default city telemetry comes from Open-Meteo CAMS atmospheric models rather than physical roadside EPA/CPCB monitors unless `OPENAQ_API_KEY` or personal sensor feeds are connected.
- **Rolling vs. Hourly Snapshot AQI**: True CPCB IND-AQI requires 24h averages for PM2.5/PM10/NO2/SO2/NH3 and 8h averages for CO/O3. Early rows with fewer than 16h/6h of trailing history use `aqi_basis="hourly_reading"` until enough trailing history accumulates to switch to `rolling_24h_8h`.
- **Legacy Classifier (`train_model.py` / `trained_models/`)**: Preserved from the original project for backward compatibility; its static 2024 CSV dataset is tagged `is_demo=True` in the database and kept strictly isolated from forecasting and live dashboards unless `Include Legacy Demo Data` is toggled on.
- **LSTM Execution Backend**: Uses PyTorch `nn.LSTM` when native PyTorch libraries are permitted by the OS, and automatically falls back to a verified 4-gate pure-NumPy BPTT LSTM (`numpy_bptt_lstm`) in environments where Windows Application Control blocks unsigned DLLs or slim CPU-only Docker images omit PyTorch.
- **Assistant Scope**: Without `GEMINI_API_KEY`, the data assistant uses a deterministic retrieval-first engine over stored database rows; with `GEMINI_API_KEY`, retrieved JSON facts still strictly bound generation, and out-of-scope queries return `"I don't know"`.
