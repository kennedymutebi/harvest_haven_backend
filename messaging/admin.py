from django.contrib import admin

from .models import ChatMessage


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ('id', 'member', 'sender_role', 'sender', 'is_read', 'created_at')
    list_filter = ('sender_role', 'is_read')
    search_fields = ('text', 'member__membership_id')
    readonly_fields = ('created_at', 'read_at')
