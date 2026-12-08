from ipaddress import ip_address
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import DATABASES
from .base import INSTALLED_APPS
from .base import OWNER_MFA_REQUIRED
from .base import REDIS_URL
from .base import env
from .base import headless_frontend_urls

# GENERAL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#secret-key
SECRET_KEY = env("DJANGO_SECRET_KEY")
# https://docs.djangoproject.com/en/dev/ref/settings/#allowed-hosts
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["auraagiyim.com"])
# The public address of the Storefront, set once: emails and the Product feed use
# STOREFRONT_URL, CSRF trust and account links use DJANGO_FRONTEND_ORIGIN, and either
# one stands in for the other. It must match what browsers send in `Origin`.
_storefront = env.str("STOREFRONT_URL", default="").rstrip("/")
_frontend = env.str("DJANGO_FRONTEND_ORIGIN", default="").rstrip("/")
STOREFRONT_URL = _storefront or _frontend or "https://auraagiyim.com"
FRONTEND_ORIGIN = _frontend or _storefront or "https://auraagiyim.com"
CSRF_TRUSTED_ORIGINS = [FRONTEND_ORIGIN]
HEADLESS_FRONTEND_URLS = headless_frontend_urls(FRONTEND_ORIGIN)
# allauth's OpenAPI document is for development; don't publish it.
HEADLESS_SERVE_SPECIFICATION = False
# Oscar's signed basket cookie.
OSCAR_BASKET_COOKIE_SECURE = True

# DATABASES
# ------------------------------------------------------------------------------
DATABASES["default"]["CONN_MAX_AGE"] = env.int("CONN_MAX_AGE", default=60)

# CACHES
# ------------------------------------------------------------------------------
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": REDIS_URL,
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            # Mimicking memcache behavior.
            # https://github.com/jazzband/django-redis#memcached-exceptions-behavior
            "IGNORE_EXCEPTIONS": True,
        },
    },
}

# SECURITY
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#secure-proxy-ssl-header
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# Turn on once the proxy chain sets the real client address in `X-Forwarded-For`.
TRUST_FORWARDED_FOR = env.bool("DJANGO_TRUST_FORWARDED_FOR", default=False)
# https://docs.djangoproject.com/en/dev/ref/settings/#secure-ssl-redirect
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=True)
# Container healthchecks hit /health over plain HTTP inside the private network.
SECURE_REDIRECT_EXEMPT = [r"^health$"]
# https://docs.djangoproject.com/en/dev/ref/settings/#session-cookie-secure
SESSION_COOKIE_SECURE = True
# https://docs.djangoproject.com/en/dev/ref/settings/#session-cookie-name
SESSION_COOKIE_NAME = "__Secure-sessionid"
# https://docs.djangoproject.com/en/dev/ref/settings/#csrf-cookie-secure
CSRF_COOKIE_SECURE = True
# https://docs.djangoproject.com/en/dev/ref/settings/#csrf-cookie-name
CSRF_COOKIE_NAME = "__Secure-csrftoken"
# https://docs.djangoproject.com/en/dev/topics/security/#ssl-https
# https://docs.djangoproject.com/en/dev/ref/settings/#secure-hsts-seconds
# TODO: set this to 60 seconds first and then to 518400 once you prove the former works
SECURE_HSTS_SECONDS = 60
# https://docs.djangoproject.com/en/dev/ref/settings/#secure-hsts-include-subdomains
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool(
    "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS",
    default=True,
)
# https://docs.djangoproject.com/en/dev/ref/settings/#secure-hsts-preload
SECURE_HSTS_PRELOAD = env.bool("DJANGO_SECURE_HSTS_PRELOAD", default=True)
# https://docs.djangoproject.com/en/dev/ref/middleware/#x-content-type-options-nosniff
SECURE_CONTENT_TYPE_NOSNIFF = env.bool(
    "DJANGO_SECURE_CONTENT_TYPE_NOSNIFF",
    default=True,
)

# STATIC & MEDIA
# ------------------------
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

