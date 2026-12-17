"""Typed DRF serializers used purely for OpenAPI / Swagger schema documentation.

All examples use synthetic placeholder values — never real credentials or secrets.
"""

from rest_framework import serializers


# ---------------------------------------------------------------------------
# Common
# ---------------------------------------------------------------------------

class MessageResponseDocSerializer(serializers.Serializer):
    message = serializers.CharField()


class DetailErrorDocSerializer(serializers.Serializer):
    detail = serializers.CharField()


# ---------------------------------------------------------------------------
# Mobile Auth & Profile
# ---------------------------------------------------------------------------

class MobileAuthUserDocSerializer(serializers.Serializer):
    id = serializers.CharField()
    membership_id = serializers.CharField()
    username = serializers.CharField()
    full_name = serializers.CharField()
    role = serializers.ChoiceField(choices=['member'])


class MobileAuthResponseDocSerializer(serializers.Serializer):
    token = serializers.CharField(help_text='JWT access token (alias of access).')
    access = serializers.CharField(help_text='JWT access token.')
    refresh = serializers.CharField(help_text='JWT refresh token.')
    user = MobileAuthUserDocSerializer()


class MobileTokenRefreshResponseDocSerializer(serializers.Serializer):
    token = serializers.CharField()
    access = serializers.CharField()
    refresh = serializers.CharField()


class MobileVerifyCodeResponseDocSerializer(serializers.Serializer):
    reset_token = serializers.UUIDField()


class MobileProfileResponseDocSerializer(serializers.Serializer):
    customer_id = serializers.CharField()
    full_name = serializers.CharField()
    username = serializers.CharField()
    email = serializers.EmailField(allow_null=True)
    phone_number = serializers.CharField(allow_null=True)
    avatar_id = serializers.ChoiceField(
        choices=['preset_green', 'preset_teal', 'preset_amber', 'preset_navy']
    )
    avatar_url = serializers.CharField(allow_null=True)
    language = serializers.ChoiceField(choices=['English', 'Luganda'])


class MobileProfilePhotoUploadDocSerializer(serializers.Serializer):
    photo = serializers.ImageField(
        help_text='Profile image (JPEG/PNG/WebP, max 5 MB; resized to <=512px, EXIF stripped).'
    )


# ---------------------------------------------------------------------------
# Admin Member Codes
# ---------------------------------------------------------------------------

class AdminActivationCodeResponseDocSerializer(serializers.Serializer):
    membership_id = serializers.CharField()
    username = serializers.CharField()
    activation_code = serializers.CharField(help_text='One-time 6-digit code; returned once.')
    expires_at = serializers.DateTimeField()


class AdminResetCodeResponseDocSerializer(serializers.Serializer):
    membership_id = serializers.CharField()
    username = serializers.CharField()
    reset_code = serializers.CharField(help_text='One-time 6-digit code; returned once.')
    expires_at = serializers.DateTimeField()


class OpenResetRequestItemDocSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    member_id = serializers.IntegerField()
    membership_id = serializers.CharField()
    username = serializers.CharField()
    member_name = serializers.CharField()
    requested_at = serializers.DateTimeField()


class OpenResetRequestListResponseDocSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    results = OpenResetRequestItemDocSerializer(many=True)


# ---------------------------------------------------------------------------
# Mobile Finance (Stage 2)
# ---------------------------------------------------------------------------

class MobileDashboardResponseDocSerializer(serializers.Serializer):
    display_name = serializers.CharField()
    total_balance = serializers.IntegerField()
    change_percent = serializers.FloatField()
    withdrawals = serializers.IntegerField()
    charges = serializers.IntegerField()
    deposits = serializers.IntegerField()
    last_month = serializers.IntegerField()
    this_month = serializers.IntegerField()
    target_name = serializers.CharField(allow_blank=True)
    target_progress = serializers.FloatField()
    received_today = serializers.IntegerField()
    withdrawn_today = serializers.IntegerField()
    unread_notifications = serializers.IntegerField()


class BalanceSeriesPointDocSerializer(serializers.Serializer):
    month = serializers.CharField()
    low = serializers.IntegerField()
    mid = serializers.IntegerField()
    high = serializers.IntegerField()


