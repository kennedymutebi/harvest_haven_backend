"""
Local test-only Django settings (SQLite + LocMemCache, throttling disabled).

Do NOT use in staging or production. Imported strictly via:
    python manage.py test --settings=harvest_haven.settings_test
"""

import os

os.environ.setdefault(
    'DJANGO_SECRET_KEY',
    'test-only-secret-key-never-use-in-production',
)

from .settings import *  # noqa: F401, F403

DEBUG = False
SMS_BACKEND = 'fake'
MOBILE_AUTH_ENABLED = True

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}

CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    }
}

CHANNEL_LAYERS = {
    'default': {
        'BACKEND': 'channels.layers.InMemoryChannelLayer',
    }
}

SESSION_ENGINE = 'django.contrib.sessions.backends.db'
STATICFILES_STORAGE = 'django.contrib.staticfiles.storage.StaticFilesStorage'

# Fast password hasher for test execution speed ONLY (never used in production).
PASSWORD_HASHERS = [
    'django.contrib.auth.hashers.MD5PasswordHasher',
]

REST_FRAMEWORK = {
    **REST_FRAMEWORK,  # noqa: F405
    'DEFAULT_THROTTLE_CLASSES': [],
    'DEFAULT_THROTTLE_RATES': {
        'login': None,
        'password_reset': None,
        'mobile_login_ip': None,
        'mobile_otp_ip': None,
        'mobile_verify_ip': None,
        'mobile_reset_confirm_ip': None,
        'mobile_change_password': None,
    },
}