# EMAIL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#default-from-email
DEFAULT_FROM_EMAIL = env(
    "DJANGO_DEFAULT_FROM_EMAIL",
    default="Auraa Giyim <noreply@auraagiyim.com>",
)
# https://docs.djangoproject.com/en/dev/ref/settings/#server-email
SERVER_EMAIL = env("DJANGO_SERVER_EMAIL", default=DEFAULT_FROM_EMAIL)
# https://docs.djangoproject.com/en/dev/ref/settings/#email-subject-prefix
EMAIL_SUBJECT_PREFIX = env(
    "DJANGO_EMAIL_SUBJECT_PREFIX",
    default="[Auraa Giyim] ",
)
ACCOUNT_EMAIL_SUBJECT_PREFIX = EMAIL_SUBJECT_PREFIX

# Anymail
# ------------------------------------------------------------------------------
# https://anymail.readthedocs.io/en/stable/installation/#installing-anymail
INSTALLED_APPS += ["anymail"]
# https://docs.djangoproject.com/en/dev/ref/settings/#email-backend
# https://anymail.readthedocs.io/en/stable/installation/#anymail-settings-reference
# https://anymail.readthedocs.io/en/stable/esps
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
# SMTP relay (env/django.env). Port 587 uses STARTTLS, 465 implicit TLS.
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_SSL = EMAIL_PORT == 465  # noqa: PLR2004
# STARTTLS unless the relay uses implicit TLS; False is for the dev mail catcher.
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=not EMAIL_USE_SSL)
ANYMAIL = {}


def _is_public_https(url):
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    if parts.scheme != "https" or not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        return not ip_address(host).is_loopback
    except ValueError:  # a name, not an IP address
        return True


# Dev-stack relaxations
# ------------------------------------------------------------------------------
# The local Compose stack runs these settings with a mail catcher and no Owner TOTP.
# A stray value in a real server's env file must not weaken production silently.
DEV_STACK = env.bool("DJANGO_DEV_STACK", default=False)
if not DEV_STACK:
    if not OWNER_MFA_REQUIRED:
        msg = "OWNER_MFA_REQUIRED=False is only allowed with DJANGO_DEV_STACK=True."
        raise ImproperlyConfigured(msg)
    if not (EMAIL_USE_SSL or EMAIL_USE_TLS):
        msg = "Plain-text SMTP (EMAIL_USE_TLS=False) needs DJANGO_DEV_STACK=True."
        raise ImproperlyConfigured(msg)
    # Only what the env file set: the message must name the line to fix.
    for name, address in (
        ("DJANGO_FRONTEND_ORIGIN", _frontend),
        ("STOREFRONT_URL", _storefront),
    ):
        if address and not _is_public_https(address):
            msg = f"{name} must be the public https address, not {address!r}."
            raise ImproperlyConfigured(msg)

# The Django admin signs in without Owner TOTP, so a real server never mounts it.
ADMIN_ENABLED = DEV_STACK


# LOGGING
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#logging
# See https://docs.djangoproject.com/en/dev/topics/logging for
# more details on how to customize your logging configuration.
# A sample logging configuration. The only tangible logging
# performed by this configuration is to send an email to
# the site admins on every HTTP 500 error when DEBUG=False.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"require_debug_false": {"()": "django.utils.log.RequireDebugFalse"}},
    "formatters": {
        "json": {"()": "store_backend.observability.JsonFormatter"},
    },
    "handlers": {
        "mail_admins": {
            "level": "ERROR",
            "filters": ["require_debug_false"],
            "class": "django.utils.log.AdminEmailHandler",
        },
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "json",
        },
    },
    "root": {"level": "INFO", "handlers": ["console"]},
    "loggers": {
        "django.request": {
            "handlers": ["mail_admins"],
            "level": "ERROR",
            "propagate": True,
        },
        "django.security.DisallowedHost": {
            "level": "ERROR",
            "handlers": ["console", "mail_admins"],
            "propagate": True,
        },
    },
}


# ERROR TRACKING
# ------------------------------------------------------------------------------
# Hosted Sentry, with emails, phones, request bodies, cookies and users scrubbed
# (store_backend/observability.py). Unset SENTRY_DSN disables it.
from store_backend.observability import init_sentry  # noqa: E402

init_sentry(
    env.str("SENTRY_DSN", default=""),
    environment=env.str("SENTRY_ENVIRONMENT", default="production"),
    release=env.str("SENTRY_RELEASE", default=""),
)

# Your stuff...
# ------------------------------------------------------------------------------