class MonthlySavingsPointDocSerializer(serializers.Serializer):
    month = serializers.CharField()
    amount = serializers.IntegerField()


class MobileAnalyticsResponseDocSerializer(serializers.Serializer):
    total_saving_this_month = serializers.IntegerField()
    balance = serializers.IntegerField()
    selected_month = serializers.CharField()
    unread_notifications = serializers.IntegerField()
    balance_series = BalanceSeriesPointDocSerializer(many=True)
    monthly_savings = MonthlySavingsPointDocSerializer(many=True)


class LedgerEntryDocSerializer(serializers.Serializer):
    id = serializers.CharField()
    date = serializers.DateField()
    amount = serializers.IntegerField()


class MobileLedgerResponseDocSerializer(serializers.Serializer):
    total_amount = serializers.IntegerField()
    unread_notifications = serializers.IntegerField()
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    entries = LedgerEntryDocSerializer(many=True)


class TransactionEntryDocSerializer(serializers.Serializer):
    id = serializers.CharField()
    type = serializers.ChoiceField(choices=['deposit', 'withdrawal'])
    title = serializers.CharField()
    subtitle = serializers.CharField()
    amount = serializers.IntegerField()
    date = serializers.DateField()
    date_group = serializers.CharField()


class MobileTransactionsResponseDocSerializer(serializers.Serializer):
    unread_notifications = serializers.IntegerField()
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    entries = TransactionEntryDocSerializer(many=True)


class HistoryItemDocSerializer(serializers.Serializer):
    id = serializers.CharField()
    period_label = serializers.CharField()
    as_of_date = serializers.DateField()
    total_collected = serializers.IntegerField()
    total_withdrawn = serializers.IntegerField()
    charges = serializers.IntegerField()
    closing_balance = serializers.IntegerField()
    initially_expanded = serializers.BooleanField()


class MobileHistoryResponseDocSerializer(serializers.Serializer):
    period = serializers.ChoiceField(choices=['daily', 'monthly'])
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = HistoryItemDocSerializer(many=True)


# ---------------------------------------------------------------------------
# Notifications (Stage 3)
# ---------------------------------------------------------------------------

class NotificationItemDocSerializer(serializers.Serializer):
    id = serializers.CharField()
    category = serializers.ChoiceField(
        choices=['saving', 'finance', 'alert', 'account', 'withdraw']
    )
    title = serializers.CharField()
    body = serializers.CharField()
    date_label = serializers.CharField()
    is_read = serializers.BooleanField()
    created_at = serializers.DateTimeField()


class MobileNotificationsListResponseDocSerializer(serializers.Serializer):
    unread_count = serializers.IntegerField()
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = NotificationItemDocSerializer(many=True)


class MobileNotificationsReadAllResponseDocSerializer(serializers.Serializer):
    updated = serializers.IntegerField()
    unread_count = serializers.IntegerField()


class AdminSendNotificationRequestDocSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=120)
    body = serializers.CharField(max_length=500)
    member_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, max_length=1000
    )
    all = serializers.BooleanField(required=False, default=False)
    confirm = serializers.BooleanField(required=False, default=False)


class AdminSendNotificationResponseDocSerializer(serializers.Serializer):
    batch_id = serializers.UUIDField()
    category = serializers.ChoiceField(choices=['alert'])
    title = serializers.CharField()
    body = serializers.CharField()
    recipient_count = serializers.IntegerField()
    created_at = serializers.DateTimeField()


class AdminSentByDocSerializer(serializers.Serializer):
    id = serializers.IntegerField(allow_null=True)
    name = serializers.CharField()
    email = serializers.EmailField(allow_null=True)


class AdminSentBatchDocSerializer(serializers.Serializer):
    batch_id = serializers.UUIDField()
    category = serializers.CharField()
    title = serializers.CharField()
    body = serializers.CharField()
    sent_by = AdminSentByDocSerializer()
    recipient_count = serializers.IntegerField()
    created_at = serializers.DateTimeField()


class AdminSentNotificationsListResponseDocSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = AdminSentBatchDocSerializer(many=True)


# ---------------------------------------------------------------------------
# Targets (Stage 4)
# ---------------------------------------------------------------------------

