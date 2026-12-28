(function () {
    const cfg = window.AIRQUALITY_CONFIG || {};
    let selectedCity = cfg.defaultCity || 'delhi';
    let includeDemo = false;
    let historyRange = '7d';
    let historyMetric = 'cpcb_aqi';
    let forecastChart = null;
    let historyChart = null;
    let compareChart = null;
    let leafletMap = null;
    let mapMarkers = [];
    let currentForecastPoints = [];
    let allLocations = [];
    let aqiAnimFrame = null;

    function categoryBandClass(cat) {
        const key = (cat || '').toLowerCase().replace(/\s+/g, '-');
        const map = {
            good: 'band-good',
            satisfactory: 'band-satisfactory',
            moderate: 'band-moderate',
            poor: 'band-poor',
            'very-poor': 'band-very-poor',
            severe: 'band-severe',
        };
        return map[key] || 'band-unknown';
    }

    function categoryColor(cat) {
        const key = (cat || '').toLowerCase();
        const colors = {
            good: '#22c55e',
            satisfactory: '#84cc16',
            moderate: '#f59e0b',
            poor: '#f97316',
            'very poor': '#ef4444',
            severe: '#b91c1c',
        };
        return colors[key] || '#64748b';
    }

    function getCookie(name) {
        const parts = document.cookie.split(';').map((c) => c.trim());
        for (const p of parts) {
            if (p.startsWith(name + '=')) return decodeURIComponent(p.slice(name.length + 1));
        }
        return '';
    }

    function fmtNum(v, suffix) {
        if (v === null || v === undefined || Number.isNaN(Number(v))) return '--';
        return `${Number(v).toFixed(1)}${suffix || ''}`;
    }

    function escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text == null ? '' : String(text);
        return div.innerHTML;
    }

    function updateAqiGauge(scoreEl, aqiVal, category) {
        const ring = document.getElementById('aqiRingProgress');
        const circumference = 339.292;
        if (aqiAnimFrame) {
            cancelAnimationFrame(aqiAnimFrame);
            aqiAnimFrame = null;
        }

        if (aqiVal === null || aqiVal === undefined || Number.isNaN(Number(aqiVal))) {
            scoreEl.textContent = '--';
            if (ring) {
                ring.style.strokeDashoffset = String(circumference);
                ring.style.stroke = '#64748b';
            }
            return;
        }

        const target = Math.max(0, Math.round(Number(aqiVal)));
        const clampedRatio = Math.min(1, target / 500);
        if (ring) {
            ring.style.stroke = categoryColor(category);
            ring.style.strokeDashoffset = String(circumference * (1 - clampedRatio));
        }

        const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        if (reduceMotion) {
            scoreEl.textContent = String(target);
            return;
        }

        const startVal = Number(scoreEl.textContent) || 0;
        const duration = 220;
        const startTime = performance.now();
        function step(now) {
            const t = Math.min(1, (now - startTime) / duration);
            const eased = 1 - Math.pow(1 - t, 3);
            const val = Math.round(startVal + (target - startVal) * eased);
            scoreEl.textContent = String(t >= 1 ? target : val);
            if (t < 1) {
                aqiAnimFrame = requestAnimationFrame(step);
            } else {
                aqiAnimFrame = null;
            }
        }
        aqiAnimFrame = requestAnimationFrame(step);
    }

    function attachSpotlightEffects() {
        document.addEventListener('pointermove', (evt) => {
            const card = evt.target.closest('.mini-stat');
            if (!card) return;
            const rect = card.getBoundingClientRect();
            card.style.setProperty('--mx', `${evt.clientX - rect.left}px`);
            card.style.setProperty('--my', `${evt.clientY - rect.top}px`);
        });
    }

    async function fetchJson(url, opts) {
        const res = await fetch(url, opts);
        if (!res.ok) {
            let msg = `HTTP ${res.status}`;
            try {
                const err = await res.json();
                if (err.detail) msg = err.detail;
            } catch (_) {}
            throw new Error(msg);
        }
        if (res.status === 204) return null;
        return res.json();
    }

    function renderHero(bundle) {
        const obs = bundle.latest;
        const loc = bundle.location;
        document.getElementById('heroCityTitle').textContent = `${loc.city}${loc.country ? ', ' + loc.country : ''}`;

        const demoTag = document.getElementById('heroDemoBadge');
        demoTag.style.display = obs && obs.is_demo ? 'inline-block' : 'none';

        const scoreEl = document.getElementById('heroAqiScore');
        const catEl = document.getElementById('heroAqiCategory');
        const metaEl = document.getElementById('heroMeta');

        if (!obs) {
            updateAqiGauge(scoreEl, null, '');
            catEl.textContent = 'No Data';
            catEl.className = 'aqi-badge band-unknown';
            metaEl.textContent = 'No observations stored yet for this location.';
        } else {
            updateAqiGauge(scoreEl, obs.cpcb_aqi, obs.cpcb_category);
            catEl.textContent = obs.cpcb_category || 'Insufficient Data';
            catEl.className = `aqi-badge ${categoryBandClass(obs.cpcb_category)}`;
            const basisLabel = obs.aqi_basis === 'rolling_24h_8h' ? 'CPCB 24h/8h Rolling' : 'Hourly Reading';
            metaEl.textContent = `Dominant: ${obs.dominant_pollutant || 'N/A'} | ${basisLabel} | Source: ${obs.source} | ${new Date(obs.observed_at).toLocaleString()}`;
        }

        const outdoorEl = document.getElementById('takeawayOutdoor');
        if (outdoorEl) {
            const aqi = obs && obs.cpcb_aqi != null ? Number(obs.cpcb_aqi) : null;
            if (aqi === null) {
                outdoorEl.textContent = '--';
            } else if (aqi <= 100) {
                outdoorEl.textContent = 'Great for exercise';
            } else if (aqi <= 200) {
                outdoorEl.textContent = 'Moderate · pace exertion';
            } else if (aqi <= 300) {
                outdoorEl.textContent = 'Prefer indoor workout';
            } else {
                outdoorEl.textContent = 'Stay indoors / N95 mask';
            }
        }

        document.getElementById('wxTemp').textContent = obs && obs.temperature_c != null ? `${obs.temperature_c.toFixed(1)} °C` : '--';
        document.getElementById('wxHum').textContent = obs && obs.humidity_pct != null ? `${obs.humidity_pct.toFixed(0)} %` : '--';
        document.getElementById('wxWind').textContent = obs && obs.wind_speed_ms != null ? `${obs.wind_speed_ms.toFixed(1)} m/s` : '--';
        document.getElementById('wxPres').textContent = obs && obs.surface_pressure_hpa != null ? `${obs.surface_pressure_hpa.toFixed(0)} hPa` : '--';

        const pollutants = [
            { key: 'pm25', label: 'PM2.5', subKey: 'PM2.5', unit: 'µg/m³' },
            { key: 'pm10', label: 'PM10', subKey: 'PM10', unit: 'µg/m³' },
            { key: 'no2', label: 'NO₂', subKey: 'NO2', unit: 'µg/m³' },
            { key: 'so2', label: 'SO₂', subKey: 'SO2', unit: 'µg/m³' },
            { key: 'o3', label: 'O₃', subKey: 'O3', unit: 'µg/m³' },
            { key: 'co_mg_m3', label: 'CO', subKey: 'CO', unit: 'mg/m³' },
        ];
        const grid = document.getElementById('pollutantCards');
        grid.innerHTML = pollutants
            .map((p) => {
                const val = obs ? obs[p.key] : null;
                const sub = obs && obs.aqi_subindices ? obs.aqi_subindices[p.subKey] : null;
                return `
                    <div class="mini-stat">
                        <div class="label">${p.label}</div>
                        <div class="val">${val != null ? Number(val).toFixed(p.key === 'co_mg_m3' ? 2 : 1) : '--'}</div>
                        <div class="sub">${p.unit}${sub != null ? ` · Sub-AQI ${sub}` : ''}</div>
                    </div>
                `;
            })
            .join('');
    }

    function renderHealthAndOutdoor(bundle) {
        const ha = bundle.health_advice || {};
        document.getElementById('healthSummary').textContent = ha.summary || '--';
        document.getElementById('healthGeneral').textContent = ha.general_public || '--';
        document.getElementById('healthSensitive').textContent = ha.sensitive_groups || '--';
        document.getElementById('healthAction').textContent = ha.recommended_action || '--';
        const tipEl = document.getElementById('healthTip');
        if (ha.pollutant_tip) {
            tipEl.textContent = ha.pollutant_tip;
            tipEl.style.display = 'block';
        } else {
            tipEl.style.display = 'none';
        }

        const out = bundle.best_time_outside || {};
        const outBadge = document.getElementById('outdoorBannerBadge');
        if (outBadge) {
            outBadge.textContent = out.available && out.best_3h_window
                ? `Best Window: ${out.best_3h_window.start_local.slice(11, 16)}–${out.best_3h_window.end_local.slice(11, 20)}`
                : '24-Hour Outdoor Planner';
        }
        const outBody = document.getElementById('bestTimeContent');
        const bestWinEl = document.getElementById('takeawayBestWindow');
        if (bestWinEl && !out.available) {
            bestWinEl.textContent = 'Unavailable';
        }
        if (!out.available) {
            outBody.innerHTML = `<p class="muted">${escapeHtml(out.reason || 'Forecast unavailable.')}</p>`;
            return;
        }
        const win = out.best_3h_window;
        const bh = out.best_hour;
        const ah = out.avoid_hour;
        if (bestWinEl) {
            bestWinEl.textContent = win
                ? `${win.start_local.slice(11, 16)}–${win.end_local.slice(11, 16)} (AQI ${win.avg_aqi})`
                : '--';
        }
        outBody.innerHTML = `
            <p style="margin:0 0 10px;"><strong>${escapeHtml(out.verdict)}</strong></p>
            <div class="grid-3">
                <div class="mini-stat">
                    <div class="label">Best 3h Window</div>
                    <div class="val" style="font-size:1rem;">${win ? escapeHtml(win.start_local.slice(11, 16) + '–' + win.end_local.slice(11, 20)) : '--'}</div>
                    <div class="sub">${win ? `Avg AQI ${win.avg_aqi} (${escapeHtml(win.category)})` : ''}</div>
                </div>
                <div class="mini-stat">
                    <div class="label">Cleanest Hour</div>
                    <div class="val" style="font-size:1rem;">${bh ? escapeHtml(bh.local_time.slice(11, 20)) : '--'}</div>
                    <div class="sub">${bh ? `AQI ${bh.predicted_aqi} (${escapeHtml(bh.category)})` : ''}</div>
                </div>
                <div class="mini-stat">
                    <div class="label">Peak / Avoid</div>
                    <div class="val" style="font-size:1rem;">${ah ? escapeHtml(ah.local_time.slice(11, 20)) : '--'}</div>
                    <div class="sub">${ah ? `AQI ${ah.predicted_aqi} (${escapeHtml(ah.category)})` : ''}</div>
                </div>
            </div>
        `;
    }

    function renderShapDrivers(point) {
        const container = document.getElementById('shapDriversList');
        const methodBadge = document.getElementById('shapMethodBadge');
        if (!point) {
            container.innerHTML = '<p class="muted">No forecast explanation available.</p>';
            return;
        }
        methodBadge.textContent = `${point.explanation_method || 'tree_shap'} · +${point.horizon_hours}h (AQI ${point.predicted_aqi.toFixed(1)})`;
        const drivers = point.feature_drivers || [];
        if (!drivers.length) {
            container.innerHTML = '<p class="muted">No driver breakdown stored for this hour.</p>';
            return;
        }
        const maxAbs = Math.max(...drivers.map((d) => Math.abs(d.contribution)), 1.0);
        container.innerHTML = drivers
            .map((d) => {
                const pct = Math.min(100, Math.round((Math.abs(d.contribution) / maxAbs) * 100));
                const cls = d.direction === 'up' ? 'driver-up' : d.direction === 'down' ? 'driver-down' : 'driver-neutral';
                const sign = d.contribution > 0 ? '+' : '';
                return `
                    <div class="driver-row">
                        <span><strong>${escapeHtml(d.label)}</strong> <span class="muted">(${d.value})</span></span>
                        <div class="driver-bar-track" aria-hidden="true">
                            <div class="driver-bar-fill ${cls}" style="width:${pct}%"></div>
                        </div>
                        <span><strong>${sign}${d.contribution.toFixed(1)}</strong></span>
                    </div>
                `;
            })
            .join('');
    }

    function renderForecastAndModels(bundle) {
        const fc = bundle.forecast;
        const hourSelect = document.getElementById('shapHourSelect');
        const outlookEl = document.getElementById('takeawayOutlook');
        if (!fc || !fc.points || !fc.points.length) {
            currentForecastPoints = [];
            hourSelect.innerHTML = '';
            document.getElementById('forecastModelMeta').textContent = 'No active forecast model trained yet.';
            if (outlookEl) outlookEl.textContent = 'Unavailable';
            if (forecastChart) forecastChart.destroy();
            renderShapDrivers(null);
            return;
        }

        currentForecastPoints = fc.points;
        if (outlookEl) {
            const vals = fc.points.map((p) => Number(p.predicted_aqi)).filter((n) => !Number.isNaN(n));
            if (vals.length) {
                outlookEl.textContent = `Min ${Math.round(Math.min(...vals))} · Peak ${Math.round(Math.max(...vals))}`;
            } else {
                outlookEl.textContent = '--';
            }
        }
        document.getElementById('forecastModelMeta').textContent = `Active: ${fc.model_version} (${fc.model_family})`;

        hourSelect.innerHTML = fc.points
            .map(
                (p, idx) =>
                    `<option value="${idx}">+${p.horizon_hours}h (${new Date(p.target_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}) — AQI ${p.predicted_aqi.toFixed(0)}</option>`
            )
            .join('');
        renderShapDrivers(fc.points[0]);

        const labels = fc.points.map((p) => `+${p.horizon_hours}h`);
        const preds = fc.points.map((p) => p.predicted_aqi);
        const lowers = fc.points.map((p) => p.lower_bound);
        const uppers = fc.points.map((p) => p.upper_bound);

        const ctx = document.getElementById('forecastChart').getContext('2d');
        if (forecastChart) forecastChart.destroy();
        if (typeof Chart !== 'undefined') {
            forecastChart = new Chart(ctx, {
                type: 'line',
                data: {
                    labels,
                    datasets: [
                        {
                            label: 'Upper 90% CI',
                            data: uppers,
                            borderColor: 'rgba(56, 189, 248, 0.25)',
                            backgroundColor: 'rgba(56, 189, 248, 0.14)',
                            pointRadius: 0,
                            fill: '+1',
                            tension: 0.3,
                        },
                        {
                            label: 'Lower 90% CI',
                            data: lowers,
                            borderColor: 'rgba(56, 189, 248, 0.25)',
                            pointRadius: 0,
                            fill: false,
                            tension: 0.3,
                        },
                        {
                            label: 'Predicted CPCB AQI',
                            data: preds,
                            borderColor: '#38bdf8',
                            backgroundColor: '#38bdf8',
                            borderWidth: 2.5,
                            pointRadius: 3,
                            tension: 0.3,
                        },
                    ],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    onClick: (_evt, elements) => {
                        if (elements && elements.length) {
                            const idx = elements[0].index;
                            hourSelect.value = String(idx);
                            renderShapDrivers(currentForecastPoints[idx]);
                        }
                    },
                    scales: {
                        y: { beginAtZero: true },
                    },
                },
            });
        }

        const tbody = document.getElementById('modelComparisonBody');
        tbody.innerHTML = (fc.comparison_summary || [])
            .map(
                (m) => `
                <tr>
                    <td><strong>${escapeHtml(m.label)}</strong> ${m.is_winner ? '<span class="aqi-badge band-good">ACTIVE</span>' : ''}</td>
                    <td>${m.mae.toFixed(2)}</td>
                    <td>${m.rmse.toFixed(2)}</td>
                    <td>${m.mae_24h.toFixed(2)}</td>
                    <td>${m.rmse_24h.toFixed(2)}</td>
                </tr>
            `
            )
            .join('');

        const driftEl = document.getElementById('driftStatusSummary');
        if (bundle.drift) {
            const d = bundle.drift;
            driftEl.innerHTML = `
                <strong>Drift Status:</strong> ${escapeHtml(d.overall_status.toUpperCase())} |
                Target PSI: ${d.target_psi.toFixed(3)} |
                Baseline RMSE: ${d.baseline_test_rmse.toFixed(2)}
                ${d.alerts && d.alerts.length ? `<div class="muted" style="margin-top:4px;">${escapeHtml(d.alerts[0])}</div>` : ''}
            `;
        } else {
            driftEl.textContent = 'No drift report generated yet.';
        }
    }

    function renderAnomalies(bundle) {
        const list = document.getElementById('anomaliesFeed');
        const rows = bundle.anomalies || [];
        if (!rows.length) {
            list.innerHTML = '<div class="feed-item muted">No recent anomalies flagged for this location.</div>';
            return;
        }
        list.innerHTML = rows
            .map(
                (a) => `
                <div class="feed-item">
                    <div style="display:flex; justify-content:space-between; gap:8px;">
                        <strong>${escapeHtml(a.detector)} (${escapeHtml(a.severity.toUpperCase())})</strong>
                        <span class="muted">${new Date(a.observed_at).toLocaleString()}</span>
                    </div>
                    <div style="margin-top:4px;">${escapeHtml(a.reason)}</div>
                </div>
            `
            )
            .join('');
    }

    async function loadHistoryChart() {
        const now = new Date();
        const daysMap = { '24h': 1, '7d': 7, '30d': 30, '90d': 90 };
        const days = daysMap[historyRange] || 7;
        const start = new Date(now.getTime() - days * 86400 * 1000).toISOString();
        const granularity = days >= 30 ? 'daily' : 'hourly';
        const url = `/api/v1/observations/history?city=${encodeURIComponent(selectedCity)}&start=${encodeURIComponent(start)}&granularity=${granularity}&include_demo=${includeDemo}&limit=1000`;

        try {
            const data = await fetchJson(url);
            const rows = granularity === 'daily' ? (data.aggregates || []) : (data.observations || []);
            const fieldMap = {
                cpcb_aqi: granularity === 'daily' ? 'cpcb_aqi_avg' : 'cpcb_aqi',
                pm25: granularity === 'daily' ? 'pm25_avg' : 'pm25',
                pm10: granularity === 'daily' ? 'pm10_avg' : 'pm10',
                no2: granularity === 'daily' ? 'no2_avg' : 'no2',
                o3: granularity === 'daily' ? 'o3_avg' : 'o3',
                temperature_c: granularity === 'daily' ? 'temperature_c_avg' : 'temperature_c',
            };
            const key = fieldMap[historyMetric] || 'cpcb_aqi';
            const labels = rows.map((r) =>
                granularity === 'daily'
                    ? new Date(r.timestamp).toLocaleDateString()
                    : new Date(r.observed_at).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit' })
            );
            const values = rows.map((r) => r[key]);

            const ctx = document.getElementById('historyChart').getContext('2d');
            if (historyChart) historyChart.destroy();
            if (typeof Chart !== 'undefined') {
                historyChart = new Chart(ctx, {
                    type: 'line',
                    data: {
                        labels,
                        datasets: [
                            {
                                label: `${historyMetric.toUpperCase()} (${granularity})`,
                                data: values,
                                borderColor: '#22c55e',
                                backgroundColor: 'rgba(34, 197, 94, 0.14)',
                                fill: true,
                                pointRadius: rows.length > 60 ? 0 : 2.5,
                                tension: 0.25,
                            },
                        ],
                    },
                    options: {
                        responsive: true,
                        maintainAspectRatio: false,
                    },
                });
            }
        } catch (err) {
            console.error('History chart failed:', err);
        }
    }

    async function loadMapAndComparison() {
        try {
            const latestList = await fetchJson(`/api/v1/observations/latest?include_demo=${includeDemo}`);
            const latestBySlug = {};
            for (const o of latestList) latestBySlug[o.location_slug] = o;

            document.querySelectorAll('#cityPills .city-pill-btn').forEach((btn) => {
                const obs = latestBySlug[btn.dataset.slug];
                const loc = allLocations.find((l) => l.slug === btn.dataset.slug);
                const cityName = loc ? loc.city : btn.dataset.slug;
                const dotColor = categoryColor(obs ? obs.cpcb_category : '');
                const aqiVal = obs && obs.cpcb_aqi != null ? Math.round(Number(obs.cpcb_aqi)) : null;
                btn.innerHTML = `<span class="pill-dot" style="background:${dotColor}" aria-hidden="true"></span><span>${escapeHtml(cityName)}</span>${aqiVal !== null ? ` <span class="muted" style="font-size:0.74rem;">${aqiVal}</span>` : ''}`;
            });

            if (typeof L !== 'undefined' && document.getElementById('aqMap')) {
                if (!leafletMap) {
                    leafletMap = L.map('aqMap').setView([25.0, 40.0], 2);
                    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
                        attribution: '&copy; OpenStreetMap contributors',
                        maxZoom: 18,
                    }).addTo(leafletMap);
                }
                mapMarkers.forEach((m) => m.remove());
                mapMarkers = [];
                for (const loc of allLocations) {
                    const obs = latestBySlug[loc.slug];
                    const aqi = obs && obs.cpcb_aqi != null ? obs.cpcb_aqi : null;
                    const color = categoryColor(obs ? obs.cpcb_category : '');
                    const marker = L.circleMarker([loc.latitude, loc.longitude], {
                        radius: loc.slug === selectedCity ? 12 : 9,
                        color: '#ffffff',
                        weight: loc.slug === selectedCity ? 3 : 1.5,
                        fillColor: color,
                        fillOpacity: 0.9,
                    }).addTo(leafletMap);

                    marker.bindPopup(
                        `<strong>${escapeHtml(loc.city)}</strong><br>` +
                            `CPCB AQI: <strong>${aqi != null ? aqi : 'N/A'}</strong> (${escapeHtml(obs ? obs.cpcb_category : 'No Data')})<br>` +
                            `PM2.5: ${obs && obs.pm25 != null ? obs.pm25.toFixed(1) : '--'} µg/m³`
                    );
                    marker.on('click', () => selectCity(loc.slug, true));
                    mapMarkers.push(marker);
                }
            }

            const checked = Array.from(document.querySelectorAll('.compare-city-cb:checked')).map((el) => el.value);
            const slugs = checked.length ? checked : allLocations.slice(0, 5).map((l) => l.slug);
            const cmp = await fetchJson(`/api/v1/observations/compare?cities=${encodeURIComponent(slugs.join(','))}&include_demo=${includeDemo}`);

            const tbody = document.getElementById('compareTableBody');
            tbody.innerHTML = cmp
                .map((row) => {
                    const l = row.location;
                    const obs = row.latest;
                    return `
                        <tr>
                            <td><button type="button" class="btn-ui btn-ui-sm" onclick="window.__selectAirCity('${escapeHtml(l.slug)}')">${escapeHtml(l.city)}</button></td>
                            <td>${obs && obs.cpcb_aqi != null ? `<span class="aqi-badge ${categoryBandClass(obs.cpcb_category)}">${obs.cpcb_aqi} (${escapeHtml(obs.cpcb_category)})</span>` : '--'}</td>
                            <td>${fmtNum(row.avg_aqi_24h)}</td>
                            <td>${row.max_aqi_24h != null ? row.max_aqi_24h : '--'}</td>
                            <td>${obs ? fmtNum(obs.pm25, ' µg/m³') : '--'}</td>
                            <td>${obs ? fmtNum(obs.temperature_c, ' °C') : '--'}</td>
                            <td>${escapeHtml(l.area_type)}</td>
                        </tr>
                    `;
                })
                .join('');

            const ctx = document.getElementById('compareChart').getContext('2d');
            if (compareChart) compareChart.destroy();
            if (typeof Chart !== 'undefined') {
                compareChart = new Chart(ctx, {
                    type: 'bar',
                    data: {
                        labels: cmp.map((r) => r.location.city),
                        datasets: [
                            {
                                label: 'Latest CPCB AQI',
                                data: cmp.map((r) => (r.latest ? r.latest.cpcb_aqi : 0)),
                                backgroundColor: cmp.map((r) => categoryColor(r.latest ? r.latest.cpcb_category : '')),
                                borderRadius: 6,
                            },
                            {
                                label: '24h Avg AQI',
                                data: cmp.map((r) => r.avg_aqi_24h || 0),
                                backgroundColor: 'rgba(148, 163, 184, 0.45)',
                                borderRadius: 6,
                            },
                        ],
                    },
                    options: {
                        responsive: true,
                        maintainAspectRatio: false,
                        scales: { y: { beginAtZero: true } },
                    },
                });
            }
        } catch (err) {
            console.error('Comparison/map load failed:', err);
        }
    }

    async function loadCityBundle() {
        try {
            const bundle = await fetchJson(`/api/v1/insights/dashboard/${encodeURIComponent(selectedCity)}?include_demo=${includeDemo}`);
            renderHero(bundle);
            renderHealthAndOutdoor(bundle);
            renderForecastAndModels(bundle);
            renderAnomalies(bundle);
            await loadHistoryChart();
        } catch (err) {
            console.error('Dashboard bundle load failed:', err);
        }
    }

    async function selectCity(slug, notify) {
        selectedCity = slug;
        const select = document.getElementById('citySelect');
        if (select) select.value = slug;
        document.querySelectorAll('.city-pill-btn').forEach((btn) => {
            btn.classList.toggle('active', btn.dataset.slug === slug);
        });
        await loadCityBundle();
        await loadMapAndComparison();
        if (notify && typeof window.showUiToast === 'function') {
            const loc = allLocations.find((l) => l.slug === slug);
            window.showUiToast(`Loaded telemetry for ${loc ? loc.city : slug}`);
        }
    }
    window.__selectAirCity = (slug) => selectCity(slug, true);

    async function loadUserAlerts() {
        if (!cfg.isAuthenticated) return;
        const rulesList = document.getElementById('alertRulesList');
        const eventsList = document.getElementById('alertEventsList');
        try {
            const [rulesRes, eventsRes] = await Promise.allSettled([
                fetchJson('/api/v1/alerts/rules'),
                fetchJson('/api/v1/alerts/events?limit=15'),
            ]);
            const rules = rulesRes.status === 'fulfilled' ? rulesRes.value : [];
            const events = eventsRes.status === 'fulfilled' ? eventsRes.value : [];
            rulesList.innerHTML = rules.length
                ? rules
                      .map(
                          (r) => `
                        <div class="feed-item" style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
                            <span><strong>${escapeHtml(r.city)}</strong> · ${escapeHtml(r.metric.toUpperCase())} ≥ ${r.threshold}</span>
                            <button type="button" class="btn-ui btn-ui-sm btn-ui-danger" onclick="window.__deleteAlertRule(${r.id})">Delete</button>
                        </div>
                    `
                      )
                      .join('')
                : '<div class="feed-item muted">No custom alert rules configured yet.</div>';

            eventsList.innerHTML = events.length
                ? events
                      .map(
                          (ev) => `
                        <div class="feed-item" style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
                            <div>
                                <div>${escapeHtml(ev.message)}</div>
                                <div class="muted">${new Date(ev.triggered_at).toLocaleString()}</div>
                            </div>
                            ${
                                ev.acknowledged
                                    ? '<span class="muted">Acknowledged</span>'
                                    : `<button type="button" class="btn-ui btn-ui-sm" onclick="window.__ackAlertEvent(${ev.id})">Acknowledge</button>`
                            }
                        </div>
                    `
                      )
                      .join('')
                : '<div class="feed-item muted">No triggered alerts yet.</div>';
        } catch (err) {
            console.error('Alert load failed:', err);
        }
    }

    window.__deleteAlertRule = async function (ruleId) {
        await fetchJson(`/api/v1/alerts/rules/${ruleId}`, {
            method: 'DELETE',
            headers: { 'X-CSRFToken': getCookie('csrftoken') },
        });
        await loadUserAlerts();
        if (typeof window.showUiToast === 'function') window.showUiToast('Alert rule removed.');
    };

    window.__ackAlertEvent = async function (eventId) {
        await fetchJson(`/api/v1/alerts/events/${eventId}/acknowledge`, {
            method: 'POST',
            headers: { 'X-CSRFToken': getCookie('csrftoken') },
        });
        await loadUserAlerts();
        if (typeof window.showUiToast === 'function') window.showUiToast('Alert event acknowledged.');
    };

    function connectSSE() {
        const pill = document.getElementById('sseStatusPill');
        const label = document.getElementById('sseStatusText');
        if (!window.EventSource) return;

        const obsStream = new EventSource(`/api/v1/stream/observations/?include_demo=${includeDemo}`);
        obsStream.addEventListener('snapshot', () => {
            if (pill) pill.classList.add('live');
            if (label) label.textContent = 'Live SSE Connected';
        });
        obsStream.addEventListener('observation', (evt) => {
            try {
                const obs = JSON.parse(evt.data);
                if (obs.location_slug === selectedCity) {
                    loadCityBundle();
                }
                loadMapAndComparison();
            } catch (_) {}
        });
        obsStream.onerror = () => {
            if (pill) pill.classList.remove('live');
            if (label) label.textContent = 'SSE Reconnecting';
        };

        if (cfg.isAuthenticated) {
            const alertStream = new EventSource('/api/v1/stream/alerts/');
            alertStream.addEventListener('alert', () => {
                loadUserAlerts();
            });
        }
    }

    async function askAssistant(question) {
        const answerBox = document.getElementById('assistantResponse');
        const btn = document.getElementById('assistantSubmitBtn');
        btn.disabled = true;
        answerBox.innerHTML = '<span class="muted">Querying stored project data...</span>';
        try {
            const res = await fetchJson('/api/v1/assistant/ask', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCookie('csrftoken'),
                },
                body: JSON.stringify({
                    question,
                    city_slug: selectedCity,
                    include_demo: includeDemo,
                }),
            });
            const badge = res.grounded
                ? '<span class="aqi-badge band-good">Grounded in Stored Data</span>'
                : '<span class="aqi-badge band-unknown">Not In Stored Data</span>';
            const cites = (res.citations || [])
                .map(
                    (c) =>
                        `<li><code>${escapeHtml(c.table)}</code> · ${escapeHtml(c.location)} · ${escapeHtml(c.summary)}</li>`
                )
                .join('');
            answerBox.innerHTML = `
                <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:8px;">
                    ${badge}
                    <span class="muted">${escapeHtml(res.engine)}</span>
                </div>
                <p style="margin:0;">${escapeHtml(res.answer)}</p>
                ${cites ? `<details style="margin-top:8px;"><summary class="muted">View Stored Data Citations (${res.citations.length})</summary><ul class="citation-list">${cites}</ul></details>` : ''}
            `;
        } catch (err) {
            answerBox.innerHTML = `<span class="muted">Error: ${escapeHtml(err.message)}</span>`;
        } finally {
            btn.disabled = false;
        }
    }

    async function init() {
        attachSpotlightEffects();
        try {
            allLocations = await fetchJson(`/api/v1/locations?include_demo=${includeDemo}`);
        } catch (_) {
            allLocations = [];
        }

        const select = document.getElementById('citySelect');
        const pills = document.getElementById('cityPills');
        const compareBox = document.getElementById('compareCityCheckboxes');
        const alertCitySelect = document.getElementById('alertLocationSelect');

        if (allLocations.length) {
            if (!allLocations.some((l) => l.slug === selectedCity)) {
                selectedCity = allLocations[0].slug;
            }
            select.innerHTML = allLocations
                .map((l) => `<option value="${escapeHtml(l.slug)}">${escapeHtml(l.city)} (${escapeHtml(l.country || l.area_type)})</option>`)
                .join('');
            select.value = selectedCity;

            pills.innerHTML = allLocations
                .map(
                    (l) =>
                        `<button type="button" class="btn-ui btn-ui-sm city-pill-btn ${l.slug === selectedCity ? 'active' : ''}" data-slug="${escapeHtml(l.slug)}"><span class="pill-dot" aria-hidden="true"></span><span>${escapeHtml(l.city)}</span></button>`
                )
                .join('');
            pills.querySelectorAll('.city-pill-btn').forEach((btn) => {
                btn.addEventListener('click', () => selectCity(btn.dataset.slug, true));
            });

            const defaults = new Set(['delhi', 'mumbai', 'bengaluru', 'beijing', 'zurich']);
            compareBox.innerHTML = allLocations
                .map(
                    (l) => `
                    <label style="display:inline-flex; align-items:center; gap:5px; font-size:0.84rem; cursor:pointer;">
                        <input type="checkbox" class="compare-city-cb" value="${escapeHtml(l.slug)}" ${defaults.has(l.slug) ? 'checked' : ''}>
                        ${escapeHtml(l.city)}
                    </label>
                `
                )
                .join('');
            compareBox.querySelectorAll('.compare-city-cb').forEach((cb) => {
                cb.addEventListener('change', loadMapAndComparison);
            });

            if (alertCitySelect) {
                alertCitySelect.innerHTML = allLocations
                    .map((l) => `<option value="${escapeHtml(l.slug)}">${escapeHtml(l.city)}</option>`)
                    .join('');
                alertCitySelect.value = selectedCity;
            }
        }

        select.addEventListener('change', () => selectCity(select.value, true));

        const legendBtn = document.getElementById('toggleLegendBtn');
        const legendBar = document.getElementById('aqiLegendBar');
        if (legendBtn && legendBar) {
            legendBtn.addEventListener('click', () => {
                const open = legendBar.classList.toggle('open');
                legendBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
            });
        }

        document.getElementById('includeDemoToggle').addEventListener('change', async (e) => {
            includeDemo = Boolean(e.target.checked);
            await loadCityBundle();
            await loadMapAndComparison();
        });

        document.querySelectorAll('.range-btn').forEach((btn) => {
            btn.addEventListener('click', async () => {
                historyRange = btn.dataset.range;
                document.querySelectorAll('.range-btn').forEach((b) => b.classList.remove('active'));
                btn.classList.add('active');
                await loadHistoryChart();
            });
        });

        document.getElementById('historyMetricSelect').addEventListener('change', async (e) => {
            historyMetric = e.target.value;
            await loadHistoryChart();
        });

        document.getElementById('shapHourSelect').addEventListener('change', (e) => {
            const idx = Number(e.target.value);
            if (!Number.isNaN(idx) && currentForecastPoints[idx]) {
                renderShapDrivers(currentForecastPoints[idx]);
            }
        });

        const alertForm = document.getElementById('alertRuleForm');
        if (alertForm) {
            alertForm.addEventListener('submit', async (e) => {
                e.preventDefault();
                const errBox = document.getElementById('alertFormMsg');
                errBox.textContent = '';
                try {
                    await fetchJson('/api/v1/alerts/rules', {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json',
                            'X-CSRFToken': getCookie('csrftoken'),
                        },
                        body: JSON.stringify({
                            location_slug: document.getElementById('alertLocationSelect').value,
                            metric: document.getElementById('alertMetricSelect').value,
                            threshold: Number(document.getElementById('alertThresholdInput').value),
                        }),
                    });
                    errBox.textContent = 'Alert rule saved.';
                    await loadUserAlerts();
                    if (typeof window.showUiToast === 'function') {
                        window.showUiToast('Custom alert rule saved.');
                    }
                } catch (err) {
                    errBox.textContent = err.message;
                }
            });
        }

        document.getElementById('assistantForm').addEventListener('submit', async (e) => {
            e.preventDefault();
            const input = document.getElementById('assistantQuestionInput');
            if (input.value.trim()) await askAssistant(input.value.trim());
        });

        document.querySelectorAll('.assistant-prompt-chip').forEach((chip) => {
            chip.addEventListener('click', async () => {
                const q = chip.dataset.question;
                document.getElementById('assistantQuestionInput').value = q;
                await askAssistant(q);
            });
        });

        await loadCityBundle();
        await loadMapAndComparison();
        await loadUserAlerts();
        connectSSE();
    }

    document.addEventListener('DOMContentLoaded', init);
})();
