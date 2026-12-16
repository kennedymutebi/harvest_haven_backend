import os
import sys
from pathlib import Path
from datetime import timedelta
import pymysql
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv
TESTING = 'test' in sys.argv


# Load environment variables FIRST
load_dotenv()

pymysql.install_as_MySQLdb()

BASE_DIR = Path(__file__).resolve().parent.parent

# Require DJANGO_SECRET_KEY from environment (no insecure hardcoded fallback)
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY')
if not SECRET_KEY:
    raise ImproperlyConfigured(
        'DJANGO_SECRET_KEY environment variable is required and must not be empty.'
    )

# Fail closed: DEBUG defaults to False unless explicitly set to 'True'
DEBUG = os.environ.get('DEBUG', 'False') == 'True'

# Use environment variable for ALLOWED_HOSTS
ALLOWED_HOSTS = os.environ.get('ALLOWED_HOSTS', 'localhost,127.0.0.1,10.10.158.81').split(',')

INSTALLED_APPS = [
    'daphne',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    
    # Third party apps
    'channels',
    'rest_framework',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',
    'drf_spectacular',
    'drf_spectacular_sidecar',
    
    # Local apps
    'authentication',
    'members',
    'savings',
    'cycles',
    'dashboard',
    'notifications',
    'targets',
    'messaging',
    'realtime',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',  # Add for static files in production
    'django.contrib.sessions.middleware.SessionMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'harvest_haven.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'harvest_haven.wsgi.application'
ASGI_APPLICATION = 'harvest_haven.asgi.application'

# Database Configuration - Using environment variables i cover
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.mysql',
        
        'NAME': os.environ.get('DB_NAME', 'backend_db'),
        'USER': os.environ.get('DB_USER', 'root'),
        'PASSWORD': os.environ.get('DB_PASSWORD', 'newpassword123'),  # Default fallback is here
        'HOST': os.environ.get('DB_HOST', 'localhost'),
        'PORT': os.environ.get('DB_PORT', '3306'),
        'OPTIONS': {
            'init_command': "SET sql_mode='STRICT_TRANS_TABLES'",
        },
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Africa/Kampala'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Email Configuration - Using environment variables
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = 'smtp.gmail.com'
EMAIL_PORT = 587
EMAIL_USE_TLS = True
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', 'kennedymutebi7@gmail.com')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = f'Harvest Haven SACCO <{EMAIL_HOST_USER}>'

# Admin email
ADMIN_EMAIL = os.environ.get('ADMIN_EMAIL', 'kennedymutebi7@gmail.com')

# OTP Settings
OTP_EXPIRY_MINUTES = 10
OTP_LENGTH = 6
FRONTEND_URL = os.environ.get('FRONTEND_URL', 'http://10.10.158.81:5173')
BACKEND_URL = os.environ.get('BACKEND_URL', 'http://10.10.158.81:8000')

# ============================================
# SMS CONFIGURATION - Multi-Provider Support
# ============================================


SMS_ENABLED = os.environ.get('SMS_ENABLED', 'True') == 'True'
SMS_BACKEND = os.environ.get('SMS_BACKEND', 'fake').strip().lower()
if SMS_BACKEND not in ('fake', 'egosms'):
    raise ImproperlyConfigured(
        f"Invalid SMS_BACKEND={SMS_BACKEND!r}. Must be 'fake' or 'egosms'."
    )

def parse_bool_env(value, default=False):
    """Parse boolean env var accepting true/1/yes in any case."""
    if value is None:
        return default
    return str(value).strip().lower() in ('true', '1', 'yes')


def read_mobile_auth_enabled(environ=None):
    """Resolve MOBILE_AUTH_ENABLED from environment (fail-closed default: False)."""
    source = os.environ if environ is None else environ
    return parse_bool_env(source.get('MOBILE_AUTH_ENABLED'), default=False)


def read_swagger_enabled(environ=None):
    """Resolve SWAGGER_ENABLED from environment (fail-closed default: False)."""
    source = os.environ if environ is None else environ
    return parse_bool_env(source.get('SWAGGER_ENABLED'), default=False)


# Feature kill switches (fail-closed: False until explicitly enabled)
MOBILE_AUTH_ENABLED = read_mobile_auth_enabled()
SWAGGER_ENABLED = read_swagger_enabled()

# Mobile auth rate-limit & admin-issued code tuning
MOBILE_LOGIN_MAX_FAILURES = int(os.environ.get('MOBILE_LOGIN_MAX_FAILURES', '10'))
MOBILE_LOGIN_FAILURE_WINDOW_SECONDS = int(
    os.environ.get('MOBILE_LOGIN_FAILURE_WINDOW_SECONDS', '900')
)
ADMIN_RESET_CODE_EXPIRY_HOURS = int(
    os.environ.get('ADMIN_RESET_CODE_EXPIRY_HOURS', '2')
)
ADMIN_MAX_CODES_PER_MEMBER_PER_DAY = int(
    os.environ.get('ADMIN_MAX_CODES_PER_MEMBER_PER_DAY', '10')
)

# EgoSMS credentials (register free at https://www.egosms.co)
EGOSMS_USERNAME = os.environ.get('EGOSMS_USERNAME', '')
EGOSMS_PASSWORD = os.environ.get('EGOSMS_PASSWORD', '')
EGOSMS_SENDER_ID = os.environ.get('EGOSMS_SENDER_ID', 'HarvestHvn')


# Custom User Model
AUTH_USER_MODEL = 'authentication.User'

# REST Framework Configuration
REST_FRAMEWORK = {
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'login': os.environ.get('THROTTLE_RATE_LOGIN', '10/min'),
        'password_reset': os.environ.get('THROTTLE_RATE_PASSWORD_RESET', '5/hour'),
        'mobile_login_ip': os.environ.get('THROTTLE_RATE_MOBILE_LOGIN_IP', '60/min'),
        'mobile_otp_ip': os.environ.get('THROTTLE_RATE_MOBILE_OTP_IP', '30/hour'),
        'mobile_verify_ip': os.environ.get('THROTTLE_RATE_MOBILE_VERIFY_IP', '30/hour'),
        'mobile_reset_confirm_ip': os.environ.get('THROTTLE_RATE_MOBILE_RESET_CONFIRM_IP', '30/hour'),
        'mobile_change_password': os.environ.get('THROTTLE_RATE_MOBILE_CHANGE_PASSWORD', '10/hour'),
    },
}

