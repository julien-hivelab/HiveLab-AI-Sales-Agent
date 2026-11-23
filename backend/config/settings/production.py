import os

from config.settings.base import *  # noqa: F403

if os.environ.get("DJANGO_SECRET_KEY", "") in {
    "",
    "dev-only-secret-key-not-for-production",
    "replace-with-a-random-local-development-secret",
}:
    raise RuntimeError("DJANGO_SECRET_KEY must be a non-example secret in production.")

if os.environ.get("DB_ENGINE", "").lower() != "postgresql":
    raise RuntimeError("DB_ENGINE must be postgresql in production.")

DEBUG = False
SECURE_SSL_REDIRECT = (
    os.environ.get("DJANGO_SECURE_SSL_REDIRECT", "true").lower() == "true"
)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31_536_000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
