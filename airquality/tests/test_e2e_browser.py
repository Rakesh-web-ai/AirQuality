from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from django.contrib.auth.models import User
from playwright.sync_api import sync_playwright

from airquality.models import (
    AirQualityObservation,
    AQIForecast,
    ModelVersion,
    MonitoringLocation,
)


def _launch_headless_browser(playwright):
    """Use Playwright bundled Chromium in CI, or installed Edge/Chrome on Windows."""
    edge = Path(r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe')
    chrome = Path(r'C:\Program Files\Google\Chrome\Application\chrome.exe')
    try:
        return playwright.chromium.launch(headless=True)
    except Exception:
        if edge.exists():
            return playwright.chromium.launch(channel='msedge', headless=True)
        if chrome.exists():
            return playwright.chromium.launch(channel='chrome', headless=True)
        raise


def _seed_e2e_world():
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
    now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
    AirQualityObservation.objects.create(
        location=delhi,
        observed_at=now,
        source='open_meteo',
        is_forecast=False,
        is_demo=False,
        pm25=95.0,
        pm10=140.0,
        no2=48.0,
        temperature_c=17.5,
        humidity_pct=60.0,
        wind_speed_ms=2.0,
        cpcb_aqi=253,
        cpcb_category='Poor',
        dominant_pollutant='PM2.5',
    )
    AirQualityObservation.objects.create(
        location=zurich,
        observed_at=now,
        source='open_meteo',
        is_forecast=False,
        is_demo=False,
        pm25=8.0,
        pm10=14.0,
        no2=15.0,
        temperature_c=6.0,
        humidity_pct=70.0,
        wind_speed_ms=3.5,
        cpcb_aqi=25,
        cpcb_category='Good',
        dominant_pollutant='NO2',
    )
    mv = ModelVersion.objects.create(
        version_tag='e2e-lightgbm',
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
            {'model_family': 'lightgbm', 'label': 'LightGBM Regressor', 'mae': 20.5, 'rmse': 33.3, 'mae_24h': 29.9, 'rmse_24h': 46.5, 'val_rmse': 32.0, 'is_winner': True},
        ],
    )
    AQIForecast.objects.bulk_create(
        [
            AQIForecast(
                location=delhi,
                model_version=mv,
                forecast_origin=now,
                target_at=now + timedelta(hours=h),
                horizon_hours=h,
                predicted_aqi=150.0 if 3 <= h <= 5 else 210.0,
                predicted_category='Moderate' if 3 <= h <= 5 else 'Poor',
                lower_bound=120.0,
                upper_bound=240.0,
                explanation_method='tree_shap',
                feature_drivers=[
                    {
                        'feature': 'aqi_lag_0h',
                        'label': 'Current AQI (t)',
                        'value': 253.0,
                        'contribution': 31.2,
                        'direction': 'up',
                    }
                ],
            )
            for h in range(1, 25)
        ]
    )
    User.objects.create_user(username='e2e_user', password='Str0ngE2EPass!99')


