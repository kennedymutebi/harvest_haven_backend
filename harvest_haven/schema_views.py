"""Gated OpenAPI schema & Swagger UI views plus endpoint filter hook.

Both /api/schema/ and /api/docs/ return 404 whenever settings.SWAGGER_ENABLED
is False (the default). Never exposes secrets.
"""

from __future__ import annotations

from django.conf import settings
from django.http import Http404
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.permissions import AllowAny

_DOCUMENTED_PREFIXES = (
    '/api/mobile/',
    '/api/notifications/',
    '/api/messages/',
)

_DOCUMENTED_ADMIN_CODE_SUFFIXES = (
    '/issue-activation-code/',
    '/issue-reset-code/',
    '/reset-requests/',
)


def filter_documented_endpoints(endpoints):
    """Include /api/mobile/*, /api/notifications/*, /api/messages/*, and admin code routes."""
    filtered = []
    for path, path_regex, method, callback in endpoints:
        if path.startswith(_DOCUMENTED_PREFIXES):
            filtered.append((path, path_regex, method, callback))
        elif path.startswith('/api/members/') and path.endswith(_DOCUMENTED_ADMIN_CODE_SUFFIXES):
            filtered.append((path, path_regex, method, callback))
    return filtered


class GatedSpectacularAPIView(SpectacularAPIView):
    """GET /api/schema/ — OpenAPI 3 schema, strictly gated by SWAGGER_ENABLED."""

    permission_classes = [AllowAny]

    def dispatch(self, request, *args, **kwargs):
        if not getattr(settings, 'SWAGGER_ENABLED', False):
            raise Http404()
        return super().dispatch(request, *args, **kwargs)


class GatedSpectacularSwaggerView(SpectacularSwaggerView):
    """GET /api/docs/ — Swagger UI with JWT Bearer Authorize button, gated by SWAGGER_ENABLED."""

    permission_classes = [AllowAny]

    def dispatch(self, request, *args, **kwargs):
        if not getattr(settings, 'SWAGGER_ENABLED', False):
            raise Http404()
        return super().dispatch(request, *args, **kwargs)
