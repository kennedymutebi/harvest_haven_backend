from django.db import models
from django.utils import timezone


class SavingsTarget(models.Model):
    """Virtual earmark goal owned by a SACCO member (never touches real ledger balances)."""

    CATEGORY_CHOICES = [
        ('emergency', 'Emergency'),
        ('education', 'Education'),
        ('bills_and_debt', 'Bills & Debt'),
        ('general', 'General'),
    ]

    member = models.ForeignKey(
        'authentication.MemberProfile',
        on_delete=models.CASCADE,
        related_name='savings_targets',
    )
    name = models.CharField(max_length=100)
    target_amount = models.PositiveBigIntegerField(default=0)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='general')
    target_date = models.DateField(null=True, blank=True)
    is_priority = models.BooleanField(default=False)
    is_draft = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True)
    reached_notified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'savings_targets'
        ordering = ['-is_priority', 'created_at', 'id']
        indexes = [
            models.Index(
                fields=['member', 'is_archived', 'is_draft'],
                name='tgt_member_arch_draft_idx',
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.member_id})"


class TargetContribution(models.Model):
    """Virtual earmark allocation towards a SavingsTarget (never creates SavingsEntry/Withdrawal)."""

    target = models.ForeignKey(
        SavingsTarget,
        on_delete=models.CASCADE,
        related_name='contributions',
    )
    amount = models.PositiveBigIntegerField()
    note = models.CharField(max_length=255, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'target_contributions'
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(
                fields=['target', 'created_at'],
                name='tgt_contrib_target_idx',
            ),
        ]

    def __str__(self):
        return f"UGX {self.amount:,} -> target #{self.target_id}"
