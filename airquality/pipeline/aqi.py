from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

# Official CPCB National Air Quality Index (IND-AQI) breakpoints:
# (B_low, B_high, I_low, I_high)
# PM2.5, PM10, NO2, SO2, O3, NH3 are in ug/m3; CO is in mg/m3.
CPCB_BREAKPOINTS: dict[str, list[tuple[float, float, int, int]]] = {
    'pm25': [
        (0.0, 30.0, 0, 50),
        (30.0, 60.0, 51, 100),
        (60.0, 90.0, 101, 200),
        (90.0, 120.0, 201, 300),
        (120.0, 250.0, 301, 400),
        (250.0, 500.0, 401, 500),
    ],
    'pm10': [
        (0.0, 50.0, 0, 50),
        (50.0, 100.0, 51, 100),
        (100.0, 250.0, 101, 200),
        (250.0, 350.0, 201, 300),
        (350.0, 430.0, 301, 400),
        (430.0, 600.0, 401, 500),
    ],
    'no2': [
        (0.0, 40.0, 0, 50),
        (40.0, 80.0, 51, 100),
        (80.0, 180.0, 101, 200),
        (180.0, 280.0, 201, 300),
        (280.0, 400.0, 301, 400),
        (400.0, 800.0, 401, 500),
    ],
    'so2': [
        (0.0, 40.0, 0, 50),
        (40.0, 80.0, 51, 100),
        (80.0, 380.0, 101, 200),
        (380.0, 800.0, 201, 300),
        (800.0, 1600.0, 301, 400),
        (1600.0, 2400.0, 401, 500),
    ],
    'o3': [
        (0.0, 50.0, 0, 50),
        (50.0, 100.0, 51, 100),
        (100.0, 168.0, 101, 200),
        (168.0, 208.0, 201, 300),
        (208.0, 748.0, 301, 400),
        (748.0, 1000.0, 401, 500),
    ],
    'co_mg_m3': [
        (0.0, 1.0, 0, 50),
        (1.0, 2.0, 51, 100),
        (2.0, 10.0, 101, 200),
        (10.0, 17.0, 201, 300),
        (17.0, 34.0, 301, 400),
        (34.0, 50.0, 401, 500),
    ],
    'nh3': [
        (0.0, 200.0, 0, 50),
        (200.0, 400.0, 51, 100),
        (400.0, 800.0, 101, 200),
        (800.0, 1200.0, 201, 300),
        (1200.0, 1800.0, 301, 400),
        (1800.0, 2400.0, 401, 500),
    ],
}

POLLUTANT_DISPLAY_NAMES = {
    'pm25': 'PM2.5',
    'pm10': 'PM10',
    'no2': 'NO2',
    'so2': 'SO2',
    'o3': 'O3',
    'co_mg_m3': 'CO',
    'nh3': 'NH3',
}

CPCB_CATEGORIES: list[tuple[int, int, str]] = [
    (0, 50, 'Good'),
    (51, 100, 'Satisfactory'),
    (101, 200, 'Moderate'),
    (201, 300, 'Poor'),
    (301, 400, 'Very Poor'),
    (401, 500, 'Severe'),
]


@dataclass(frozen=True)
class CPCBAQIResult:
    aqi: int | None
    category: str
    dominant_pollutant: str
    subindices: dict[str, int]
    is_official_criteria: bool


def cpcb_category(aqi: int | None) -> str:
    if aqi is None:
        return 'Insufficient Data'
    if aqi > 500:
        return 'Severe'
    for low, high, label in CPCB_CATEGORIES:
        if low <= aqi <= high:
            return label
    return 'Insufficient Data'


def compute_subindex(pollutant: str, concentration: float | None) -> int | None:
    """Compute CPCB sub-index using linear interpolation across official breakpoints."""
    if concentration is None or concentration < 0:
        return None
    bands = CPCB_BREAKPOINTS.get(pollutant)
    if not bands:
        return None

    for b_low, b_high, i_low, i_high in bands:
        if concentration <= b_high:
            if b_high == b_low:
                return i_low
            sub = ((i_high - i_low) / (b_high - b_low)) * (concentration - b_low) + i_low
            return int(round(sub))

    # CPCB index saturates at 500 above the Severe upper breakpoint.
    return 500


