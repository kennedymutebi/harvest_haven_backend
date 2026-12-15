"""Tests for gated OpenAPI schema (/api/schema/) and Swagger UI (/api/docs/)."""

from __future__ import annotations

import io
import json

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient


class SwaggerGatingAndSchemaTest(TestCase):
    def test_read_swagger_enabled_defaults_false_and_accepts_truthy_values(self):
        from harvest_haven.settings import read_swagger_enabled

        self.assertFalse(read_swagger_enabled({}))
        for raw in ('false', '0', 'no', ''):
            with self.subTest(falsy=raw):
                self.assertFalse(read_swagger_enabled({'SWAGGER_ENABLED': raw}))
        for raw in ('true', 'True', 'TRUE', '1', 'yes', 'YES'):
            with self.subTest(truthy=raw):
                self.assertTrue(read_swagger_enabled({'SWAGGER_ENABLED': raw}))

    @override_settings(SWAGGER_ENABLED=False)
    def test_schema_and_docs_return_404_when_swagger_disabled(self):
        client = APIClient()
        self.assertEqual(client.get('/api/schema/').status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(client.get('/api/docs/').status_code, status.HTTP_404_NOT_FOUND)

    @override_settings(SWAGGER_ENABLED=True)
    def test_docs_and_schema_return_200_with_bearer_auth_and_expected_paths(self):
        client = APIClient()

        docs_resp = client.get('/api/docs/')
        self.assertEqual(docs_resp.status_code, status.HTTP_200_OK)
        docs_html = docs_resp.content.decode('utf-8')
        self.assertIn('swagger-ui', docs_html.lower())
        self.assertIn('/api/schema/', docs_html)

        schema_resp = client.get('/api/schema/?format=json')
        self.assertEqual(schema_resp.status_code, status.HTTP_200_OK)
        schema = json.loads(schema_resp.content.decode('utf-8'))

        # JWT Bearer security scheme for the Swagger "Authorize" button
        security_schemes = schema.get('components', {}).get('securitySchemes', {})
        self.assertIn('jwtAuth', security_schemes)
        self.assertEqual(security_schemes['jwtAuth'].get('type'), 'http')
        self.assertEqual(security_schemes['jwtAuth'].get('scheme'), 'bearer')

        paths = set(schema.get('paths', {}).keys())
        expected_paths = {
            '/api/mobile/auth/register/',
            '/api/mobile/auth/login/',
            '/api/mobile/auth/token/refresh/',
            '/api/mobile/auth/logout/',
            '/api/mobile/auth/forgot-password/',
            '/api/mobile/auth/verify-code/',
            '/api/mobile/auth/reset-password/',
            '/api/mobile/auth/change-password/',
            '/api/mobile/profile/',
            '/api/mobile/dashboard/',
            '/api/mobile/analytics/',
            '/api/mobile/savings/',
            '/api/mobile/withdrawals/',
            '/api/mobile/transactions/',
            '/api/mobile/history/',
            '/api/mobile/notifications/',
            '/api/mobile/notifications/{notification_id}/read/',
            '/api/mobile/notifications/read-all/',
            '/api/mobile/targets/',
            '/api/mobile/targets/{target_id}/',
            '/api/mobile/targets/{target_id}/contribute/',
            '/api/mobile/messages/',
            '/api/notifications/send/',
            '/api/notifications/sent/',
            '/api/messages/conversations/',
            '/api/messages/conversations/{member_id}/',
            '/api/messages/conversations/{member_id}/reply/',
            '/api/members/{id}/issue-activation-code/',
            '/api/members/{id}/issue-reset-code/',
            '/api/members/reset-requests/',
        }
        missing = expected_paths - paths
        self.assertEqual(missing, set(), f"Missing documented endpoints: {missing}")

        # Removed SMS activation endpoint must NOT appear
        self.assertNotIn('/api/mobile/auth/register/request-code/', paths)

        # Ensure no runtime secrets leak into schema
        raw_text = json.dumps(schema)
        self.assertNotIn(settings.SECRET_KEY, raw_text)

    @override_settings(SWAGGER_ENABLED=True)
    def test_schema_generates_with_zero_warnings_and_passes_openapi_validation(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        call_command(
            'spectacular',
            '--validate',
            '--fail-on-warn',
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(stderr.getvalue().strip(), '')
        self.assertIn('openapi:', stdout.getvalue())
