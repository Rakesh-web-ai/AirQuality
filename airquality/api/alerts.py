from __future__ import annotations

import logging
from collections import defaultdict

from django.db import IntegrityError

from airquality.models import AirQualityObservation, AlertEvent, AlertRule

from .stream import live_broker

logger = logging.getLogger('airquality.api.alerts')


def evaluate_alerts_for_observations(observations: list[AirQualityObservation]) -> list[AlertEvent]:
    """Evaluate active AlertRules against newly stored real non-forecast observations."""
    real_obs = [o for o in observations if not o.is_forecast and not o.is_demo]
    if not real_obs:
        return []

    location_ids = {o.location_id for o in real_obs}
    rules_by_loc: dict[int, list[AlertRule]] = defaultdict(list)
    for rule in (
        AlertRule.objects.select_related('location', 'user')
        .filter(location_id__in=location_ids, is_active=True)
    ):
        rules_by_loc[rule.location_id].append(rule)

    if not rules_by_loc:
        return []

    created_events: list[AlertEvent] = []
    for obs in real_obs:
        for rule in rules_by_loc.get(obs.location_id, []):
            value = getattr(obs, rule.metric, None)
            if value is None or float(value) < rule.threshold:
                continue

            msg = (
                f'{rule.location.city}: {rule.metric.upper()} reached {value} '
                f'(threshold {rule.threshold})'
            )
            try:
                ev, created = AlertEvent.objects.get_or_create(
                    rule=rule,
                    observed_at=obs.observed_at,
                    defaults={
                        'location_id': obs.location_id,
                        'observation_id_ref': obs.id,
                        'metric': rule.metric,
                        'observed_value': float(value),
                        'threshold': rule.threshold,
                        'message': msg[:255],
                    },
                )
            except IntegrityError:
                continue

            if created:
                created_events.append(ev)
                live_broker.publish(
                    'alert',
                    {
                        'id': ev.id,
                        'rule_id': rule.id,
                        'user_id': rule.user_id,
                        'location_slug': rule.location.slug,
                        'city': rule.location.city,
                        'observed_at': obs.observed_at.isoformat(),
                        'metric': ev.metric,
                        'observed_value': ev.observed_value,
                        'threshold': ev.threshold,
                        'message': ev.message,
                        'acknowledged': ev.acknowledged,
                        'triggered_at': ev.triggered_at.isoformat(),
                    },
                )

    return created_events
