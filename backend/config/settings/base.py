import os
from decimal import Decimal, InvalidOperation
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
SECRET_KEY = os.environ.get(
    "DJANGO_SECRET_KEY", "dev-only-secret-key-not-for-production"
)
DEBUG = False
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "django_filters",
    "apps.api.apps.ApiConfig",
    "apps.companies.apps.CompaniesConfig",
    "apps.campaigns.apps.CampaignsConfig",
    "apps.discovery.apps.DiscoveryConfig",
    "apps.signals.apps.SignalsConfig",
    "apps.qualification.apps.QualificationConfig",
    "apps.audit.apps.AuditConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DB_ENGINE = os.environ.get("DB_ENGINE", "sqlite").lower()
if DB_ENGINE == "postgresql":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("POSTGRES_DB", "hivelab"),
            "USER": os.environ.get("POSTGRES_USER", "hivelab"),
            "PASSWORD": os.environ.get("POSTGRES_PASSWORD", ""),
            "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
            "CONN_MAX_AGE": 60,
        }
    }
elif DB_ENGINE == "sqlite":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.environ.get("SQLITE_PATH", str(BASE_DIR / "db.sqlite3")),
        }
    }
else:
    raise RuntimeError(f"Unsupported DB_ENGINE: {DB_ENGINE!r}")

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": (
            "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
        )
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "fr-be"
TIME_ZONE = "Europe/Brussels"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
}

SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True

CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://localhost:6379/0")
CELERY_RESULT_BACKEND = os.environ.get(
    "CELERY_RESULT_BACKEND", "redis://localhost:6379/1"
)
CELERY_TASK_TIME_LIMIT = 300
CELERY_TASK_SOFT_TIME_LIMIT = 240
DISCOVERY_MAX_COMPANIES = int(os.environ.get("DISCOVERY_MAX_COMPANIES", "1000"))
DISCOVERY_BATCH_SIZE = int(os.environ.get("DISCOVERY_BATCH_SIZE", "25"))
WEB_SEARCH_ENABLED = os.environ.get("WEB_SEARCH_ENABLED", "false").lower() == "true"
WEB_SEARCH_PROVIDER = os.environ.get("WEB_SEARCH_PROVIDER", "simulated").lower()
WEB_SEARCH_MAX_QUERIES = int(os.environ.get("WEB_SEARCH_MAX_QUERIES", "50"))
WEB_SEARCH_MAX_REQUESTS = int(os.environ.get("WEB_SEARCH_MAX_REQUESTS", "100"))
WEB_SEARCH_MAX_RESULTS = int(os.environ.get("WEB_SEARCH_MAX_RESULTS", "1000"))
WEB_SEARCH_PAGE_SIZE = int(os.environ.get("WEB_SEARCH_PAGE_SIZE", "20"))
WEB_SEARCH_PAGINATION_ENABLED = (
    os.environ.get("WEB_SEARCH_PAGINATION_ENABLED", "true").casefold() == "true"
)
WEB_SEARCH_TIMEOUT_SECONDS = float(os.environ.get("WEB_SEARCH_TIMEOUT_SECONDS", "5"))
WEB_SEARCH_MAX_RESPONSE_BYTES = int(
    os.environ.get("WEB_SEARCH_MAX_RESPONSE_BYTES", "1048576")
)
BRAVE_SEARCH_API_KEY = os.environ.get("BRAVE_SEARCH_API_KEY", "")
DISCOVERY_PILOT_MAX_BRAVE_REQUESTS = int(
    os.environ.get("DISCOVERY_PILOT_MAX_BRAVE_REQUESTS", "6")
)
DISCOVERY_PILOT_MAX_CANDIDATES = int(
    os.environ.get("DISCOVERY_PILOT_MAX_CANDIDATES", "15")
)
DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES = int(
    os.environ.get("DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES", "30")
)
DISCOVERY_PILOT_MAX_HTTP_REQUESTS = int(
    os.environ.get("DISCOVERY_PILOT_MAX_HTTP_REQUESTS", "30")
)
DISCOVERY_PILOT_MAX_COMPANIES = int(
    os.environ.get("DISCOVERY_PILOT_MAX_COMPANIES", "10")
)
DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY = int(
    os.environ.get("DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY", "3")
)
BRAVE_SEARCH_RESULT_STORAGE_APPROVED = (
    os.environ.get("BRAVE_SEARCH_RESULT_STORAGE_APPROVED", "false").casefold() == "true"
)
BRAVE_SEARCH_RESULT_STORAGE_APPROVAL_REFERENCE = os.environ.get(
    "BRAVE_SEARCH_RESULT_STORAGE_APPROVAL_REFERENCE", ""
).strip()
BRAVE_SEARCH_PRICE_CONFIRMED = (
    os.environ.get("BRAVE_SEARCH_PRICE_CONFIRMED", "false").casefold() == "true"
)
BRAVE_SEARCH_PRICE_REFERENCE = os.environ.get(
    "BRAVE_SEARCH_PRICE_REFERENCE", ""
).strip()
BCE_OPEN_DATA_REUSE_APPROVED = (
    os.environ.get("BCE_OPEN_DATA_REUSE_APPROVED", "false").casefold() == "true"
)
BCE_OPEN_DATA_REUSE_APPROVAL_REFERENCE = os.environ.get(
    "BCE_OPEN_DATA_REUSE_APPROVAL_REFERENCE", ""
).strip()


