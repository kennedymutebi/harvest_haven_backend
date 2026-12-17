"""Thin DRF APIViews for Stage 1 mobile member auth & profile endpoints.

All business rules live in `auth_domain`; these views only validate request
payloads, wrap transactions, invoke use cases via Django adapters, and map
domain results/errors to HTTP responses matching the Flutter contract.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.db import transaction
from django.http import Http404
from drf_spectacular.utils import OpenApiExample, extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from auth_domain.entities import MemberProfileRecord, MobileAuthResult
from auth_domain.policies import can_member_login
from auth_domain.use_cases import (
    ActivateMemberUseCase,
    ActivationError,
    ChangeMemberPasswordUseCase,
    ConfirmPasswordResetUseCase,
    GetMemberProfileUseCase,
    InvalidCredentialsError,
    InvalidOtpError,
    InvalidProfileUpdateError,
    InvalidRefreshTokenError,
    InvalidResetTokenError,
    LogoutUserUseCase,
    MemberLoginUseCase,
    MemberNotFoundError,
    RateLimitExceededError,
    RequestPasswordResetUseCase,
    UpdateMemberProfileUseCase,
    VerifyResetOtpUseCase,
    WeakPasswordError,
)
from authentication.avatar_upload import (
    InvalidAvatarUploadError,
    process_avatar_upload,
)
from authentication.infrastructure import (
    CacheLoginFailureThrottle,
    DjangoMemberAuthRepository,
    DjangoOtpResetRepository,
    SimpleJwtBlacklistRepository,
    SimpleJwtTokenIssuer,
)
from authentication.mobile_serializers import (
    MobileActivateMemberSerializer,
    MobileChangePasswordSerializer,
    MobileForgotPasswordSerializer,
    MobileLoginSerializer,
    MobileLogoutSerializer,
    MobileProfileUpdateSerializer,
    MobileResetPasswordSerializer,
    MobileTokenRefreshSerializer,
    MobileVerifyCodeSerializer,
)
from authentication.permissions import IsMemberRole
from harvest_haven.schema_serializers import (
    DetailErrorDocSerializer,
    MessageResponseDocSerializer,
    MobileAuthResponseDocSerializer,
    MobileProfilePhotoUploadDocSerializer,
    MobileProfileResponseDocSerializer,
    MobileTokenRefreshResponseDocSerializer,
    MobileVerifyCodeResponseDocSerializer,
)
from notifications.infrastructure import safe_notify_password_changed

logger = logging.getLogger(__name__)


def _client_ip(request) -> str:
    """Resolve client IP consistently with DRF throttling."""
    return ScopedRateThrottle().get_ident(request) or request.META.get('REMOTE_ADDR', 'unknown')


def _format_auth_response(result: MobileAuthResult) -> dict:
    return {
        'token': result.tokens.access,
        'access': result.tokens.access,
        'refresh': result.tokens.refresh,
        'user': {
            'id': str(result.user.user_id),
            'membership_id': result.user.membership_id,
            'username': result.user.username,
            'full_name': result.user.full_name,
            'role': 'member',
        },
    }


def _format_profile_response(profile: MemberProfileRecord, request=None) -> dict:
    avatar_url = profile.avatar_url
    if avatar_url and request is not None and not avatar_url.startswith(('http://', 'https://')):
        avatar_url = request.build_absolute_uri(avatar_url)
    return {
        'customer_id': profile.membership_id,
        'full_name': profile.full_name,
        'username': profile.username,
        'email': profile.email,
        'phone_number': profile.phone_number,
        'avatar_id': profile.avatar_id,
        'avatar_url': avatar_url,
        'language': profile.language,
    }


class MobileAuthAPIView(APIView):
    """Base view enforcing the MOBILE_AUTH_ENABLED kill switch on all /api/mobile/ routes."""

    def initial(self, request, *args, **kwargs):
        if not getattr(settings, 'MOBILE_AUTH_ENABLED', False):
            raise Http404()
        super().initial(request, *args, **kwargs)


class MobileRegisterView(MobileAuthAPIView):
    """POST /api/mobile/auth/register/ — complete atomic member activation with admin-issued code."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'mobile_verify_ip'

    @extend_schema(
        tags=['Mobile Auth'],
        summary='Activate a pre-registered member account',
        request=MobileActivateMemberSerializer,
        responses={201: MobileAuthResponseDocSerializer, 400: DetailErrorDocSerializer},
        examples=[
            OpenApiExample(
                'Activation request',
                value={
                    'user_id': 'MEM001',
                    'username': 'alicenakato',
                    'code': '482910',
                    'password': 'StrongPassword123!',
                },
                request_only=True,
            ),
            OpenApiExample(
                'Activation response',
                value={
                    'token': '<access-jwt>',
                    'access': '<access-jwt>',
                    'refresh': '<refresh-jwt>',
                    'user': {
                        'id': '12',
                        'membership_id': 'MEM001',
                        'username': 'alicenakato',
                        'full_name': 'Alice Nakato',
                        'role': 'member',
                    },
                },
                response_only=True,
                status_codes=['201'],
            ),
        ],
    )
    def post(self, request):
        serializer = MobileActivateMemberSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        error_response = None
        result = None
        try:
            with transaction.atomic():
                try:
                    result = ActivateMemberUseCase(
                        member_repo=DjangoMemberAuthRepository(lock_for_update=True),
                        otp_repo=DjangoOtpResetRepository(lock_for_update=True),
                        token_issuer=SimpleJwtTokenIssuer(),
                    ).execute(
                        user_id=serializer.validated_data['user_id'],
                        username=serializer.validated_data['username'],
                        code=serializer.validated_data['code'],
                        password=serializer.validated_data['password'],
                    )
                except ActivationError as exc:
                    # Caught inside atomic block so failed-attempt counter & 24h
                    # lockout persist rather than rolling back!
                    error_response = Response(
                        {'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST
                    )
                except WeakPasswordError as exc:
                    error_response = Response(
                        {'password': [str(exc)]}, status=status.HTTP_400_BAD_REQUEST
                    )
        except Exception:
            logger.exception("Unexpected error during member activation")
            return Response(
                {'detail': 'Unable to complete activation right now.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        if error_response is not None:
            return error_response
        return Response(_format_auth_response(result), status=status.HTTP_201_CREATED)


class MobileLoginView(MobileAuthAPIView):
    """POST /api/mobile/auth/login/"""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'mobile_login_ip'

    @extend_schema(
        tags=['Mobile Auth'],
        summary='Member mobile login',
        request=MobileLoginSerializer,
        responses={
            200: MobileAuthResponseDocSerializer,
            401: DetailErrorDocSerializer,
            429: DetailErrorDocSerializer,
        },
        examples=[
            OpenApiExample(
                'Login request',
                value={'username': 'alicenakato', 'password': 'StrongPassword123!'},
                request_only=True,
            ),
        ],
    )
    def post(self, request):
        serializer = MobileLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            result = MemberLoginUseCase(
                member_repo=DjangoMemberAuthRepository(),
                token_issuer=SimpleJwtTokenIssuer(),
                login_throttle=CacheLoginFailureThrottle(),
            ).execute(
                username=serializer.validated_data['username'],
                password=serializer.validated_data['password'],
                ip_address=_client_ip(request),
            )
        except RateLimitExceededError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        except InvalidCredentialsError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_401_UNAUTHORIZED)
        except Exception:
            logger.exception("Unexpected error during mobile login")
            return Response(
                {'detail': 'Unable to sign in right now.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(_format_auth_response(result), status=status.HTTP_200_OK)


class MobileTokenRefreshView(MobileAuthAPIView):
    """POST /api/mobile/auth/token/refresh/ — rejects non-member or inactive users."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'mobile_login_ip'

    @extend_schema(
        tags=['Mobile Auth'],
        summary='Rotate member JWT access and refresh tokens',
        request=MobileTokenRefreshSerializer,
        responses={200: MobileTokenRefreshResponseDocSerializer, 401: DetailErrorDocSerializer},
        examples=[
            OpenApiExample(
                'Refresh request',
                value={'refresh': '<refresh-jwt>'},
                request_only=True,
            ),
        ],
    )
    def post(self, request):
        serializer = MobileTokenRefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        raw_refresh = serializer.validated_data['refresh']

        try:
            parsed = RefreshToken(raw_refresh)
            user_id = parsed.get('user_id')
        except TokenError:
            return Response(
                {'detail': 'Token is invalid or expired.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        found = DjangoMemberAuthRepository().get_by_user_id(user_id)
        if found is None or not can_member_login(found[0], found[1]):
            return Response(
                {'detail': 'Token is invalid or expired.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        refresh_serializer = TokenRefreshSerializer(data={'refresh': raw_refresh})
        try:
            refresh_serializer.is_valid(raise_exception=True)
        except TokenError:
            return Response(
                {'detail': 'Token is invalid or expired.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        data = refresh_serializer.validated_data
        return Response(
            {
                'token': data['access'],
                'access': data['access'],
                'refresh': data.get('refresh', raw_refresh),
            },
            status=status.HTTP_200_OK,
        )


class MobileLogoutView(MobileAuthAPIView):
    """POST /api/mobile/auth/logout/"""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Auth'],
        summary='Logout member and blacklist refresh token',
        request=MobileLogoutSerializer,
        responses={200: MessageResponseDocSerializer, 400: DetailErrorDocSerializer},
        examples=[
            OpenApiExample(
                'Logout request',
                value={'refresh': '<refresh-jwt>'},
                request_only=True,
            ),
        ],
    )
    def post(self, request):
        serializer = MobileLogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        raw_refresh = (
            serializer.validated_data.get('refresh')
            or serializer.validated_data.get('refresh_token')
        )
        try:
            LogoutUserUseCase(SimpleJwtBlacklistRepository()).execute(raw_refresh)
        except InvalidRefreshTokenError:
            return Response({'detail': 'Invalid token.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'message': 'Logout successful.'}, status=status.HTTP_200_OK)


class MobileForgotPasswordView(MobileAuthAPIView):
    """POST /api/mobile/auth/forgot-password/ — records an open reset request (no SMS)."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'mobile_otp_ip'

    GENERIC_MSG = "Ask your SACCO admin for a reset code."

    @extend_schema(
        tags=['Mobile Auth'],
        summary='Record a password reset request (no SMS; admin issues code in person)',
        request=MobileForgotPasswordSerializer,
        responses={200: MessageResponseDocSerializer},
        examples=[
            OpenApiExample(
                'Forgot password request',
                value={'user_id': 'MEM001'},
                request_only=True,
            ),
            OpenApiExample(
                'Generic response',
                value={'message': 'Ask your SACCO admin for a reset code.'},
                response_only=True,
                status_codes=['200'],
            ),
        ],
    )
    def post(self, request):
        serializer = MobileForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            with transaction.atomic():
                RequestPasswordResetUseCase(
                    member_repo=DjangoMemberAuthRepository(),
                    otp_repo=DjangoOtpResetRepository(),
                ).execute(user_id=serializer.validated_data['user_id'])
                from realtime.events import emit_admin_unread_updated
                emit_admin_unread_updated()
        except Exception:
            logger.exception("Unexpected error during mobile forgot-password")
            return Response(
                {'detail': 'Unable to process request right now.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response({'message': self.GENERIC_MSG}, status=status.HTTP_200_OK)


class MobileVerifyCodeView(MobileAuthAPIView):
    """POST /api/mobile/auth/verify-code/"""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'mobile_verify_ip'

    @extend_schema(
        tags=['Mobile Auth'],
        summary='Verify admin-issued 6-digit reset code',
        request=MobileVerifyCodeSerializer,
        responses={200: MobileVerifyCodeResponseDocSerializer, 400: DetailErrorDocSerializer},
        examples=[
            OpenApiExample(
                'Verify code request',
                value={'user_id': 'MEM001', 'code': '482910'},
                request_only=True,
            ),
        ],
    )
    def post(self, request):
        serializer = MobileVerifyCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        error_response = None
        reset_token = None
        try:
            with transaction.atomic():
                try:
                    reset_token = VerifyResetOtpUseCase(
                        member_repo=DjangoMemberAuthRepository(),
                        otp_repo=DjangoOtpResetRepository(lock_for_update=True),
                    ).execute(
                        user_id=serializer.validated_data['user_id'],
                        code=serializer.validated_data['code'],
                    )
                except InvalidOtpError as exc:
                    # Commit failed-attempt increment without rolling back!
                    error_response = Response(
                        {'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST
                    )
        except Exception:
            logger.exception("Unexpected error verifying reset code")
            return Response(
                {'detail': 'Unable to verify code right now.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        if error_response is not None:
            return error_response
        return Response({'reset_token': reset_token}, status=status.HTTP_200_OK)


class MobileResetPasswordView(MobileAuthAPIView):
    """POST /api/mobile/auth/reset-password/"""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'mobile_reset_confirm_ip'

    @extend_schema(
        tags=['Mobile Auth'],
        summary='Set a new password using a verified mobile reset token',
        request=MobileResetPasswordSerializer,
        responses={200: MessageResponseDocSerializer, 400: DetailErrorDocSerializer},
        examples=[
            OpenApiExample(
                'Reset password request',
                value={
                    'reset_token': '11111111-2222-3333-4444-555555555555',
                    'password': 'NewStrongPassword123!',
                },
                request_only=True,
            ),
        ],
    )
    def post(self, request):
        serializer = MobileResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            with transaction.atomic():
                ConfirmPasswordResetUseCase(
                    member_repo=DjangoMemberAuthRepository(lock_for_update=True),
                    otp_repo=DjangoOtpResetRepository(lock_for_update=True),
                    token_issuer=SimpleJwtTokenIssuer(),
                ).execute(
                    reset_token=serializer.validated_data['reset_token'],
                    new_password=serializer.validated_data['password'],
                )
        except InvalidResetTokenError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except WeakPasswordError as exc:
            return Response({'password': [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            logger.exception("Unexpected error confirming mobile password reset")
            return Response(
                {'detail': 'Unable to reset password right now.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        try:
            from authentication.models import MemberProfile, PasswordResetToken

            tok = PasswordResetToken.objects.filter(
                token=serializer.validated_data['reset_token']
            ).first()
            if tok is not None:
                profile = MemberProfile.objects.filter(user_id=tok.user_id).first()
                if profile is not None:
                    safe_notify_password_changed(member_profile_id=profile.id)
        except Exception:
            logger.exception("Unexpected error scheduling password-reset notification")

        return Response({'message': 'Password reset successful.'}, status=status.HTTP_200_OK)


class MobileChangePasswordView(MobileAuthAPIView):
    """POST /api/mobile/auth/change-password/"""

    permission_classes = [IsAuthenticated, IsMemberRole]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'mobile_change_password'

    @extend_schema(
        tags=['Mobile Auth'],
        summary='Change password for the authenticated member',
        request=MobileChangePasswordSerializer,
        responses={200: MessageResponseDocSerializer, 400: DetailErrorDocSerializer},
        examples=[
            OpenApiExample(
                'Change password request',
                value={
                    'current_password': 'OldStrongPassword123!',
                    'new_password': 'NewStrongPassword456!',
                },
                request_only=True,
            ),
        ],
    )
    def post(self, request):
        serializer = MobileChangePasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            ChangeMemberPasswordUseCase(DjangoMemberAuthRepository()).execute(
                user_id=request.user.pk,
                current_password=serializer.validated_data['current_password'],
                new_password=serializer.validated_data['new_password'],
            )
        except InvalidCredentialsError as exc:
            return Response({'current_password': [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
        except WeakPasswordError as exc:
            return Response({'new_password': [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
        except MemberNotFoundError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except Exception:
            logger.exception("Unexpected error changing member password")
            return Response(
                {'detail': 'Unable to change password right now.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        try:
            safe_notify_password_changed(member_profile_id=request.user.profile.id)
        except Exception:
            logger.exception("Unexpected error scheduling password-change notification")

        return Response({'message': 'Password changed successfully.'}, status=status.HTTP_200_OK)


class MobileProfileView(MobileAuthAPIView):
    """GET / PATCH /api/mobile/profile/"""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Profile'],
        summary='Get authenticated member profile',
        responses={200: MobileProfileResponseDocSerializer},
        examples=[
            OpenApiExample(
                'Profile response',
                value={
                    'customer_id': 'MEM001',
                    'full_name': 'Alice Nakato',
                    'username': 'alicenakato',
                    'email': None,
                    'phone_number': '+256700123456',
                    'avatar_id': 'preset_green',
                    'avatar_url': None,
                    'language': 'English',
                },
                response_only=True,
                status_codes=['200'],
            ),
        ],
    )
    def get(self, request):
        try:
            profile = GetMemberProfileUseCase(DjangoMemberAuthRepository()).execute(
                user_id=request.user.pk
            )
        except MemberNotFoundError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_404_NOT_FOUND)
        return Response(
            _format_profile_response(profile, request=request),
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=['Mobile Profile'],
        summary='Update member avatar preset and/or language',
        request=MobileProfileUpdateSerializer,
        responses={200: MobileProfileResponseDocSerializer, 400: DetailErrorDocSerializer},
        examples=[
            OpenApiExample(
                'Update profile request',
                value={'avatar_id': 'preset_teal', 'language': 'Luganda'},
                request_only=True,
            ),
        ],
    )
    def patch(self, request):
        uploaded = request.FILES.get('photo') or request.FILES.get('avatar') or request.FILES.get('file')
        if uploaded is not None:
            return _handle_profile_photo_upload(request, uploaded)

        serializer = MobileProfileUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        avatar_id = serializer.validated_data.get('avatar_id')
        if avatar_id is None and 'avatar_url' in serializer.validated_data:
            avatar_id = serializer.validated_data.get('avatar_url')
        language = serializer.validated_data.get('language')

        try:
            profile = UpdateMemberProfileUseCase(DjangoMemberAuthRepository()).execute(
                user_id=request.user.pk,
                avatar_id=avatar_id,
                language=language,
            )
        except InvalidProfileUpdateError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except MemberNotFoundError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except Exception:
            logger.exception("Unexpected error updating member profile")
            return Response(
                {'detail': 'Unable to update profile right now.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(
            _format_profile_response(profile, request=request),
            status=status.HTTP_200_OK,
        )


def _handle_profile_photo_upload(request, uploaded_file) -> Response:
    try:
        filename, content_file = process_avatar_upload(uploaded_file)
    except InvalidAvatarUploadError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    try:
        profile = DjangoMemberAuthRepository().update_profile_photo(
            request.user.pk,
            filename=filename,
            content_file=content_file,
        )
    except Exception:
        logger.exception("Unexpected error saving member profile photo")
        return Response(
            {'detail': 'Unable to save profile photo right now.'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    return Response(
        _format_profile_response(profile, request=request),
        status=status.HTTP_200_OK,
    )


class MobileProfilePhotoView(MobileAuthAPIView):
    """POST /api/mobile/profile/photo/ — multipart profile photo upload."""

    permission_classes = [IsAuthenticated, IsMemberRole]
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        tags=['Mobile Profile'],
        summary='Upload member profile photo (multipart/form-data)',
        request={'multipart/form-data': MobileProfilePhotoUploadDocSerializer},
        responses={200: MobileProfileResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def post(self, request):
        uploaded = (
            request.FILES.get('photo')
            or request.FILES.get('avatar')
            or request.FILES.get('file')
        )
        return _handle_profile_photo_upload(request, uploaded)
