"""
Local-only MySQL test Django settings.

Strictly restricted to a local MySQL server on 127.0.0.1 and an explicitly
test-named database. Ignores production DB_* env vars so a repo .env file can
never redirect tests to a real or remote database.

Usage (from repo root, after starting local MySQL on 127.0.0.1):
    $env:MYSQL_TEST_USER = "hh_test"
    $env:MYSQL_TEST_PASSWORD = "..."
    python manage.py test authentication savings members cycles dashboard \
        --settings=harvest_haven.settings_mysql_test --verbosity=2
"""

import os
import re

from django.core.exceptions import ImproperlyConfigured

# Always supply an ephemeral test secret key; never depend on production .env.
os.environ['DJANGO_SECRET_KEY'] = 'mysql-local-test-only-secret-key-never-use-in-prod'
os.environ['SMS_BACKEND'] = 'fake'
os.environ['MOBILE_AUTH_ENABLED'] = 'true'

from .settings import *  # noqa: F401, F403, E402

ALLOWED_MYSQL_TEST_HOST = '127.0.0.1'
FORBIDDEN_DB_NAMES = frozenset(
    {
        'harvest_haven',
        'harvest_haven_prod',
        'harvest_haven_production',
        'harvest_haven_staging',
        'backend_db',
        'prod',
        'production',
        'staging',
        'mysql',
        'information_schema',
        'performance_schema',
        'sys',
    }
)
_VALID_DB_NAME_RE = re.compile(r'^[A-Za-z0-9_]+$')


def validate_mysql_test_target(*, host: str, db_name: str) -> None:
    """Refuse any host other than 127.0.0.1 and any non-test database name."""
    cleaned_host = (host or '').strip()
    if cleaned_host != ALLOWED_MYSQL_TEST_HOST:
        raise ImproperlyConfigured(
            f"Refusing to run MySQL tests against host={cleaned_host!r}. "
            f"Only {ALLOWED_MYSQL_TEST_HOST!r} is allowed."
        )

    cleaned_name = (db_name or '').strip()
    lower_name = cleaned_name.lower()
    if (
        not cleaned_name
        or not _VALID_DB_NAME_RE.match(cleaned_name)
        or lower_name in FORBIDDEN_DB_NAMES
        or not (lower_name.startswith('test_') or lower_name.endswith('_test'))
    ):
        raise ImproperlyConfigured(
            f"Refusing to run MySQL tests against database={cleaned_name!r}. "
            "MYSQL_TEST_NAME must contain only letters, digits, or underscores "
            "and must start with 'test_' or end with '_test'."
        )


MYSQL_TEST_HOST = os.environ.get('MYSQL_TEST_HOST', ALLOWED_MYSQL_TEST_HOST).strip()
MYSQL_TEST_PORT = os.environ.get('MYSQL_TEST_PORT', '3306').strip()
MYSQL_TEST_NAME = os.environ.get('MYSQL_TEST_NAME', 'test_harvest_haven_local').strip()
MYSQL_TEST_USER = os.environ.get('MYSQL_TEST_USER', 'root').strip()
MYSQL_TEST_PASSWORD = os.environ.get('MYSQL_TEST_PASSWORD', '')

validate_mysql_test_target(host=MYSQL_TEST_HOST, db_name=MYSQL_TEST_NAME)

_TEST_RUNNER_DB_NAME = (
    MYSQL_TEST_NAME
    if MYSQL_TEST_NAME.lower().startswith('test_')
    else f'test_{MYSQL_TEST_NAME}'
)

DEBUG = False
SMS_BACKEND = 'fake'
MOBILE_AUTH_ENABLED = True
EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.mysql',
        'NAME': MYSQL_TEST_NAME,
        'USER': MYSQL_TEST_USER,
        'PASSWORD': MYSQL_TEST_PASSWORD,
        'HOST': MYSQL_TEST_HOST,
        'PORT': MYSQL_TEST_PORT,
        'OPTIONS': {
            'init_command': "SET sql_mode='STRICT_TRANS_TABLES'",
            'charset': 'utf8mb4',
        },
        'TEST': {
            'NAME': _TEST_RUNNER_DB_NAME,
            'CHARSET': 'utf8mb4',
            'COLLATION': 'utf8mb4_unicode_ci',
        },
    }
}

# Local in-memory cache and DB sessions so Redis is not required locally.
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    }
}
SESSION_ENGINE = 'django.contrib.sessions.backends.db'

# Fast password hasher for test execution speed ONLY.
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
