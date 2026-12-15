import logging

from django.apps import AppConfig

logger = logging.getLogger(__name__)


class AuthenticationConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'authentication'

    def ready(self):
        from django.conf import settings

        sms_backend = getattr(settings, 'SMS_BACKEND', 'fake')
        sms_enabled = getattr(settings, 'SMS_ENABLED', True)
        mobile_auth_enabled = getattr(settings, 'MOBILE_AUTH_ENABLED', False)
        logger.info(
            "SMS backend active: %s (SMS_ENABLED=%s, MOBILE_AUTH_ENABLED=%s)",
            sms_backend,
            sms_enabled,
            mobile_auth_enabled,
        )
        if sms_backend == 'egosms' and getattr(settings, 'DEBUG', False):
            logger.warning(
                "SMS_BACKEND='egosms' is active while DEBUG=True; real SMS will be sent."
            )
