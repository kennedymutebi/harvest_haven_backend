from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.pagination import PageNumberPagination
from django.db.models import Q
from django.db import transaction
from django.conf import settings
from django.core.cache import cache
from django.http import Http404
from drf_spectacular.utils import OpenApiExample, extend_schema
from authentication.models import MemberProfile
from authentication.permissions import IsAdminRole
from harvest_haven.schema_serializers import (
    AdminActivationCodeResponseDocSerializer,
    AdminResetCodeResponseDocSerializer,
    DetailErrorDocSerializer,
    OpenResetRequestListResponseDocSerializer,
)
from .serializers import (
    MemberListSerializer, MemberDetailSerializer,
    CreateMemberSerializer, UpdateMemberSerializer
)
import logging

logger = logging.getLogger(__name__)


class MemberPagination(PageNumberPagination):
    """
    Was returning ALL members (224KB+ payload, ~35s) on every request.
    Default 50/page, frontend can request more with ?page_size=, capped
    at 200 so nobody can accidentally re-introduce the original problem.
    """
    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 200


class MemberViewSet(viewsets.ModelViewSet):
    """API for managing members"""

    permission_classes = [IsAuthenticated, IsAdminRole]
    queryset = MemberProfile.objects.select_related('user').all()
    pagination_class = MemberPagination

    def initial(self, request, *args, **kwargs):
        if (
            self.action in ('issue_activation_code', 'issue_reset_code', 'reset_requests')
            and not getattr(settings, 'MOBILE_AUTH_ENABLED', False)
        ):
            raise Http404()
        super().initial(request, *args, **kwargs)

    def get_serializer_class(self):
        if self.action == 'list':
            return MemberListSerializer
        elif self.action == 'create':
            return CreateMemberSerializer
        elif self.action in ['update', 'partial_update']:
            return UpdateMemberSerializer
        return MemberDetailSerializer

    def list(self, request, *args, **kwargs):
        """GET /api/members/

        By default, only returns the members that the logged-in collector
        personally registered — each collector sees just "their people".
        Pass ?all=true (staff/superusers only) to see everyone.

        Paginated: 50 per page by default (?page=, ?page_size=).
        Short Redis cache per user+filters+page so repeat loads are instant.
        """
        try:
            collector_id = request.query_params.get('collector', '')
            search = request.query_params.get('search', '')
            page = request.query_params.get('page', '1')
            page_size = request.query_params.get('page_size', '')

            cache_key = (
                f"members_list_{request.user.id}_{collector_id}_"
                f"{search}_{page}_{page_size}"
            )
            cached = cache.get(cache_key)
            if cached is not None:
                return Response(cached)

            queryset = self.get_queryset()

            # Admin sees everyone by default; optionally filter to one collector's people
            if collector_id:
                queryset = queryset.filter(collector_id=collector_id)

            # Search by name, username, email, phone, membership_id
            if search:
                queryset = queryset.filter(
                    Q(membership_id__icontains=search) |
                    Q(user__username__icontains=search) |
                    Q(user__first_name__icontains=search) |
                    Q(user__last_name__icontains=search) |
                    Q(user__email__icontains=search) |
                    Q(user__phone_number__icontains=search)
                )

            queryset = queryset.order_by('-id')  # stable order, required for pagination

            page_obj = self.paginate_queryset(queryset)
            if page_obj is not None:
                serializer = self.get_serializer(page_obj, many=True)
                paginated_response = self.get_paginated_response(serializer.data)
                data = paginated_response.data
            else:
                # pagination_class not applied for some reason — fall back safely
                serializer = self.get_serializer(queryset, many=True)
                data = {
                    'count': queryset.count(),
                    'results': serializer.data
                }

            cache.set(cache_key, data, timeout=60)

            return Response(data)
        except (APIException, Http404):
            raise
        except Exception:
            logger.exception("Error listing members")
            return Response(
                {'error': 'Failed to fetch members.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    def retrieve(self, request, pk=None, *args, **kwargs):
        """GET /api/members/{id}/"""
        try:
            member = self.get_object()
            serializer = self.get_serializer(member)
            return Response(serializer.data)
        except (APIException, Http404):
            raise
        except Exception:
            logger.exception("Error retrieving member %s", pk)
            return Response(
                {'error': 'Failed to retrieve member.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        """POST /api/members/"""
        try:
            logger.info(f"Creating member with data: {request.data}")

            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            profile = serializer.save()

            logger.info(f"Member created successfully: {profile.membership_id}")

            # Invalidate cached member lists so the new member shows up immediately
            try:
                cache.delete_pattern("*members_list_*")
            except Exception as cache_error:
                logger.warning(f"Cache invalidation failed: {str(cache_error)}")

            # Send welcome SMS (non-blocking)
            try:
                from savings.sms_service import SMSService
                success, message = SMSService.send_welcome_sms(profile)

                if success:
                    logger.info(f"Welcome SMS sent to member {profile.membership_id}")
                else:
                    logger.warning(f"Welcome SMS failed for {profile.membership_id}: {message}")

            except ImportError:
                logger.warning("SMS service not available - skipping welcome SMS")
            except Exception as sms_error:
                # Don't fail member creation if SMS fails
                logger.error(f"Welcome SMS exception: {str(sms_error)}")

            return Response(
                MemberDetailSerializer(profile).data,
                status=status.HTTP_201_CREATED
            )

        except (APIException, Http404):
            raise
        except Exception:
            logger.exception("Error creating member")
            return Response(
                {'error': 'Failed to create member.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @transaction.atomic
    def update(self, request, pk=None, *args, **kwargs):
        """PUT /api/members/{id}/"""
        try:
            logger.info(f"Updating member {pk} with data: {request.data}")

            member = self.get_object()
            serializer = self.get_serializer(member, data=request.data)
            serializer.is_valid(raise_exception=True)
            profile = serializer.save()

            logger.info(f"Member {pk} updated successfully")

            try:
                cache.delete_pattern("*members_list_*")
            except Exception as cache_error:
                logger.warning(f"Cache invalidation failed: {str(cache_error)}")

            return Response(MemberDetailSerializer(profile).data)

        except (APIException, Http404):
            raise
        except Exception:
            logger.exception("Error updating member %s", pk)
            return Response(
                {'error': 'Failed to update member.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @transaction.atomic
    def partial_update(self, request, pk=None, *args, **kwargs):
        """PATCH /api/members/{id}/"""
        try:
            logger.info(f"Partially updating member {pk} with data: {request.data}")

            member = self.get_object()
            serializer = self.get_serializer(member, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            profile = serializer.save()

            logger.info(f"Member {pk} partially updated successfully")

            try:
                cache.delete_pattern("*members_list_*")
            except Exception as cache_error:
                logger.warning(f"Cache invalidation failed: {str(cache_error)}")

            return Response(MemberDetailSerializer(profile).data)

        except (APIException, Http404):
            raise
        except Exception:
            logger.exception("Error partially updating member %s", pk)
            return Response(
                {'error': 'Failed to update member.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @transaction.atomic
    def destroy(self, request, pk=None, *args, **kwargs):
        """DELETE /api/members/{id}/"""
        try:
            logger.info(f"Deleting member {pk}")

            member = self.get_object()
            user = member.user

            # Delete profile and user
            member.delete()
            user.delete()

            logger.info(f"Member {pk} deleted successfully")

            try:
                cache.delete_pattern("*members_list_*")
            except Exception as cache_error:
                logger.warning(f"Cache invalidation failed: {str(cache_error)}")

            return Response(status=status.HTTP_204_NO_CONTENT)

        except (APIException, Http404):
            raise
        except Exception:
            logger.exception("Error deleting member %s", pk)
            return Response(
                {'error': 'Failed to delete member.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['get'])
    def savings(self, request, pk=None):
        """GET /api/members/{id}/savings/"""
        try:
            member = self.get_object()
            from savings.models import SavingsEntry
            from savings.serializers import SavingsEntrySerializer

            entries = SavingsEntry.objects.filter(member=member).order_by('-date')

            # Filter by cycle
            cycle_id = request.query_params.get('cycle')
            if cycle_id:
                entries = entries.filter(cycle_id=cycle_id)

            serializer = SavingsEntrySerializer(entries, many=True)
            return Response(serializer.data)

        except (APIException, Http404):
            raise
        except Exception:
            logger.exception("Error fetching savings for member %s", pk)
            return Response(
                {'error': 'Failed to fetch savings.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @extend_schema(
        tags=['Admin Member Codes'],
        summary='Issue a one-time 6-digit activation code for an un-activated member',
        request=None,
        responses={
            200: AdminActivationCodeResponseDocSerializer,
            400: DetailErrorDocSerializer,
            403: DetailErrorDocSerializer,
            429: DetailErrorDocSerializer,
        },
        examples=[
            OpenApiExample(
                'Issued activation code',
                value={
                    'membership_id': 'MEM001',
                    'username': 'janedoe',
                    'activation_code': '482910',
                    'expires_at': '2026-12-14T10:00:00+00:00',
                },
                response_only=True,
                status_codes=['200'],
            ),
        ],
    )
    @action(detail=True, methods=['post'], url_path='issue-activation-code')
    def issue_activation_code(self, request, pk=None):
        """POST /api/members/{id}/issue-activation-code/

        Issues a one-time 6-digit activation code for an un-activated member.
        Stored hashed; returned once to the admin and NEVER logged.
        """
        from auth_domain.use_cases import (
            ActivationError,
            IssueAdminActivationCodeUseCase,
            MemberNotFoundError,
            PermissionDeniedError,
            RateLimitExceededError,
        )
        from authentication.infrastructure import (
            DjangoMemberAuthRepository,
            DjangoOtpResetRepository,
            to_user_auth_record,
        )

        member = self.get_object()
        try:
            with transaction.atomic():
                issued = IssueAdminActivationCodeUseCase(
                    member_repo=DjangoMemberAuthRepository(lock_for_update=True),
                    otp_repo=DjangoOtpResetRepository(lock_for_update=True),
                    max_codes_per_day=getattr(
                        settings, 'ADMIN_MAX_CODES_PER_MEMBER_PER_DAY', 10
                    ),
                ).execute(
                    actor=to_user_auth_record(request.user),
                    member_profile_id=member.pk,
                )
                from realtime.events import emit_admin_unread_updated
                emit_admin_unread_updated()
        except PermissionDeniedError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_403_FORBIDDEN)
        except MemberNotFoundError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except RateLimitExceededError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        except ActivationError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                'membership_id': issued.membership_id,
                'username': member.user.username,
                'activation_code': issued.code,
                'expires_at': issued.expires_at.isoformat(),
            },
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=['Admin Member Codes'],
        summary='Issue a one-time 6-digit password reset code for an activated member',
        request=None,
        responses={
            200: AdminResetCodeResponseDocSerializer,
            400: DetailErrorDocSerializer,
            403: DetailErrorDocSerializer,
            429: DetailErrorDocSerializer,
        },
        examples=[
            OpenApiExample(
                'Issued reset code',
                value={
                    'membership_id': 'MEM001',
                    'username': 'janedoe',
                    'reset_code': '739204',
                    'expires_at': '2026-12-13T12:00:00+00:00',
                },
                response_only=True,
                status_codes=['200'],
            ),
        ],
    )
    @action(detail=True, methods=['post'], url_path='issue-reset-code')
    def issue_reset_code(self, request, pk=None):
        """POST /api/members/{id}/issue-reset-code/

        Issues a one-time 6-digit password reset code for an activated member
        (default 2-hour expiry, max 5 attempts, closes open reset requests).
        Stored hashed; returned once to the admin and NEVER logged.
        """
        from auth_domain.use_cases import (
            ActivationError,
            IssueAdminResetCodeUseCase,
            MemberNotFoundError,
            PermissionDeniedError,
            RateLimitExceededError,
        )
        from authentication.infrastructure import (
            DjangoMemberAuthRepository,
            DjangoOtpResetRepository,
            to_user_auth_record,
        )

        member = self.get_object()
        try:
            with transaction.atomic():
                issued = IssueAdminResetCodeUseCase(
                    member_repo=DjangoMemberAuthRepository(lock_for_update=True),
                    otp_repo=DjangoOtpResetRepository(lock_for_update=True),
                    expiry_hours=getattr(settings, 'ADMIN_RESET_CODE_EXPIRY_HOURS', 2),
                    max_codes_per_day=getattr(
                        settings, 'ADMIN_MAX_CODES_PER_MEMBER_PER_DAY', 10
                    ),
                ).execute(
                    actor=to_user_auth_record(request.user),
                    member_profile_id=member.pk,
                )
                from realtime.events import emit_admin_unread_updated
                emit_admin_unread_updated()
        except PermissionDeniedError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_403_FORBIDDEN)
        except MemberNotFoundError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except RateLimitExceededError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        except ActivationError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                'membership_id': issued.membership_id,
                'username': member.user.username,
                'reset_code': issued.code,
                'expires_at': issued.expires_at.isoformat(),
            },
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=['Admin Member Codes'],
        summary='List open member password-reset requests',
        responses={
            200: OpenResetRequestListResponseDocSerializer,
            403: DetailErrorDocSerializer,
        },
    )
    @action(detail=False, methods=['get'], url_path='reset-requests')
    def reset_requests(self, request):
        """GET /api/members/reset-requests/

        Returns open member password-reset requests awaiting an admin-issued code.
        """
        from auth_domain.use_cases import (
            ListOpenResetRequestsUseCase,
            PermissionDeniedError,
        )
        from authentication.infrastructure import (
            DjangoOtpResetRepository,
            to_user_auth_record,
        )

        try:
            items = ListOpenResetRequestsUseCase(
                otp_repo=DjangoOtpResetRepository(),
            ).execute(actor=to_user_auth_record(request.user))
        except PermissionDeniedError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_403_FORBIDDEN)

        results = [
            {
                'id': item.request_id,
                'member_id': item.member_id,
                'membership_id': item.membership_id,
                'username': item.username,
                'member_name': item.member_name,
                'requested_at': item.requested_at.isoformat(),
            }
            for item in items
        ]
        return Response(
            {'count': len(results), 'results': results},
            status=status.HTTP_200_OK,
        )