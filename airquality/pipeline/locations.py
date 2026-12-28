from dataclasses import dataclass

from airquality.models import MonitoringLocation

DEFAULT_LOCATIONS = [
    {
        'slug': 'delhi',
        'name': 'Delhi Central',
        'city': 'Delhi',
        'country': 'India',
        'latitude': 28.6139,
        'longitude': 77.2090,
        'timezone_name': 'Asia/Kolkata',
        'area_type': 'industrial',
        'location_kind': 'public_api',
    },
    {
        'slug': 'mumbai',
        'name': 'Mumbai Central',
        'city': 'Mumbai',
        'country': 'India',
        'latitude': 19.0760,
        'longitude': 72.8777,
        'timezone_name': 'Asia/Kolkata',
        'area_type': 'mixed',
        'location_kind': 'public_api',
    },
    {
        'slug': 'bengaluru',
        'name': 'Bengaluru Central',
        'city': 'Bengaluru',
        'country': 'India',
        'latitude': 12.9716,
        'longitude': 77.5946,
        'timezone_name': 'Asia/Kolkata',
        'area_type': 'residential',
        'location_kind': 'public_api',
    },
    {
        'slug': 'kolkata',
        'name': 'Kolkata Central',
        'city': 'Kolkata',
        'country': 'India',
        'latitude': 22.5726,
        'longitude': 88.3639,
        'timezone_name': 'Asia/Kolkata',
        'area_type': 'mixed',
        'location_kind': 'public_api',
    },
    {
        'slug': 'chennai',
        'name': 'Chennai Central',
        'city': 'Chennai',
        'country': 'India',
        'latitude': 13.0827,
        'longitude': 80.2707,
        'timezone_name': 'Asia/Kolkata',
        'area_type': 'mixed',
        'location_kind': 'public_api',
    },
    {
        'slug': 'beijing',
        'name': 'Beijing Central',
        'city': 'Beijing',
        'country': 'China',
        'latitude': 39.9042,
        'longitude': 116.4074,
        'timezone_name': 'Asia/Shanghai',
        'area_type': 'industrial',
        'location_kind': 'public_api',
    },
    {
        'slug': 'moscow',
        'name': 'Moscow Central',
        'city': 'Moscow',
        'country': 'Russia',
        'latitude': 55.7558,
        'longitude': 37.6173,
        'timezone_name': 'Europe/Moscow',
        'area_type': 'industrial',
        'location_kind': 'public_api',
    },
    {
        'slug': 'zurich',
        'name': 'Zurich Central',
        'city': 'Zurich',
        'country': 'Switzerland',
        'latitude': 47.3769,
        'longitude': 8.5417,
        'timezone_name': 'Europe/Zurich',
        'area_type': 'residential',
        'location_kind': 'public_api',
    },
    {
        'slug': 'vancouver',
        'name': 'Vancouver Central',
        'city': 'Vancouver',
        'country': 'Canada',
        'latitude': 49.2827,
        'longitude': -123.1207,
        'timezone_name': 'America/Vancouver',
        'area_type': 'residential',
        'location_kind': 'public_api',
    },
    {
        'slug': 'stockholm',
        'name': 'Stockholm Central',
        'city': 'Stockholm',
        'country': 'Sweden',
        'latitude': 59.3293,
        'longitude': 18.0686,
        'timezone_name': 'Europe/Stockholm',
        'area_type': 'residential',
        'location_kind': 'public_api',
    },
]


def ensure_default_locations() -> list[MonitoringLocation]:
    """Create or update the curated default monitoring locations idempotently."""
    locations: list[MonitoringLocation] = []
    for entry in DEFAULT_LOCATIONS:
        loc, _ = MonitoringLocation.objects.update_or_create(
            slug=entry['slug'],
            defaults={
                'name': entry['name'],
                'city': entry['city'],
                'country': entry['country'],
                'latitude': entry['latitude'],
                'longitude': entry['longitude'],
                'timezone_name': entry['timezone_name'],
                'area_type': entry['area_type'],
                'location_kind': entry['location_kind'],
                'is_active': True,
                'is_demo': False,
            },
        )
        locations.append(loc)
    return locations
