from django.conf import settings
from django.db import models
from django.utils import timezone


class ChatMessage(models.Model):
    """Single message in a member's 1-to-1 support thread with SACCO admins."""

    SENDER_ROLE_CHOICES = [
        ('member', 'Member'),
        ('admin', 'Admin'),
    ]

    member = models.ForeignKey(
        'authentication.MemberProfile',
        on_delete=models.CASCADE,
        related_name='chat_messages',
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sent_chat_messages',
    )
    sender_role = models.CharField(max_length=10, choices=SENDER_ROLE_CHOICES)
    text = models.TextField(max_length=2000)
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'chat_messages'
        ordering = ['created_at', 'id']
        indexes = [
            models.Index(
                fields=['member', 'created_at', 'id'],
                name='msg_member_created_idx',
            ),
            models.Index(
                fields=['member', 'sender_role', 'is_read'],
                name='msg_member_role_read_idx',
            ),
            models.Index(
                fields=['member', 'sender_role', 'created_at'],
                name='msg_member_role_rate_idx',
            ),
        ]

    def __str__(self):
        return f"[{self.sender_role}] member #{self.member_id}: {self.text[:40]}"
