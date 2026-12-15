"""DRF permission adapters delegating authorization rules to auth_domain.policies."""

from rest_framework.permissions import BasePermission

from auth_domain.policies import can_access_admin, can_access_member
from authentication.infrastructure import to_user_auth_record


class IsAdminRole(BasePermission):
    """Allow access only to active users with admin role, is_staff, or is_superuser."""

    message = "Administrator access is required."

    def has_permission(self, request, view):
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        return can_access_admin(to_user_auth_record(user))


class IsMemberRole(BasePermission):
    """Allow access only to active member accounts linked to a MemberProfile."""

    message = "Member access is required."

    def has_permission(self, request, view):
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        return can_access_member(to_user_auth_record(user))