def compute_cpcb_aqi(concentrations: dict[str, float | None]) -> CPCBAQIResult:
    """Compute overall CPCB IND-AQI as max sub-index plus official criteria flag."""
    subindices: dict[str, int] = {}
    for pollutant, value in concentrations.items():
        sub = compute_subindex(pollutant, value)
        if sub is not None:
            subindices[pollutant] = sub

    if not subindices:
        return CPCBAQIResult(
            aqi=None,
            category='Insufficient Data',
            dominant_pollutant='',
            subindices={},
            is_official_criteria=False,
        )

    dominant_key = max(subindices, key=lambda k: subindices[k])
    overall = subindices[dominant_key]
    has_pm = ('pm25' in subindices) or ('pm10' in subindices)
    is_official = len(subindices) >= 3 and has_pm

    return CPCBAQIResult(
        aqi=overall,
        category=cpcb_category(overall),
        dominant_pollutant=POLLUTANT_DISPLAY_NAMES.get(dominant_key, dominant_key),
        subindices={POLLUTANT_DISPLAY_NAMES.get(k, k): v for k, v in subindices.items()},
        is_official_criteria=is_official,
    )


def enrich_rolling_cpcb_aqi(
    location,
    start_at,
    end_at,
    source: str,
    is_forecast: bool = False,
) -> int:
    """Recompute CPCB AQI for stored observations using 24h/8h rolling averages when sufficient window data exists.

    Per CPCB guidelines, 24h pollutants (PM2.5, PM10, NO2, SO2, NH3) use a 24-hour window
    (requiring >= 16 hourly readings) and 8h pollutants (CO, O3) use an 8-hour window
    (requiring >= 6 hourly readings). When trailing history is shorter, hourly snapshot AQI is kept.
    """
    from airquality.models import AirQualityObservation

    lookback_start = start_at - timedelta(hours=23)
    rows = list(
        AirQualityObservation.objects.filter(
            location=location,
            source=source,
            is_forecast=is_forecast,
            observed_at__gte=lookback_start,
            observed_at__lte=end_at,
        ).order_by('observed_at')
    )
    if not rows:
        return 0

    pollutants_24h = ('pm25', 'pm10', 'no2', 'so2', 'nh3')
    pollutants_8h = ('co_mg_m3', 'o3')
    updated_batch: list[AirQualityObservation] = []

    for idx, obs in enumerate(rows):
        if obs.observed_at < start_at:
            continue

        cutoff_24h = obs.observed_at - timedelta(hours=23)
        cutoff_8h = obs.observed_at - timedelta(hours=7)

        win_24 = [r for r in rows[: idx + 1] if r.observed_at >= cutoff_24h]
        win_8 = [r for r in win_24 if r.observed_at >= cutoff_8h]

        rolling_concs: dict[str, float | None] = {}
        used_rolling = False

        for field in pollutants_24h:
            vals = [getattr(r, field) for r in win_24 if getattr(r, field) is not None]
            if len(vals) >= 16:
                rolling_concs[field] = sum(vals) / len(vals)
                used_rolling = True
            else:
                rolling_concs[field] = getattr(obs, field)

        for field in pollutants_8h:
            vals = [getattr(r, field) for r in win_8 if getattr(r, field) is not None]
            if len(vals) >= 6:
                rolling_concs[field] = sum(vals) / len(vals)
                used_rolling = True
            else:
                rolling_concs[field] = getattr(obs, field)

        if not used_rolling:
            continue

        result = compute_cpcb_aqi(rolling_concs)
        if (
            obs.cpcb_aqi != result.aqi
            or obs.aqi_basis != 'rolling_24h_8h'
            or obs.aqi_subindices != result.subindices
        ):
            obs.cpcb_aqi = result.aqi
            obs.cpcb_category = result.category
            obs.dominant_pollutant = result.dominant_pollutant
            obs.aqi_subindices = result.subindices
            obs.aqi_is_official_criteria = result.is_official_criteria
            obs.aqi_basis = 'rolling_24h_8h'
            updated_batch.append(obs)

    if updated_batch:
        AirQualityObservation.objects.bulk_update(
            updated_batch,
            fields=[
                'cpcb_aqi',
                'cpcb_category',
                'dominant_pollutant',
                'aqi_subindices',
                'aqi_is_official_criteria',
                'aqi_basis',
            ],
            batch_size=500,
        )
        from airquality.api.cache import bump_cache_version

        bump_cache_version()
    return len(updated_batch)
