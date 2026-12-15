"""Admin notification URLs mounted at /api/notifications/."""

from django.urls import path

from notifications.views import (
    AdminSendNotificationView,
    AdminSentNotificationsListView,
)

urlpatterns = [
    path('send/', AdminSendNotificationView.as_view(), name='admin-notifications-send'),
    path('sent/', AdminSentNotificationsListView.as_view(), name='admin-notifications-sent'),
]
