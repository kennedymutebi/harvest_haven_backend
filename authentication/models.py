from django.contrib.auth.models import AbstractUser
from django.db import models
from django.core.validators import RegexValidator
from django.utils import timezone
from datetime import timedelta
import random
import string
import uuid


class User(AbstractUser):
    """Custom User model for Harvest Haven Sacco"""

    class Role(models.TextChoices):
        ADMIN = 'admin', 'Admin'
        MEMBER = 'member', 'Member'

    role = models.CharField(
        max_length=16,
        choices=Role.choices,
        default=Role.MEMBER,
        db_index=True,
    )

    # ✅ FIXED: Email is unique but nullable (for members who don't login)
    email = models.EmailField(unique=True, blank=True, null=True)
    
    phone_number = models.CharField(
        max_length=15,
        validators=[
            RegexValidator(
                regex=r'^\+?1?\d{9,15}$',
                message="Phone number must be entered in the format: '+256700123456'. Up to 15 digits allowed."
            )
        ],
        unique=True,  # still unique when provided
        blank=True,
        null=True  # ✅ Optional now — members can be registered without a phone number
    )
    
    # Only admin approval is needed now
    is_admin_approved = models.BooleanField(default=False)
    
    # ✅ FIXED: Use phone_number for authentication for members, email for admins
    USERNAME_FIELD = 'username'  # Keep username as login field
    REQUIRED_FIELDS = ['first_name', 'last_name']  # Remove email from required
    
    class Meta:
        db_table = 'users'
        verbose_name = 'User'
        verbose_name_plural = 'Users'
    
    def __str__(self):
        return self.email or self.username or self.phone_number
    
    def is_admin(self):
        """Check if user has administrator privileges via explicit role or staff flags."""
        return self.role == self.Role.ADMIN or self.is_staff or self.is_superuser

    def can_login(self):
        """Check if user can login based on explicit role (never email-is-None)."""
        if self.is_admin():
            return self.is_admin_approved and self.is_active and self.has_usable_password()
        return self.is_member() and self.is_active and self.has_usable_password()

    def is_member(self):
        """Check if user is a SACCO member using the explicit role field."""
        return self.role == self.Role.MEMBER


class Collector(models.Model):
    """A person who collects savings from members in the field.
    Created and managed by an admin. Collectors do not log in —
    this is just a name + phone number the admin uses to organize members."""

    name = models.CharField(max_length=150)
    phone_number = models.CharField(
        max_length=15,
        validators=[
            RegexValidator(
                regex=r'^\+?1?\d{9,15}$',
                message="Phone number must be entered in the format: '+256700123456'. Up to 15 digits allowed."
            )
        ],
        blank=True,
        null=True
    )
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='collectors_created'
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'collectors'
        ordering = ['name']

    def __str__(self):
        return self.name


class MemberProfile(models.Model):
    """Extended profile information for members"""
    
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    membership_id = models.CharField(max_length=10, unique=True, editable=False)
    place_of_residence = models.CharField(max_length=100, blank=True, null=True)  # ✅ Optional now
    date_joined = models.DateField(auto_now_add=True)
    profile_picture = models.ImageField(upload_to='profile_pictures/', blank=True, null=True)
    is_active_member = models.BooleanField(default=True)

    # Tracks which admin account created this record (audit trail only).
    registered_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='registered_members'
    )

    # The Collector this member is attached to — chosen from a dropdown
    # by the admin when creating the member. Determines whose "people"
    # this member counts toward in daily/monthly savings summaries.
    collector = models.ForeignKey(
        Collector,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='members'
    )
    
    # Additional fields
    date_of_birth = models.DateField(blank=True, null=True)
    national_id = models.CharField(max_length=20, blank=True, null=True)
    emergency_contact_name = models.CharField(max_length=100, blank=True, null=True)
    emergency_contact_phone = models.CharField(max_length=15, blank=True, null=True)

    # Mobile app preferences & activation state
    avatar_id = models.CharField(max_length=32, default='preset_green')
    preferred_language = models.CharField(max_length=20, default='English')
    mobile_activated_at = models.DateTimeField(null=True, blank=True)
    activation_failed_attempts = models.PositiveIntegerField(default=0)
    activation_failed_window_start = models.DateTimeField(null=True, blank=True)
    activation_locked_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'member_profiles'
        verbose_name = 'Member Profile'
        verbose_name_plural = 'Member Profiles'
        ordering = ['-created_at']
    
    def __str__(self):
        return f"{self.user.get_full_name()} - {self.membership_id}"
    
    def save(self, *args, **kwargs):
        if not self.membership_id:
            # Generate membership ID
            last_member = MemberProfile.objects.all().order_by('id').last()
            if last_member:
                last_id = int(last_member.membership_id[3:])
                new_id = last_id + 1
            else:
                new_id = 1
            self.membership_id = f'MEM{new_id:03d}'
        super().save(*args, **kwargs)


