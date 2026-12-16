"""Tests verifying member usernames are exposed and searchable for admins."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from authentication.models import Collector, MemberProfile, PasswordResetRequest, User


class MemberUsernameExposureTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user(
            username='admin_user',
            email='admin_user@example.com',
            password='AdminStrongPass123!',
            first_name='Admin',
            last_name='User',
            role=User.Role.ADMIN,
            is_admin_approved=True,
            is_staff=True,
        )
        self.collector = Collector.objects.create(name='Collector One', is_active=True)

        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _create_member_direct(self, *, username: str, first_name: str, last_name: str, activated: bool = False):
        user = User(
            username=username,
            email=None,
            first_name=first_name,
            last_name=last_name,
            role=User.Role.MEMBER,
            is_admin_approved=True,
            is_active=activated,
        )
        if activated:
            user.set_password('MemberStrongPass123!')
        else:
            user.set_unusable_password()
        user.save()
        return MemberProfile.objects.create(
            user=user,
            collector=self.collector,
            registered_by=self.admin,
            mobile_activated_at=timezone.now() if activated else None,
        )

    @patch('savings.sms_service.SMSService.send_welcome_sms', return_value=(True, 'mocked'))
    def test_create_list_retrieve_and_search_return_generated_username(self, _mock_sms):
        r1 = self.client.post(
            '/api/members/',
            {
                'first_name': 'Sarah',
                'last_name': 'Nambi',
                'phone_number': '0752111222',
                'place_of_residence': 'Kampala',
                'collector': self.collector.id,
            },
            format='json',
        )
        self.assertEqual(r1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r1.data['username'], 'sarahnambi')

        # Duplicate name gets unique suffixed username
        r2 = self.client.post(
            '/api/members/',
            {
                'first_name': 'Sarah',
                'last_name': 'Nambi',
                'phone_number': '0752111333',
                'place_of_residence': 'Wakiso',
                'collector': self.collector.id,
            },
            format='json',
        )
        self.assertEqual(r2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r2.data['username'], 'sarahnambi1')

        cache.clear()
        list_resp = self.client.get('/api/members/')
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        usernames = {row['username'] for row in list_resp.data['results']}
        self.assertEqual(usernames, {'sarahnambi', 'sarahnambi1'})

        detail_resp = self.client.get(f"/api/members/{r2.data['id']}/")
        self.assertEqual(detail_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(detail_resp.data['username'], 'sarahnambi1')

        # Searching by username finds the exact matching member
        search_resp = self.client.get('/api/members/?search=sarahnambi1')
        self.assertEqual(search_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(search_resp.data['results']), 1)
        self.assertEqual(search_resp.data['results'][0]['username'], 'sarahnambi1')

    @override_settings(MOBILE_AUTH_ENABLED=True)
    def test_code_and_reset_request_endpoints_include_username(self):
        unactivated = self._create_member_direct(
            username='paulokello',
            first_name='Paul',
            last_name='Okello',
            activated=False,
        )
        act_resp = self.client.post(f'/api/members/{unactivated.id}/issue-activation-code/')
        self.assertEqual(act_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(act_resp.data['username'], 'paulokello')
        self.assertEqual(act_resp.data['membership_id'], unactivated.membership_id)

        activated = self._create_member_direct(
            username='gracemukasa',
            first_name='Grace',
            last_name='Mukasa',
            activated=True,
        )
        PasswordResetRequest.objects.create(member=activated, status='open')

        req_resp = self.client.get('/api/members/reset-requests/')
        self.assertEqual(req_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(req_resp.data['count'], 1)
        self.assertEqual(req_resp.data['results'][0]['username'], 'gracemukasa')

        reset_resp = self.client.post(f'/api/members/{activated.id}/issue-reset-code/')
        self.assertEqual(reset_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(reset_resp.data['username'], 'gracemukasa')
        self.assertEqual(reset_resp.data['membership_id'], activated.membership_id)
