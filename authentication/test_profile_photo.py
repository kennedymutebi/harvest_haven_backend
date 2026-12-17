"""Tests for multipart member profile photo upload (/api/mobile/profile/photo/)."""

import io
import os
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework import status
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from authentication.models import Collector, MemberProfile, User


def _make_image_bytes(
    *,
    width: int = 1200,
    height: int = 800,
    fmt: str = 'JPEG',
    include_exif: bool = False,
) -> bytes:
    img = Image.new('RGB', (width, height), color=(34, 139, 34))
    buf = io.BytesIO()
    if include_exif and fmt == 'JPEG':
        exif = Image.Exif()
        exif[0x010F] = 'TestCameraMaker'
        exif[0x0110] = 'SecretGPSModel'
        img.save(buf, format='JPEG', exif=exif.tobytes())
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


class MobileProfilePhotoUploadTests(TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)

        self.admin = User.objects.create_user(
            username='photo_admin',
            email='photo_admin@example.com',
            password='AdminStrongPassword123!',
            first_name='Site',
            last_name='Admin',
            role=User.Role.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_active=True,
            is_admin_approved=True,
        )
        self.collector = Collector.objects.create(name='East', created_by=self.admin)
        self.member_user = User.objects.create(
            username='photo_member',
            email=None,
            first_name='Sarah',
            last_name='Nambi',
            phone_number='+256700777888',
            role=User.Role.MEMBER,
            is_admin_approved=True,
            is_active=True,
        )
        self.member_user.set_password('MemberStrongPassword123!')
        self.member_user.save()
        self.profile = MemberProfile.objects.create(
            user=self.member_user,
            collector=self.collector,
            registered_by=self.admin,
        )

        self.member_client = self._jwt_client(self.member_user)
        self.admin_client = self._jwt_client(self.admin)

    def _jwt_client(self, user: User) -> APIClient:
        client = APIClient()
        token = str(RefreshToken.for_user(user).access_token)
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return client

    def test_valid_upload_resizes_strips_exif_uses_random_name_and_deletes_old(self):
        with override_settings(MEDIA_ROOT=self.tmp_dir.name):
            raw_jpg = _make_image_bytes(
                width=1200, height=800, fmt='JPEG', include_exif=True
            )
            upload1 = SimpleUploadedFile(
                'my_secret_passport_photo.jpg',
                raw_jpg,
                content_type='image/jpeg',
            )
            resp = self.member_client.post(
                '/api/mobile/profile/photo/',
                {'photo': upload1},
                format='multipart',
            )
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            avatar_url = resp.data['avatar_url']
            self.assertIsNotNone(avatar_url)
            self.assertIn('/media/profile_pictures/', avatar_url)
            self.assertNotIn('my_secret_passport_photo', avatar_url)

            self.profile.refresh_from_db()
            first_path = self.profile.profile_picture.path
            self.assertTrue(os.path.exists(first_path))

            # Verify resized <= 512px, EXIF stripped, encoded as WEBP or JPEG
            with Image.open(first_path) as saved:
                self.assertIn(saved.format, ('WEBP', 'JPEG'))
                self.assertLessEqual(saved.width, 512)
                self.assertLessEqual(saved.height, 512)
                self.assertEqual(len(saved.getexif()), 0)

            # GET /api/mobile/profile/ returns the same avatar_url
            get_resp = self.member_client.get('/api/mobile/profile/')
            self.assertEqual(get_resp.status_code, status.HTTP_200_OK)
            self.assertEqual(get_resp.data['avatar_url'], avatar_url)

            # Uploading a second photo replaces and deletes the old file on commit
            raw_png = _make_image_bytes(width=600, height=600, fmt='PNG')
            upload2 = SimpleUploadedFile(
                'second.png', raw_png, content_type='image/png'
            )
            with self.captureOnCommitCallbacks(execute=True):
                resp2 = self.member_client.post(
                    '/api/mobile/profile/photo/',
                    {'photo': upload2},
                    format='multipart',
                )
            self.assertEqual(resp2.status_code, status.HTTP_200_OK)
            self.profile.refresh_from_db()
            second_path = self.profile.profile_picture.path
            self.assertNotEqual(first_path, second_path)
            self.assertTrue(os.path.exists(second_path))
            self.assertFalse(os.path.exists(first_path))

            # Switching back to preset avatar clears photo and deletes second file
            with self.captureOnCommitCallbacks(execute=True):
                preset_resp = self.member_client.patch(
                    '/api/mobile/profile/',
                    {'avatar_id': 'preset_teal'},
                    format='json',
                )
            self.assertEqual(preset_resp.status_code, status.HTTP_200_OK)
            self.assertEqual(preset_resp.data['avatar_id'], 'preset_teal')
            self.assertIsNone(preset_resp.data['avatar_url'])
            self.assertFalse(os.path.exists(second_path))

    def test_rejects_svg_non_images_and_oversized_files(self):
        with override_settings(MEDIA_ROOT=self.tmp_dir.name):
            # 1. Explicit SVG
            svg = SimpleUploadedFile(
                'avatar.svg',
                b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
                content_type='image/svg+xml',
            )
            r_svg = self.member_client.post(
                '/api/mobile/profile/photo/', {'photo': svg}, format='multipart'
            )
            self.assertEqual(r_svg.status_code, status.HTTP_400_BAD_REQUEST)

            # 2. Disguised SVG with .png extension
            svg_disguised = SimpleUploadedFile(
                'avatar.png',
                b'<?xml version="1.0"?><svg></svg>',
                content_type='image/png',
            )
            r_svg2 = self.member_client.post(
                '/api/mobile/profile/photo/', {'photo': svg_disguised}, format='multipart'
            )
            self.assertEqual(r_svg2.status_code, status.HTTP_400_BAD_REQUEST)

            # 3. Plain text / non-image
            txt = SimpleUploadedFile(
                'notes.jpg', b'not actually a jpeg image', content_type='image/jpeg'
            )
            r_txt = self.member_client.post(
                '/api/mobile/profile/photo/', {'photo': txt}, format='multipart'
            )
            self.assertEqual(r_txt.status_code, status.HTTP_400_BAD_REQUEST)

            # 4. Over 5 MB
            too_big = SimpleUploadedFile(
                'huge.jpg',
                b'\xff\xd8\xff' + (b'\x00' * (5 * 1024 * 1024 + 10)),
                content_type='image/jpeg',
            )
            r_big = self.member_client.post(
                '/api/mobile/profile/photo/', {'photo': too_big}, format='multipart'
            )
            self.assertEqual(r_big.status_code, status.HTTP_400_BAD_REQUEST)

            # 5. Missing file
            r_empty = self.member_client.post(
                '/api/mobile/profile/photo/', {}, format='multipart'
            )
            self.assertEqual(r_empty.status_code, status.HTTP_400_BAD_REQUEST)

    def test_permissions_and_kill_switch(self):
        img = SimpleUploadedFile(
            'ok.jpg', _make_image_bytes(width=100, height=100), content_type='image/jpeg'
        )
        self.assertEqual(
            self.admin_client.post(
                '/api/mobile/profile/photo/', {'photo': img}, format='multipart'
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        anon = APIClient()
        self.assertEqual(
            anon.post('/api/mobile/profile/photo/', {}, format='multipart').status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        with override_settings(MOBILE_AUTH_ENABLED=False):
            self.assertEqual(
                self.member_client.post(
                    '/api/mobile/profile/photo/', {}, format='multipart'
                ).status_code,
                status.HTTP_404_NOT_FOUND,
            )