class OTPToken(models.Model):
    """OTP for login, mobile activation, or password reset verification"""
    
    OTP_TYPE_CHOICES = [
        ('email', 'Email'),
        ('sms', 'SMS'),
        ('admin_issued', 'Admin Issued'),
    ]

    PURPOSE_CHOICES = [
        ('login', 'Login'),
        ('password_reset', 'Password Reset'),
        ('activation', 'Activation'),
    ]
    
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='otp_tokens')
    otp = models.CharField(max_length=128)
    otp_type = models.CharField(max_length=16, choices=OTP_TYPE_CHOICES, default='admin_issued')
    purpose = models.CharField(max_length=20, choices=PURPOSE_CHOICES, default='password_reset', db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    is_used = models.BooleanField(default=False)
    attempts = models.IntegerField(default=0)
    max_attempts = models.IntegerField(default=5)
    
    class Meta:
        db_table = 'otp_tokens'
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['user', 'purpose', 'is_used', 'expires_at'],
                name='otp_user_purp_used_exp_idx',
            ),
        ]
    
    def __str__(self):
        return f"OTP({self.purpose}) for user #{self.user_id}"
    
    def is_valid(self):
        """Check if OTP is still valid"""
        return (not self.is_used and 
                timezone.now() < self.expires_at and 
                self.attempts < self.max_attempts)
    
    @staticmethod
    def generate_otp():
        """Generate a cryptographically secure 6-digit OTP via secrets."""
        from django.conf import settings
        from auth_domain.policies import generate_otp_code

        otp_length = getattr(settings, 'OTP_LENGTH', 6)
        return generate_otp_code(otp_length)
    
    def save(self, *args, **kwargs):
        if not self.otp:
            self.otp = self.generate_otp()
        if not self.expires_at:
            from django.conf import settings
            expiry_minutes = getattr(settings, 'OTP_EXPIRY_MINUTES', 10)
            self.expires_at = timezone.now() + timedelta(minutes=expiry_minutes)
        super().save(*args, **kwargs)


class PendingApproval(models.Model):
    """Track pending user approvals"""
    
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ]
    
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='approval_request')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    approval_token = models.CharField(max_length=100, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.EmailField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, null=True)
    
    class Meta:
        db_table = 'pending_approvals'
        ordering = ['-created_at']
    
    def __str__(self):
        return f"{self.user.email} - {self.status}"
    
    @staticmethod
    def generate_approval_token():
        """Generate a cryptographically secure approval token."""
        from auth_domain.policies import generate_approval_token
        return generate_approval_token()
    
    def save(self, *args, **kwargs):
        if not self.approval_token:
            self.approval_token = self.generate_approval_token()
        super().save(*args, **kwargs)


class PasswordResetToken(models.Model):
    """Single-use password reset token, strictly scoped by channel."""

    CHANNEL_CHOICES = [
        ('admin_email', 'Admin Email'),
        ('mobile_sms', 'Mobile SMS'),
    ]

    user       = models.ForeignKey(User, on_delete=models.CASCADE, related_name='reset_tokens')
    token      = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    channel    = models.CharField(max_length=16, choices=CHANNEL_CHOICES, default='admin_email', db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    is_used    = models.BooleanField(default=False)

    class Meta:
        db_table = 'password_reset_tokens'
        ordering = ['-created_at']

    def is_valid(self):
        return not self.is_used and timezone.now() < self.created_at + timedelta(minutes=30)

    def __str__(self):
        return f"ResetToken({self.user.email})"


class AdminCodeAuditLog(models.Model):
    """Append-only audit record for every admin-issued activation or reset code.

    NEVER stores the issued code itself (neither plain nor hashed).
    """

    PURPOSE_CHOICES = [
        ('activation', 'Activation'),
        ('password_reset', 'Password Reset'),
    ]

    member = models.ForeignKey(
        MemberProfile,
        on_delete=models.CASCADE,
        related_name='code_audit_logs',
    )
    purpose = models.CharField(max_length=20, choices=PURPOSE_CHOICES)
    issued_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_code_audit_logs',
    )
    issued_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = 'admin_code_audit_logs'
        ordering = ['-issued_at', '-id']
        indexes = [
            models.Index(
                fields=['member', 'issued_at'],
                name='code_audit_member_time_idx',
            ),
        ]

    def __str__(self):
        return f"CodeAudit({self.purpose}) for {self.member.membership_id}"


class PasswordResetRequest(models.Model):
    """Member-initiated request asking a SACCO admin for an in-person reset code."""

    STATUS_CHOICES = [
        ('open', 'Open'),
        ('closed', 'Closed'),
    ]

    member = models.ForeignKey(
        MemberProfile,
        on_delete=models.CASCADE,
        related_name='reset_requests',
    )
    status = models.CharField(
        max_length=16, choices=STATUS_CHOICES, default='open', db_index=True
    )
    requested_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='closed_reset_requests',
    )

    class Meta:
        db_table = 'password_reset_requests'
        ordering = ['-requested_at', '-id']
        indexes = [
            models.Index(
                fields=['member', 'status'],
                name='reset_req_member_status_idx',
            ),
        ]

    def __str__(self):
        return f"ResetRequest({self.member.membership_id}, {self.status})"