def _optional_positive_decimal(name: str) -> Decimal | None:
    value = os.environ.get(name, "").strip()
    if not value:
        return None
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise RuntimeError(f"{name} must be a positive decimal.") from exc
    if not parsed.is_finite() or parsed <= 0:
        raise RuntimeError(f"{name} must be a positive decimal.")
    return parsed


BRAVE_SEARCH_PRICE_PER_1000_USD = _optional_positive_decimal(
    "BRAVE_SEARCH_PRICE_PER_1000_USD"
)
BRAVE_PILOT_MAX_BUDGET_USD = _optional_positive_decimal("BRAVE_PILOT_MAX_BUDGET_USD")
if (
    min(
        DISCOVERY_PILOT_MAX_BRAVE_REQUESTS,
        DISCOVERY_PILOT_MAX_CANDIDATES,
        DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES,
        DISCOVERY_PILOT_MAX_HTTP_REQUESTS,
        DISCOVERY_PILOT_MAX_COMPANIES,
        DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY,
    )
    < 1
):
    raise RuntimeError("Discovery pilot limits must be positive.")
if (
    DISCOVERY_PILOT_MAX_BRAVE_REQUESTS > 6
    or DISCOVERY_PILOT_MAX_CANDIDATES > 15
    or DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES > 30
    or DISCOVERY_PILOT_MAX_HTTP_REQUESTS > 30
    or DISCOVERY_PILOT_MAX_COMPANIES > 10
    or DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY > 3
):
    raise RuntimeError(
        "Discovery pilot limits cannot exceed 6 requests, 15 candidates, "
        "30 enrichment pages, 30 HTTP requests, 10 companies, or 3 pages per "
        "company."
    )
DISCOVERY_WORKER_QUEUES = tuple(
    queue.strip().casefold()
    for queue in os.environ.get(
        "DISCOVERY_WORKER_QUEUES",
        "discovery,research",
    ).split(",")
    if queue.strip()
)
RETENTION_PURGE_BEAT_ENABLED = (
    os.environ.get("RETENTION_PURGE_BEAT_ENABLED", "false").casefold() == "true"
)
RETENTION_PURGE_BATCH_SIZE = int(os.environ.get("RETENTION_PURGE_BATCH_SIZE", "100"))
if RETENTION_PURGE_BATCH_SIZE < 1:
    raise RuntimeError("RETENTION_PURGE_BATCH_SIZE must be positive.")
WEBSITE_ENRICHMENT_ENABLED = (
    os.environ.get("WEBSITE_ENRICHMENT_ENABLED", "false").lower() == "true"
)
WEBSITE_RECURSIVE_CRAWL_ENABLED = (
    os.environ.get("WEBSITE_RECURSIVE_CRAWL_ENABLED", "false").lower() == "true"
)
DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED = (
    os.environ.get("DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED", "false").lower() == "true"
)
WEBSITE_ENRICHMENT_ALLOWED_DOMAINS = tuple(
    domain.strip().casefold().rstrip(".")
    for domain in os.environ.get("WEBSITE_ENRICHMENT_ALLOWED_DOMAINS", "").split(",")
    if domain.strip()
)
WEBSITE_TERMS_APPROVAL_REFERENCES = {}
for _approval in os.environ.get("WEBSITE_TERMS_APPROVAL_REFERENCES", "").split(","):
    if not _approval.strip():
        continue
    if "=" not in _approval:
        raise RuntimeError(
            "WEBSITE_TERMS_APPROVAL_REFERENCES entries must use domain=reference."
        )
    _domain, _reference = _approval.split("=", 1)
    if not _domain.strip() or not _reference.strip():
        raise RuntimeError(
            "WEBSITE_TERMS_APPROVAL_REFERENCES entries need a domain and reference."
        )
    normalized_domain = _domain.strip().casefold().rstrip(".")
    if normalized_domain.startswith("www."):
        normalized_domain = normalized_domain[4:]
    WEBSITE_TERMS_APPROVAL_REFERENCES[normalized_domain] = _reference.strip()
WEBSITE_AUTO_DOMAIN_ADMISSION_POLICY_REFERENCE = os.environ.get(
    "WEBSITE_AUTO_DOMAIN_ADMISSION_POLICY_REFERENCE", ""
).strip()
WEBSITE_ENRICHMENT_CONNECT_TIMEOUT = float(
    os.environ.get("WEBSITE_ENRICHMENT_CONNECT_TIMEOUT", "3")
)
WEBSITE_ENRICHMENT_READ_TIMEOUT = float(
    os.environ.get("WEBSITE_ENRICHMENT_READ_TIMEOUT", "5")
)
WEBSITE_ENRICHMENT_MAX_RESPONSE_BYTES = int(
    os.environ.get("WEBSITE_ENRICHMENT_MAX_RESPONSE_BYTES", "1048576")
)
WEBSITE_ENRICHMENT_MAX_DECOMPRESSED_BYTES = int(
    os.environ.get("WEBSITE_ENRICHMENT_MAX_DECOMPRESSED_BYTES", "4194304")
)
WEBSITE_ENRICHMENT_MAX_REDIRECTS = int(
    os.environ.get("WEBSITE_ENRICHMENT_MAX_REDIRECTS", "5")
)
WEBSITE_ENRICHMENT_MAX_PAGES_PER_DOMAIN = int(
    os.environ.get("WEBSITE_ENRICHMENT_MAX_PAGES_PER_DOMAIN", "5")
)
WEBSITE_ENRICHMENT_USER_AGENT = os.environ.get(
    "WEBSITE_ENRICHMENT_USER_AGENT", "HiveLabEnrichmentBot/1.0"
)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}
