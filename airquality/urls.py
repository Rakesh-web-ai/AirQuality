from django.urls import path

from . import views

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('classifier/', views.home, name='home'),
    path('predict/', views.predict, name='predict'),
    path('register/', views.register, name='register'),
    path('logout/', views.logout_view, name='logout'),
]
