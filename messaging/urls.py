"""Admin messaging URLs mounted at /api/messages/."""

from django.urls import path

from messaging.views import (
    AdminConversationReplyView,
    AdminConversationsListView,
    AdminConversationThreadView,
)

urlpatterns = [
    path(
        'conversations/',
        AdminConversationsListView.as_view(),
        name='admin-messages-conversations',
    ),
    path(
        'conversations/<int:member_id>/',
        AdminConversationThreadView.as_view(),
        name='admin-messages-thread',
    ),
    path(
        'conversations/<int:member_id>/reply/',
        AdminConversationReplyView.as_view(),
        name='admin-messages-reply',
    ),
]
