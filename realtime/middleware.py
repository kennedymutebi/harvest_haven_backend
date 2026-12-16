"""JWT authentication middleware for Django Channels WebSockets.

Authenticates WebSocket handshakes using the same SimpleJWT access tokens
issued to both the Flutter member app and the React admin app.

Tokens may be supplied via:
1. Query parameter: ``ws://.../ws/realtime/?token=<access_token>``
   (required for browser WebSocket APIs that cannot set Authorization headers)
2. HTTP header: ``Authorization: Bearer <access_token>``
"""

from __future__ import annotations

import logging
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.middleware import BaseMiddleware
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.tokens import AccessToken

logger = logging.getLogger(__name__)
User = get_user_model()


def extract_token_from_scope(scope: dict) -> str | None:
    """Extract a raw JWT access token from WebSocket query string or headers."""
    query_string = scope.get('query_string', b'')
    if isinstance(query_string, bytes):
        query_string = query_string.decode('utf-8', errors='ignore')
    if query_string:
        params = parse_qs(query_string)
        token_values = params.get('token')
        if token_values and token_values[0].strip():
            return token_values[0].strip()

    for header_name, header_val in scope.get('headers', []):
        if header_name.lower() == b'authorization':
            raw = header_val.decode('utf-8', errors='ignore').strip()
            parts = raw.split(' ', 1)
            if len(parts) == 2 and parts[0].lower() == 'bearer' and parts[1].strip():
                return parts[1].strip()

    return None


@database_sync_to_async
def authenticate_jwt_token(raw_token: str | None):
    """Validate a SimpleJWT access token and return the authorized User or AnonymousUser."""
    if not raw_token:
        return AnonymousUser()

    try:
        access = AccessToken(raw_token)
        user_id = access.get('user_id')
        if user_id is None:
            return AnonymousUser()
        user = User.objects.select_related('profile').get(pk=user_id)
    except (InvalidToken, TokenError, User.DoesNotExist, ValueError, TypeError):
        return AnonymousUser()

    if not user.is_active:
        return AnonymousUser()

    if user.is_admin():
        if not (user.is_admin_approved or user.is_staff or user.is_superuser):
            return AnonymousUser()
        return user

    if user.is_member():
        profile = getattr(user, 'profile', None)
        if profile is None or not profile.is_active_member:
            return AnonymousUser()
        return user

    return AnonymousUser()


class JWTAuthMiddleware(BaseMiddleware):
    """Channels middleware that populates scope['user'] from a SimpleJWT token."""

    async def __call__(self, scope, receive, send):
        token = extract_token_from_scope(scope)
        scope['user'] = await authenticate_jwt_token(token)
        return await super().__call__(scope, receive, send)


def JWTAuthMiddlewareStack(inner):
    return JWTAuthMiddleware(inner)
