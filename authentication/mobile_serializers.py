"""DRF serializers for Stage 1 mobile auth & profile endpoints."""

from rest_framework import serializers


class MobileActivateMemberSerializer(serializers.Serializer):
    user_id = serializers.CharField(required=True, max_length=32)
    username = serializers.CharField(required=True, max_length=150)
    code = serializers.CharField(required=True, max_length=12)
    password = serializers.CharField(required=True, write_only=True)


class MobileLoginSerializer(serializers.Serializer):
    username = serializers.CharField(required=True, max_length=150)
    password = serializers.CharField(required=True, write_only=True)


class MobileTokenRefreshSerializer(serializers.Serializer):
    refresh = serializers.CharField(required=True)


class MobileLogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField(required=False, allow_blank=True)
    refresh_token = serializers.CharField(required=False, allow_blank=True)


class MobileForgotPasswordSerializer(serializers.Serializer):
    user_id = serializers.CharField(required=True, max_length=32)
    email = serializers.EmailField(required=False, allow_blank=True)


class MobileVerifyCodeSerializer(serializers.Serializer):
    user_id = serializers.CharField(required=True, max_length=32)
    code = serializers.CharField(required=True, max_length=12)


class MobileResetPasswordSerializer(serializers.Serializer):
    reset_token = serializers.CharField(required=True, max_length=64)
    password = serializers.CharField(required=True, write_only=True)


class MobileChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(required=True, write_only=True)
    new_password = serializers.CharField(required=True, write_only=True)
    confirm_password = serializers.CharField(required=False, write_only=True)

    def validate(self, attrs):
        confirm = attrs.get('confirm_password')
        if confirm is not None and attrs['new_password'] != confirm:
            raise serializers.ValidationError({'confirm_password': 'Passwords do not match.'})
        return attrs


class MobileProfileUpdateSerializer(serializers.Serializer):
    avatar_id = serializers.CharField(required=False, max_length=32)
    avatar_url = serializers.CharField(required=False, max_length=32, allow_null=True)
    language = serializers.CharField(required=False, max_length=20)
