from django.contrib import admin

from .models import Notification


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('id', 'member', 'category', 'title', 'is_read', 'created_by', 'created_at')
    list_filter = ('category', 'is_read')
    search_fields = ('title', 'body', 'member__membership_id')
    readonly_fields = ('created_at', 'read_at', 'batch_id')
