"""
URL configuration for AirQualityProject project.
"""
from django.contrib import admin
from django.urls import include, path

from airquality.api import api_v1
from airquality.api.stream import sse_alerts_stream, sse_observations_stream

urlpatterns = [
    path('admin/', admin.site.urls),
    path('accounts/', include('django.contrib.auth.urls')),
    path('api/v1/stream/observations/', sse_observations_stream, name='api-v1-stream-observations'),
    path('api/v1/stream/alerts/', sse_alerts_stream, name='api-v1-stream-alerts'),
    path('api/v1/', api_v1.urls),
    path('', include('airquality.urls')),
]

handler404 = 'airquality.views.custom_404'
