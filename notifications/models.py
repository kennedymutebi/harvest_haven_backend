from django.conf import settings
from django.db import models
from django.utils import timezone


class Notification(models.Model):
    """Member-scoped in-app notification (auto-generated or admin-sent alert)."""

    CATEGORY_CHOICES = [
        ('saving', 'Saving'),
        ('finance', 'Finance'),
        ('alert', 'Alert'),
        ('account', 'Account'),
        ('withdraw', 'Withdraw'),
    ]

    member = models.ForeignKey(
        'authentication.MemberProfile',
        on_delete=models.CASCADE,
        related_name='notifications',
    )
    category = models.CharField(max_length=16, choices=CATEGORY_CHOICES, default='alert')
    title = models.CharField(max_length=120)
    body = models.CharField(max_length=500)
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sent_notifications',
    )
    batch_id = models.UUIDField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'notifications'
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['member', 'is_read'], name='notif_member_unread_idx'),
            models.Index(fields=['member', 'created_at'], name='notif_member_created_idx'),
            models.Index(fields=['created_by', 'created_at'], name='notif_sender_created_idx'),
        ]

    def __str__(self):
        return f"[{self.category}] {self.title} -> member #{self.member_id}"