class TargetItemDocSerializer(serializers.Serializer):
    id = serializers.CharField()
    name = serializers.CharField()
    saved_amount = serializers.IntegerField()
    target_amount = serializers.IntegerField()
    category = serializers.CharField()
    target_date = serializers.DateField(allow_null=True)
    is_priority = serializers.BooleanField()
    is_draft = serializers.BooleanField()
    status_caption = serializers.CharField()
    is_completed = serializers.BooleanField()
    is_underfunded = serializers.BooleanField()
    progress = serializers.FloatField()


class MobileTargetsListResponseDocSerializer(serializers.Serializer):
    unread_notifications = serializers.IntegerField()
    available_balance = serializers.IntegerField()
    total_earmarked = serializers.IntegerField()
    targets = TargetItemDocSerializer(many=True)
    drafts = TargetItemDocSerializer(many=True)


class MobileTargetCreateRequestDocSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    target_amount = serializers.IntegerField(min_value=1)
    category = serializers.CharField(required=False, default='general')
    target_date = serializers.DateField(required=False, allow_null=True)
    is_priority = serializers.BooleanField(required=False, default=False)
    is_draft = serializers.BooleanField(required=False, default=False)


class MobileTargetUpdateRequestDocSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120, required=False)
    target_amount = serializers.IntegerField(min_value=1, required=False)
    category = serializers.CharField(required=False)
    target_date = serializers.DateField(required=False, allow_null=True)
    is_priority = serializers.BooleanField(required=False)
    is_draft = serializers.BooleanField(required=False)


class MobileTargetArchiveResponseDocSerializer(serializers.Serializer):
    id = serializers.CharField()
    action = serializers.ChoiceField(choices=['archived'])
    is_archived = serializers.BooleanField()


class MobileTargetContributeRequestDocSerializer(serializers.Serializer):
    amount = serializers.IntegerField(min_value=1)
    note = serializers.CharField(required=False, allow_blank=True, max_length=255)


class TargetContributionDocSerializer(serializers.Serializer):
    id = serializers.CharField()
    target_id = serializers.CharField()
    amount = serializers.IntegerField()
    note = serializers.CharField(allow_blank=True)
    created_at = serializers.DateTimeField()


class MobileTargetContributeResponseDocSerializer(serializers.Serializer):
    contribution = TargetContributionDocSerializer()
    target = TargetItemDocSerializer()
    available_to_earmark = serializers.IntegerField()


# ---------------------------------------------------------------------------
# Messaging (Stage 5)
# ---------------------------------------------------------------------------

class MemberChatMessageDocSerializer(serializers.Serializer):
    id = serializers.CharField()
    text = serializers.CharField()
    is_from_me = serializers.BooleanField()
    is_read = serializers.BooleanField()
    date_label = serializers.CharField()
    created_at = serializers.DateTimeField()


class MobileMessagesListResponseDocSerializer(serializers.Serializer):
    unread_notifications = serializers.IntegerField()
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    messages = MemberChatMessageDocSerializer(many=True)


class MessageTextRequestDocSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=2000)


class AdminConversationSummaryDocSerializer(serializers.Serializer):
    member_id = serializers.IntegerField()
    membership_id = serializers.CharField()
    member_name = serializers.CharField()
    unread_count = serializers.IntegerField()
    last_message_preview = serializers.CharField()
    last_message_sender = serializers.ChoiceField(choices=['member', 'admin'])
    last_message_at = serializers.DateTimeField()


class AdminConversationsListResponseDocSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = AdminConversationSummaryDocSerializer(many=True)


class AdminChatMessageDocSerializer(serializers.Serializer):
    id = serializers.CharField()
    text = serializers.CharField()
    sender_role = serializers.ChoiceField(choices=['member', 'admin'])
    sender_id = serializers.IntegerField(allow_null=True)
    sender_name = serializers.CharField()
    is_read = serializers.BooleanField()
    date_label = serializers.CharField()
    created_at = serializers.DateTimeField()


class AdminConversationThreadResponseDocSerializer(serializers.Serializer):
    member_id = serializers.IntegerField()
    membership_id = serializers.CharField()
    member_name = serializers.CharField()
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    messages = AdminChatMessageDocSerializer(many=True)
