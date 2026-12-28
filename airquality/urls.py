from django.urls import path

from . import views

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('classifier/', views.home, name='home'),
    path('predict/', views.predict, name='predict'),
    path('register/', views.register, name='register'),
    path('logout/', views.logout_view, name='logout'),
    path('healthz', views.healthz, name='healthz'),
    path('readyz', views.readyz, name='readyz'),
]
