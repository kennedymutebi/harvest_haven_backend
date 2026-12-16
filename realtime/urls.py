from django.urls import path

from realtime.views import AdminUpdatesView

urlpatterns = [
    path('updates/', AdminUpdatesView.as_view(), name='admin-realtime-updates'),
]
