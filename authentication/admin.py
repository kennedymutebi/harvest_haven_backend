from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.utils.html import format_html
from .models import (
    AdminCodeAuditLog,
    MemberProfile,
    OTPToken,
    PasswordResetRequest,
    PendingApproval,
    User,
)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = [
        'email', 'username', 'first_name', 'last_name',
        'role', 'verification_status', 'approval_status', 'is_staff', 'date_joined'
    ]
    list_filter = ['role', 'is_staff', 'is_superuser', 'is_active', 'is_admin_approved']
    search_fields = ['email', 'username', 'first_name', 'last_name']
    ordering = ['-date_joined']

    fieldsets = (
        (None, {'fields': ('email', 'username', 'password')}),
        ('Personal info', {'fields': ('first_name', 'last_name', 'phone_number')}),
        ('Verification', {'fields': ('role', 'is_admin_approved')}),
        ('Permissions', {
            'fields': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')
        }),
        ('Important dates', {'fields': ('last_login', 'date_joined')}),
    )

    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('email', 'username', 'password1', 'password2'),
        }),
    )

    def verification_status(self, obj):
        # If you no longer have email verification, use only admin approval
        if obj.is_admin_approved:
            return format_html('<span style="color: green;">✓ Approved</span>')
        return format_html('<span style="color: orange;">⏳ Pending</span>')
    verification_status.short_description = 'Verification Status'

    def approval_status(self, obj):
        if obj.is_admin_approved:
            return format_html('<span style="color: green;">✓ Approved</span>')
        return format_html('<span style="color: orange;">⏳ Pending</span>')
    approval_status.short_description = 'Approval Status'


@admin.register(MemberProfile)
class MemberProfileAdmin(admin.ModelAdmin):
    list_display = ['membership_id', 'user', 'place_of_residence', 'is_active_member', 'date_joined']
    list_filter = ['is_active_member', 'date_joined']
    search_fields = ['membership_id', 'user__email', 'user__first_name', 'user__last_name']
    readonly_fields = ['membership_id', 'date_joined', 'created_at', 'updated_at']
    ordering = ['-created_at']


@admin.register(OTPToken)
class OTPTokenAdmin(admin.ModelAdmin):
    list_display = ['user', 'purpose', 'otp_type', 'created_at', 'expires_at', 'attempts', 'is_used', 'status']
    list_filter = ['purpose', 'otp_type', 'is_used', 'created_at']
    search_fields = ['user__email', 'user__username']
    readonly_fields = ['otp', 'created_at', 'expires_at']
    ordering = ['-created_at']

    def status(self, obj):
        if obj.is_used:
            return format_html('<span style="color: gray;">Used</span>')
        elif obj.is_valid():
            return format_html('<span style="color: green;">Valid</span>')
        return format_html('<span style="color: red;">Expired/Max Attempts</span>')
    status.short_description = 'Status'


@admin.register(PendingApproval)
class PendingApprovalAdmin(admin.ModelAdmin):
    list_display = ['user', 'status', 'created_at', 'reviewed_at', 'reviewed_by']
    list_filter = ['status', 'created_at', 'reviewed_at']
    search_fields = ['user__email', 'user__first_name', 'user__last_name']
    readonly_fields = ['approval_token', 'created_at', 'reviewed_at']
    ordering = ['-created_at']
    actions = ['approve_selected', 'reject_selected']

    fieldsets = (
        ('User Information', {
            'fields': ('user', 'status')
        }),
        ('Review Information', {
            'fields': ('reviewed_at', 'reviewed_by', 'rejection_reason')
        }),
        ('System Information', {
            'fields': ('approval_token', 'created_at')
        }),
    )

    @admin.action(description='Approve selected pending registrations')
    def approve_selected(self, request, queryset):
        from django.db import transaction
        from auth_domain.use_cases import DomainError, ProcessApprovalUseCase
        from .infrastructure import DjangoApprovalRepository, to_user_auth_record
        from .utils import send_approval_status_email

        actor = to_user_auth_record(request.user)
        approved_count = 0
        for approval in queryset.filter(status='pending').select_related('user'):
            try:
                with transaction.atomic():
                    ProcessApprovalUseCase(DjangoApprovalRepository()).execute(
                        actor=actor,
                        token=approval.approval_token,
                        action='approve',
                    )
                approved_count += 1
                try:
                    send_approval_status_email(approval.user, approved=True)
                except Exception:
                    pass
            except DomainError:
                continue
        self.message_user(request, f'{approved_count} user(s) approved.')

    @admin.action(description='Reject selected pending registrations')
    def reject_selected(self, request, queryset):
        from django.db import transaction
        from auth_domain.use_cases import DomainError, ProcessApprovalUseCase
        from .infrastructure import DjangoApprovalRepository, to_user_auth_record
        from .utils import send_approval_status_email

        actor = to_user_auth_record(request.user)
        rejected_count = 0
        for approval in queryset.filter(status='pending').select_related('user'):
            try:
                with transaction.atomic():
                    result = ProcessApprovalUseCase(DjangoApprovalRepository()).execute(
                        actor=actor,
                        token=approval.approval_token,
                        action='reject',
                    )
                rejected_count += 1
                try:
                    send_approval_status_email(
                        approval.user,
                        approved=False,
                        reason=result.rejection_reason,
                    )
                except Exception:
                    pass
            except DomainError:
                continue
        self.message_user(request, f'{rejected_count} user(s) rejected.')


@admin.register(AdminCodeAuditLog)
class AdminCodeAuditLogAdmin(admin.ModelAdmin):
    list_display = ['member', 'purpose', 'issued_by', 'issued_at', 'expires_at']
    list_filter = ['purpose', 'issued_at']
    search_fields = ['member__membership_id', 'issued_by__email', 'issued_by__username']
    readonly_fields = ['member', 'purpose', 'issued_by', 'issued_at', 'expires_at']
    ordering = ['-issued_at', '-id']

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PasswordResetRequest)
class PasswordResetRequestAdmin(admin.ModelAdmin):
    list_display = ['member', 'status', 'requested_at', 'closed_at', 'closed_by']
    list_filter = ['status', 'requested_at']
    search_fields = ['member__membership_id', 'member__user__first_name', 'member__user__last_name']
    readonly_fields = ['member', 'requested_at', 'closed_at', 'closed_by']
    ordering = ['-requested_at', '-id']
