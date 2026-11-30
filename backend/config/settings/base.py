import json
import os
import re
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
ODOO_URL = os.environ.get("ODOO_URL", "")
ODOO_DATABASE = os.environ.get("ODOO_DATABASE", "")
ODOO_API_KEY = os.environ.get("ODOO_API_KEY", "")
ODOO_TIMEOUT_SECONDS = float(os.environ.get("ODOO_TIMEOUT_SECONDS", "15"))
ODOO_EXPORT_ENABLED = os.environ.get("ODOO_EXPORT_ENABLED", "false").lower() == "true"
ODOO_AGENT_TAG = os.environ.get("ODOO_AGENT_TAG", "AI Sales Agent")
ODOO_EMAIL_LANGUAGE = os.environ.get("ODOO_EMAIL_LANGUAGE", "")
ODOO_SIGNATURE = os.environ.get("ODOO_SIGNATURE", "")
ODOO_TEAM_ID = os.environ.get("ODOO_TEAM_ID", "")
ODOO_SALES_USER_ID = os.environ.get("ODOO_SALES_USER_ID", "")
ODOO_CAMPAIGN_TAGS = json.loads(
    os.environ.get(
        "ODOO_CAMPAIGN_TAGS", '{"retail":"Retail","industry":"Industry","odoo":"Odoo"}'
    )
)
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
DISCOVERY_FIT_SCORE_THRESHOLD = int(
    os.environ.get("DISCOVERY_FIT_SCORE_THRESHOLD", "60")
)
if not 0 <= DISCOVERY_FIT_SCORE_THRESHOLD <= 100:
    raise RuntimeError("DISCOVERY_FIT_SCORE_THRESHOLD must be between 0 and 100.")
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


def _nonnegative_decimal(name: str, default: str) -> Decimal:
    value = os.environ.get(name, default).strip()
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise RuntimeError(f"{name} must be a non-negative decimal.") from exc
    if not parsed.is_finite() or parsed < 0:
        raise RuntimeError(f"{name} must be a non-negative decimal.")
    return parsed


BRAVE_SEARCH_PRICE_PER_1000_USD = _optional_positive_decimal(
    "BRAVE_SEARCH_PRICE_PER_1000_USD"
)
BRAVE_PILOT_MAX_BUDGET_USD = _optional_positive_decimal("BRAVE_PILOT_MAX_BUDGET_USD")
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "mock").strip().casefold()
DISCOVERY_BCE_ARCHIVE = os.environ.get("DISCOVERY_BCE_ARCHIVE", "/data/bce.zip")
if LLM_PROVIDER not in {"mock", "ollama", "openai_compatible"}:
    raise RuntimeError("LLM_PROVIDER must be mock, ollama, or openai_compatible.")
LLM_MODEL = os.environ.get("LLM_MODEL", "mock-v1").strip()
if not LLM_MODEL or len(LLM_MODEL) > 128:
    raise RuntimeError("LLM_MODEL must contain 1 to 128 characters.")
LLM_OUTPUT_LANGUAGE = os.environ.get("LLM_OUTPUT_LANGUAGE", "en").strip()
if not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", LLM_OUTPUT_LANGUAGE):
    raise RuntimeError("LLM_OUTPUT_LANGUAGE must be a valid language tag.")
LLM_MAX_TOKENS_PER_COMPANY = int(os.environ.get("LLM_MAX_TOKENS_PER_COMPANY", "16384"))
LLM_MAX_OUTPUT_TOKENS = int(os.environ.get("LLM_MAX_OUTPUT_TOKENS", "2048"))
LLM_MAX_BUDGET_USD_PER_RUN = _nonnegative_decimal("LLM_MAX_BUDGET_USD_PER_RUN", "0")
LLM_HTTP_TIMEOUT_SECONDS = float(os.environ.get("LLM_HTTP_TIMEOUT_SECONDS", "30"))
if LLM_MAX_TOKENS_PER_COMPANY < 256:
    raise RuntimeError("LLM_MAX_TOKENS_PER_COMPANY must be at least 256.")
if LLM_MAX_OUTPUT_TOKENS < 256:
    raise RuntimeError("LLM_MAX_OUTPUT_TOKENS must be at least 256.")
if LLM_HTTP_TIMEOUT_SECONDS <= 0:
    raise RuntimeError("LLM_HTTP_TIMEOUT_SECONDS must be positive.")
LLM_OLLAMA_BASE_URL = os.environ.get(
    "LLM_OLLAMA_BASE_URL", "http://host.docker.internal:11434"
).strip()
LLM_OLLAMA_API_MODE = os.environ.get("LLM_OLLAMA_API_MODE", "native").strip().casefold()
if LLM_OLLAMA_API_MODE not in {"native", "openai_compatible"}:
    raise RuntimeError("LLM_OLLAMA_API_MODE must be native or openai_compatible.")
LLM_OLLAMA_THINK = os.environ.get("LLM_OLLAMA_THINK", "false").strip().casefold()
if LLM_OLLAMA_THINK not in {"auto", "true", "false"}:
    raise RuntimeError("LLM_OLLAMA_THINK must be auto, true, or false.")
LLM_OPENAI_COMPATIBLE_BASE_URL = os.environ.get(
    "LLM_OPENAI_COMPATIBLE_BASE_URL", ""
).strip()
LLM_OPENAI_COMPATIBLE_API_KEY = os.environ.get(
    "LLM_OPENAI_COMPATIBLE_API_KEY", ""
).strip()
try:
    _llm_pricing_input = json.loads(os.environ.get("LLM_MODEL_PRICING_JSON", "{}"))
except json.JSONDecodeError as exc:
    raise RuntimeError("LLM_MODEL_PRICING_JSON must be valid JSON.") from exc
if not isinstance(_llm_pricing_input, dict):
    raise RuntimeError("LLM_MODEL_PRICING_JSON must be a JSON object.")
LLM_MODEL_PRICING = {}
for _model_key, _model_rates in _llm_pricing_input.items():
    if (
        not isinstance(_model_key, str)
        or ":" not in _model_key
        or not isinstance(_model_rates, dict)
    ):
        raise RuntimeError(
            "LLM_MODEL_PRICING_JSON keys must be provider:model objects."
        )
    try:
        _input_rate = Decimal(str(_model_rates["input_usd_per_1m_tokens"]))
        _output_rate = Decimal(str(_model_rates["output_usd_per_1m_tokens"]))
    except (KeyError, InvalidOperation) as exc:
        raise RuntimeError(
            "Each LLM model price needs input and output USD per 1M tokens."
        ) from exc
    if (
        not _input_rate.is_finite()
        or not _output_rate.is_finite()
        or _input_rate <= 0
        or _output_rate <= 0
    ):
        raise RuntimeError("LLM model prices must be positive decimals.")
    LLM_MODEL_PRICING[_model_key] = {
        "input_usd_per_1m_tokens": _input_rate,
        "output_usd_per_1m_tokens": _output_rate,
    }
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
    "loggers": {
        "httpx": {"level": "WARNING"},
        "httpcore": {"level": "WARNING"},
    },
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}