# JWT Settings
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(hours=1),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
}

# OpenAPI / Swagger UI (strictly gated by SWAGGER_ENABLED env flag, default False)
SPECTACULAR_SETTINGS = {
    'TITLE': 'Harvest Haven SACCO API',
    'DESCRIPTION': (
        'OpenAPI documentation for Harvest Haven mobile member APIs '
        '(/api/mobile/*), admin notifications (/api/notifications/*), '
        'admin messaging (/api/messages/*), and admin-issued member code endpoints. '
        'Authenticate with a JWT Bearer token via the Authorize button.'
    ),
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
    'SWAGGER_UI_DIST': 'SIDECAR',
    'SWAGGER_UI_FAVICON_HREF': 'SIDECAR',
    'REDOC_DIST': 'SIDECAR',
    'COMPONENT_SPLIT_REQUEST': True,
    'PREPROCESSING_HOOKS': [
        'harvest_haven.schema_views.filter_documented_endpoints',
    ],
    'ENUM_NAME_OVERRIDES': {
        'MessageSenderRoleEnum': [('member', 'member'), ('admin', 'admin')],
    },
    'SWAGGER_UI_SETTINGS': {
        'persistAuthorization': True,
        'displayRequestDuration': True,
    },
    'TAGS': [
        {'name': 'Mobile Auth', 'description': 'Member activation (admin-issued codes), login, JWT refresh, password reset & change.'},
        {'name': 'Mobile Profile', 'description': 'Member profile read and avatar/language preference updates.'},
        {'name': 'Mobile Finance', 'description': 'Member-scoped read-only dashboard, analytics, savings, withdrawals, transactions, and history.'},
        {'name': 'Mobile Notifications', 'description': 'Member notification inbox and read-status updates.'},
        {'name': 'Mobile Targets', 'description': 'Virtual savings earmark targets and drafts.'},
        {'name': 'Mobile Messages', 'description': 'Member support conversation thread.'},
        {'name': 'Admin Member Codes', 'description': 'Admin-only endpoints to issue activation/reset codes and view open reset requests.'},
        {'name': 'Admin Notifications', 'description': 'Admin-only endpoints to send alerts and audit sent batches.'},
        {'name': 'Admin Messages', 'description': 'Admin-only endpoints to list member support threads and reply.'},
    ],
}

