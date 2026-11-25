from collections.abc import Iterable
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.discovery.models import SourceRetentionPolicy

SIMULATED_SOURCE_KEYS = frozenset(
    {
        "simulated",
        "simulated-web-search",
        "simulated-company-source",
        "simulated_website",
    }
)
CANDIDATE_RETENTION_CATEGORIES = (
    "search_results",
    "result_urls",
    "result_titles",
    "result_excerpts",
    "fingerprints",
    "technical_metadata",
    "audit_metadata",
)
WEBSITE_RETENTION_CATEGORIES = (
    "source_records",
    "page_content",
    "facts",
    "signals",
    "signal_evidence",
    "technical_metadata",
    "audit_metadata",
)
WEBSITE_SOURCE_RECORD_CATEGORIES = (
    "source_records",
    "facts",
    "signal_evidence",
)
WEBSITE_CANDIDATE_RETENTION_CATEGORIES = ("signals",)
BCE_RETENTION_CATEGORIES = (
    "source_records",
    "fingerprints",
    "company_data",
    "technical_metadata",
    "audit_metadata",
)
BCE_SOURCE_RECORD_CATEGORIES = (
    "source_records",
    "fingerprints",
    "company_data",
)
RETENTION_FIELDS = {
    "search_results": "search_results_retention_days",
    "result_urls": "result_urls_retention_days",
    "result_titles": "result_titles_retention_days",
    "result_excerpts": "result_excerpts_retention_days",
    "fingerprints": "fingerprints_retention_days",
    "source_records": "source_records_retention_days",
    "page_content": "page_content_retention_days",
    "facts": "facts_retention_days",
    "signals": "signals_retention_days",
    "signal_evidence": "signal_evidence_retention_days",
    "company_data": "company_data_retention_days",
    "technical_metadata": "technical_metadata_retention_days",
    "audit_metadata": "audit_metadata_retention_days",
}
SOURCE_RECORD_CATEGORIES = {
    "website": WEBSITE_RETENTION_CATEGORIES,
    "bce-csv": BCE_RETENTION_CATEGORIES,
}
SOURCE_RECORD_EXPIRY_CATEGORIES = {
    "website": WEBSITE_SOURCE_RECORD_CATEGORIES,
    "bce-csv": BCE_SOURCE_RECORD_CATEGORIES,
}


class SourceRetentionError(PermissionError):
    pass


def require_brave_storage_approval() -> None:
    if (
        not settings.BRAVE_SEARCH_RESULT_STORAGE_APPROVED
        or not settings.BRAVE_SEARCH_RESULT_STORAGE_APPROVAL_REFERENCE
    ):
        raise SourceRetentionError(
            "Brave Search result storage has no explicit contractual approval."
        )


def require_bce_open_data_reuse_approval() -> None:
    if (
        not settings.BCE_OPEN_DATA_REUSE_APPROVED
        or not settings.BCE_OPEN_DATA_REUSE_APPROVAL_REFERENCE
    ):
        raise SourceRetentionError(
            "BCE Open Data reuse has no explicit license-acceptance reference."
        )


def source_key_for_record(source_type: str) -> str:
    if source_type == "bce_csv":
        return "bce-csv"
    return source_type.casefold()


def source_type_for_key(source_key: str) -> str:
    if source_key == "bce-csv":
        return "bce_csv"
    return source_key


def get_approved_policy(
    source_key: str,
    categories: Iterable[str],
) -> SourceRetentionPolicy:
    source_key = source_key.strip().casefold()
    if source_key in SIMULATED_SOURCE_KEYS:
        raise SourceRetentionError(
            "Synthetic sources do not use externally approved retention policies."
        )
    try:
        policy = SourceRetentionPolicy.objects.get(source_key=source_key)
    except SourceRetentionPolicy.DoesNotExist as exc:
        raise SourceRetentionError(
            f"No approved retention policy exists for source {source_key!r}."
        ) from exc
    if not policy.approved or not policy.approval_reference.strip():
        raise SourceRetentionError(
            f"Retention policy for source {source_key!r} is not approved."
        )
    if policy.approved_at is None or policy.approved_by_id is None:
        raise SourceRetentionError(
            f"Retention policy approval for source {source_key!r} is not audited."
        )
    missing = []
    for category in categories:
        field = RETENTION_FIELDS.get(category)
        if field is None:
            raise ValueError(f"Unknown retention category: {category!r}")
        days = getattr(policy, field)
        if days is None or days < 1:
            missing.append(category)
    if missing:
        raise SourceRetentionError(
            f"Retention periods are not approved for {source_key!r}: "
            + ", ".join(sorted(missing))
            + "."
        )
    return policy


def retention_expiry(
    policy: SourceRetentionPolicy,
    categories: Iterable[str],
    *,
    start=None,
):
    start = start or timezone.now()
    days = [getattr(policy, RETENTION_FIELDS[category]) for category in categories]
    if not days or any(value is None or value < 1 for value in days):
        raise ValidationError("All retained data categories need an approved period.")
    return start + timedelta(days=min(days))
