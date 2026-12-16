"""Mobile API router mounted at /api/mobile/."""

from django.urls import include, path

from mobile_api.views import (
    MobileAnalyticsView,
    MobileDashboardView,
    MobileHistoryView,
    MobileSavingsLedgerView,
    MobileTransactionsView,
    MobileWithdrawalsLedgerView,
)
from notifications.views import (
    MobileNotificationListView,
    MobileNotificationMarkAllReadView,
    MobileNotificationMarkReadView,
    MobileNotificationUnreadCountView,
)
from messaging.views import MobileMessagesMarkReadView, MobileMessagesView
from realtime.views import MobileUpdatesView
from targets.views import (
    MobileTargetContributeView,
    MobileTargetDetailView,
    MobileTargetsListCreateView,
)

urlpatterns = [
    path('', include('authentication.mobile_urls')),
    path('dashboard/', MobileDashboardView.as_view(), name='mobile-dashboard'),
    path('analytics/', MobileAnalyticsView.as_view(), name='mobile-analytics'),
    path('savings/', MobileSavingsLedgerView.as_view(), name='mobile-savings'),
    path('withdrawals/', MobileWithdrawalsLedgerView.as_view(), name='mobile-withdrawals'),
    path('transactions/', MobileTransactionsView.as_view(), name='mobile-transactions'),
    path('history/', MobileHistoryView.as_view(), name='mobile-history'),
    path('notifications/', MobileNotificationListView.as_view(), name='mobile-notifications'),
    path(
        'notifications/unread-count/',
        MobileNotificationUnreadCountView.as_view(),
        name='mobile-notifications-unread-count',
    ),
    path(
        'notifications/read-all/',
        MobileNotificationMarkAllReadView.as_view(),
        name='mobile-notifications-read-all',
    ),
    path(
        'notifications/<int:notification_id>/read/',
        MobileNotificationMarkReadView.as_view(),
        name='mobile-notifications-mark-read',
    ),
    path('targets/', MobileTargetsListCreateView.as_view(), name='mobile-targets'),
    path(
        'targets/<int:target_id>/',
        MobileTargetDetailView.as_view(),
        name='mobile-target-detail',
    ),
    path(
        'targets/<int:target_id>/contribute/',
        MobileTargetContributeView.as_view(),
        name='mobile-target-contribute',
    ),
    path('messages/', MobileMessagesView.as_view(), name='mobile-messages'),
    path(
        'messages/read/',
        MobileMessagesMarkReadView.as_view(),
        name='mobile-messages-read',
    ),
    path('updates/', MobileUpdatesView.as_view(), name='mobile-updates'),
]
