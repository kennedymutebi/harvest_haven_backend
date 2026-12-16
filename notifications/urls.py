"""Admin notification URLs mounted at /api/notifications/."""

from django.urls import path

from notifications.views import (
    AdminNotificationUnreadCountView,
    AdminSendNotificationView,
    AdminSentNotificationsListView,
)

urlpatterns = [
    path('send/', AdminSendNotificationView.as_view(), name='admin-notifications-send'),
    path('sent/', AdminSentNotificationsListView.as_view(), name='admin-notifications-sent'),
    path(
        'unread-count/',
        AdminNotificationUnreadCountView.as_view(),
        name='admin-notifications-unread-count',
    ),
]
