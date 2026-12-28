"""
URL configuration for AirQualityProject project.
"""
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('admin/', admin.site.urls),
    path('accounts/', include('django.contrib.auth.urls')),
    path('', include('airquality.urls')),
]

handler404 = 'airquality.views.custom_404'