# CORS Settings - Using environment variables
CORS_ALLOWED_ORIGINS = os.environ.get(
    'CORS_ALLOWED_ORIGINS',
    'http://localhost:5173,http://localhost:3000,http://127.0.0.1:5173,http://127.0.0.1:3000,http://10.10.158.81:5173'
).split(',')

CORS_ALLOW_CREDENTIALS = True

# Security Settings - Now reading from environment variables
SECURE_SSL_REDIRECT = os.environ.get('SECURE_SSL_REDIRECT', 'False') == 'True'
SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', 'False') == 'True'
CSRF_COOKIE_SECURE = os.environ.get('CSRF_COOKIE_SECURE', 'False') == 'True'
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
SECURE_HSTS_SECONDS = int(os.environ.get('SECURE_HSTS_SECONDS', '0'))
SECURE_HSTS_INCLUDE_SUBDOMAINS = os.environ.get('SECURE_HSTS_INCLUDE_SUBDOMAINS', 'False') == 'True'
SECURE_HSTS_PRELOAD = os.environ.get('SECURE_HSTS_PRELOAD', 'False') == 'True'

# ============================================
# REDIS CACHE CONFIGURATION
# ============================================
REDIS_HOST = os.environ.get('REDIS_HOST', 'localhost')
REDIS_PORT = os.environ.get('REDIS_PORT', '6379')

CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": f"redis://{REDIS_HOST}:{REDIS_PORT}/1",
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
        },
        "KEY_PREFIX": "harvest_haven",
        "TIMEOUT": 300,  # default cache timeout, 5 min
    }
}

# Move sessions to Redis too — takes load off MySQL on every authenticated request
SESSION_ENGINE = "django.contrib.sessions.backends.cache"
SESSION_CACHE_ALIAS = "default"

# Django Channels layer (uses separate Redis DB /2 from Django cache /1)
REDIS_CHANNEL_DB = os.environ.get('REDIS_CHANNEL_DB', '2')
CHANNEL_LAYERS = {
    'default': {
        'BACKEND': 'channels_redis.core.RedisChannelLayer',
        'CONFIG': {
            'hosts': [f'redis://{REDIS_HOST}:{REDIS_PORT}/{REDIS_CHANNEL_DB}'],
        },
    },
}






# Ensure the log directory exists (CI and fresh Docker builds don't have it)
(BASE_DIR / 'logs').mkdir(exist_ok=True)

# Logging Configuration
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'file': {
            'level': 'ERROR',
            'class': 'logging.FileHandler',
            'filename': BASE_DIR / 'logs' / 'django.log',
            'formatter': 'verbose',
        },
        'console': {
            'level': 'INFO',
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console', 'file'],
        'level': 'INFO',
    },
}
if TESTING:
    LOGGING['loggers'] = LOGGING.get('loggers', {})
    LOGGING['loggers']['django.request'] = {
        'handlers': [],
        'propagate': False,
    }