@pytest.mark.django_db(transaction=True)
def test_e2e_dashboard_theme_assistant_alerts_and_classifier(live_server, settings):
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    _seed_e2e_world()

    with sync_playwright() as p:
        browser = _launch_headless_browser(p)
        context = browser.new_context(viewport={'width': 1280, 'height': 900})
        page = context.new_page()

        # 1. Load public dashboard and verify live data, realistic backdrop, CPCB legend, & SHAP drivers.
        page.goto(f'{live_server.url}/', wait_until='domcontentloaded')
        page.wait_for_function("document.getElementById('heroAqiScore').textContent.trim() === '253'")
        assert page.locator('.page-backdrop-photo').is_visible()
        assert page.locator('#aqMap.leaflet-container').is_visible()
        assert page.locator('#aqMap .leaflet-pane').count() >= 1
        assert page.locator('#aqMap .leaflet-interactive').count() >= 2
        assert page.locator('#aqMap').bounding_box()['height'] >= 300
        assert page.locator('#takeawayOutdoor').inner_text().strip() != '--'
        assert 'Delhi, India' in page.locator('#heroCityTitle').inner_text()
        assert 'Current AQI (t)' in page.locator('#shapDriversList').inner_text()

        page.click('#toggleLegendBtn')
        assert page.locator('#aqiLegendBar.open').is_visible()
        page.click('#toggleLegendBtn')
        assert not page.locator('#aqiLegendBar.open').is_visible()

        # 2. Toggle theme cleanly between dark and light modes.
        initial_theme = page.evaluate("document.documentElement.getAttribute('data-theme')")
        assert initial_theme in ('dark', 'light')
        expected_next = 'light' if initial_theme == 'dark' else 'dark'
        page.click('#themeToggleBtn')
        assert page.evaluate("document.documentElement.getAttribute('data-theme')") == expected_next
        page.click('#themeToggleBtn')
        assert page.evaluate("document.documentElement.getAttribute('data-theme')") == initial_theme

        # 3. Switch city to Zurich via dropdown (wait for animated AQI gauge to settle).
        page.select_option('#citySelect', 'zurich')
        page.wait_for_function("document.getElementById('heroCityTitle').textContent.includes('Zurich')")
        page.wait_for_function("document.getElementById('heroAqiScore').textContent.trim() === '25'")
        assert page.locator('#aqiRingProgress').is_visible()

        # 4. Ask Grounded AI Assistant both known and unknown questions.
        page.fill('#assistantQuestionInput', 'What is the current AQI in Delhi?')
        page.click('#assistantSubmitBtn')
        page.wait_for_function("document.getElementById('assistantResponse').textContent.includes('253')")
        assert 'Grounded in Stored Data' in page.locator('#assistantResponse').inner_text()

        page.fill('#assistantQuestionInput', 'What is the current AQI in Paris?')
        page.click('#assistantSubmitBtn')
        page.wait_for_function("document.getElementById('assistantResponse').textContent.includes('Paris')")
        assert 'Not In Stored Data' in page.locator('#assistantResponse').inner_text()

        # 5. Sign in (with password visibility toggle), create alert rule, and verify preserved classifier.
        page.goto(f'{live_server.url}/accounts/login/?next=/', wait_until='domcontentloaded')
        page.fill('#id_username', 'e2e_user')
        page.fill('#id_password', 'Str0ngE2EPass!99')
        page.click('.password-toggle-btn')
        assert page.get_attribute('#id_password', 'type') == 'text'
        page.click('.password-toggle-btn')
        assert page.get_attribute('#id_password', 'type') == 'password'
        page.click('button[type="submit"]')
        page.wait_for_selector('#alertRuleForm')

        page.select_option('#alertLocationSelect', 'delhi')
        page.fill('#alertThresholdInput', '180')
        page.click('#alertRuleForm button[type="submit"]')
        page.wait_for_function("document.getElementById('alertRulesList').textContent.includes('180')")

        page.goto(f'{live_server.url}/classifier/', wait_until='domcontentloaded')
        assert page.locator('.page-backdrop-photo').is_visible()
        page.click('#presetIndustrialBtn')
        assert page.input_value('#id_city') == 'Delhi'
        page.fill('#id_city', 'Delhi')
        page.fill('#id_co', '950')
        page.fill('#id_no2', '65')
        page.fill('#id_so2', '45')
        page.fill('#id_o3', '18')
        page.fill('#id_pm25', '120')
        page.fill('#id_pm10', '190')
        page.click('form[action="/predict/"] button[type="submit"]')
        page.wait_for_url('**/predict/')
        result_text = page.locator('main').inner_text()
        assert 'Delhi' in result_text
        assert ('Industrial' in result_text) or ('Residential' in result_text)

        # 6. Mobile viewport responsiveness & hamburger toggle check.
        page.set_viewport_size({'width': 390, 'height': 844})
        page.goto(f'{live_server.url}/', wait_until='domcontentloaded')
        page.wait_for_function("document.getElementById('heroAqiScore').textContent.trim() === '253'")
        page.click('#mobileNavToggle')
        assert page.locator('#primaryNavMenu.open').is_visible()
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 2

        browser.close()
