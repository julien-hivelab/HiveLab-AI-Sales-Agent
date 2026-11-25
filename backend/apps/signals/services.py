import hashlib
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from urllib.parse import urlsplit

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from pydantic import ValidationError as PydanticValidationError

from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.models import SourceRecord
from apps.discovery.retention import (
    SIMULATED_SOURCE_KEYS,
    get_approved_policy,
    retention_expiry,
    source_key_for_record,
)
from apps.signals.models import CompanySignal
from apps.signals.schemas import CampaignSignalConfig, CampaignSignalRule

EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s()./-]{7,}\d)(?!\w)")
PERSON_TITLE_RE = re.compile(
    r"\b(?:mr|mrs|ms|miss|mme|m(?:me|lle)|dr|dhr|mevr)\.?\s+"
    r"[A-ZÀ-ÖØ-Þ][\wÀ-öø-ÿ'-]+",
    re.IGNORECASE,
)
NAME_PAIR_RE = re.compile(
    r"\b[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'-]{1,}\s+[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'-]{1,}\b"
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_EVIDENCE_LENGTH = 1000


class SignalConfigurationError(ValueError):
    pass


class SignalEvidenceError(ValueError):
    pass


@dataclass(frozen=True)
class SignalProcessingReport:
    signals: tuple[CompanySignal, ...]
    stats: dict[str, int]


class SignalDetectionService:
    def process(
        self,
        *,
        company: Company,
        campaign: Campaign,
        source_records: Iterable[SourceRecord] | None = None,
        simulation: bool = False,
        dry_run: bool = False,
    ) -> SignalProcessingReport:
        if not campaign.enabled:
            raise SignalConfigurationError(
                "Cannot detect signals for a disabled campaign."
            )
        rules = _load_rules(campaign)
        if source_records is None:
            source_records = SourceRecord.objects.filter(
                company=company,
                source__source_type=("simulated_website" if simulation else "website"),
                source__enabled=True,
            ).select_related("source")

        stats = {
            "records_read": 0,
            "records_rejected": 0,
            "facts_read": 0,
            "facts_rejected": 0,
            "signals_created": 0,
            "signals_updated": 0,
            "signals_unchanged": 0,
            "signals_rejected_preserved": 0,
            "rejected_preserved": 0,
            "signals_would_create": 0,
            "signals_would_update": 0,
            "signals_would_unchanged": 0,
        }
        processed_signals: dict[str, CompanySignal] = {}

        for record in source_records:
            stats["records_read"] += 1
            if record.company_id != company.pk:
                raise SignalEvidenceError(
                    "A source record belongs to a different company."
                )
            expected_source_type = "simulated_website" if simulation else "website"
            if record.source.source_type != expected_source_type:
                stats["records_rejected"] += 1
                continue
            if (
                record.retention_expires_at is not None
                and record.retention_expires_at <= timezone.now()
            ):
                stats["records_rejected"] += 1
                continue
            if not simulation:
                source_key = source_key_for_record(record.source.source_type)
                if source_key not in SIMULATED_SOURCE_KEYS:
                    try:
                        get_approved_policy(
                            source_key,
                            (
                                "signals",
                                "signal_evidence",
                                "fingerprints",
                                "technical_metadata",
                                "audit_metadata",
                            ),
                        )
                    except PermissionError as exc:
                        raise SignalEvidenceError(str(exc)) from exc
            if not _is_authorized_company_page(
                record,
                company,
                simulation=simulation,
            ):
                stats["records_rejected"] += 1
                continue

            facts = record.metadata.get("facts")
            if not isinstance(facts, list):
                stats["records_rejected"] += 1
                continue
            for fact in facts:
                stats["facts_read"] += 1
                evidence = _usable_fact(fact, record, company)
                if evidence is None:
                    stats["facts_rejected"] += 1
                    continue
                excerpt, published_at = evidence
                for rule in rules:
                    if not _matches_rule(rule, excerpt):
                        continue
                    if dry_run:
                        evidence_hash = hashlib.sha256(
                            excerpt.casefold().encode("utf-8")
                        ).hexdigest()
                        existing = CompanySignal.objects.filter(
                            company=company,
                            campaign=campaign,
                            source_record=record,
                            signal_type=rule.category,
                            evidence_hash=evidence_hash,
                        ).first()
                        if existing is None:
                            status = "would_create"
                        elif existing.verification_status == (
                            CompanySignal.VerificationStatus.REJECTED
                        ):
                            status = "would_unchanged"
                        else:
                            expected_status = (
                                CompanySignal.VerificationStatus.UNVERIFIED
                                if simulation or rule.classification == "mention"
                                else CompanySignal.VerificationStatus.VERIFIED
                            )
                            defaults = {
                                "description": (
                                    f"Observed {rule.category} on an authorized "
                                    f"company page using rule {rule.id}."
                                ),
                                "evidence_excerpt": excerpt,
                                "rule_id": rule.id,
                                "confidence": rule.confidence,
                                "verification_status": expected_status,
                                "observed_at": record.retrieved_at,
                                "published_at": published_at,
                            }
                            status = (
                                "would_update"
                                if any(
                                    getattr(existing, field) != value
                                    for field, value in defaults.items()
                                )
                                else "would_unchanged"
                            )
                        stats[f"signals_{status}"] += 1
                        continue
                    signal, status = _upsert_signal(
                        company=company,
                        campaign=campaign,
                        record=record,
                        rule=rule,
                        excerpt=excerpt,
                        published_at=published_at,
                        simulation=simulation,
                    )
                    stats[f"signals_{status}"] += 1
                    if status == "rejected_preserved":
                        stats["rejected_preserved"] += 1
                    processed_signals[str(signal.pk)] = signal

        return SignalProcessingReport(
            signals=tuple(processed_signals.values()),
            stats=stats,
        )


def _load_rules(campaign: Campaign) -> tuple[CampaignSignalRule, ...]:
    if not isinstance(campaign.filters, dict):
        raise SignalConfigurationError("Campaign filters must be an object.")
    signal_config = campaign.filters.get("signals", {})
    if not isinstance(signal_config, dict):
        raise SignalConfigurationError(
            "Campaign signal configuration must be an object."
        )
    try:
        config = CampaignSignalConfig.model_validate(signal_config)
    except PydanticValidationError as exc:
        raise SignalConfigurationError(
            f"Invalid signal configuration for campaign {campaign.segment!r}."
        ) from exc
    return tuple(config.rules)


def _is_authorized_company_page(
    record: SourceRecord,
    company: Company,
    *,
    simulation: bool = False,
) -> bool:
    expected_source_type = "simulated_website" if simulation else "website"
    if record.source.source_type != expected_source_type or not record.source.enabled:
        return False
    if not company.website or not record.url.startswith("https://"):
        return False
    if not _same_site(record.url, str(company.website)):
        return False
    metadata = record.metadata
    if not isinstance(metadata, dict):
        return False
    if metadata.get("verification_status") != "unverified":
        return False
    authorization = metadata.get("crawl_authorization")
    if simulation:
        if authorization != "simulation":
            return False
    elif authorization not in {
        "explicit_domain_allowlist",
        "approved_policy",
    } or not metadata.get("site_terms_approval_reference"):
        return False
    if (
        not SHA256_RE.fullmatch(record.content_hash)
        or metadata.get("content_sha256") != record.content_hash
    ):
        return False
    return True


def _usable_fact(
    fact: object,
    record: SourceRecord,
    company: Company,
) -> tuple[str, datetime | None] | None:
    if not isinstance(fact, dict):
        return None
    if (
        fact.get("verification_status") != "unverified"
        or fact.get("source_url") != record.url
        or not isinstance(fact.get("excerpt"), str)
    ):
        return None
    excerpt = " ".join(unicodedata.normalize("NFKC", fact["excerpt"]).split())
    if not excerpt or len(excerpt) > MAX_EVIDENCE_LENGTH:
        return None
    if EMAIL_RE.search(excerpt) or PHONE_RE.search(excerpt):
        return None
    without_company_name = excerpt
    if company.name:
        without_company_name = re.sub(
            re.escape(company.name),
            "",
            without_company_name,
            flags=re.IGNORECASE,
        )
    if PERSON_TITLE_RE.search(without_company_name) or NAME_PAIR_RE.search(
        without_company_name
    ):
        return None
    published_at = _parse_published_at(
        fact.get("published_at") or record.metadata.get("published_at")
    )
    return excerpt, published_at


def _matches_rule(rule: CampaignSignalRule, excerpt: str) -> bool:
    if any(
        re.search(pattern, excerpt, re.IGNORECASE) for pattern in rule.exclude_patterns
    ):
        return False
    return any(re.search(pattern, excerpt, re.IGNORECASE) for pattern in rule.patterns)


def _upsert_signal(
    *,
    company: Company,
    campaign: Campaign,
    record: SourceRecord,
    rule: CampaignSignalRule,
    excerpt: str,
    published_at: datetime | None,
    simulation: bool = False,
) -> tuple[CompanySignal, str]:
    evidence_hash = hashlib.sha256(excerpt.casefold().encode("utf-8")).hexdigest()
    identity = {
        "company": company,
        "campaign": campaign,
        "source_record": record,
        "signal_type": rule.category,
        "evidence_hash": evidence_hash,
    }
    verification_status = CompanySignal.VerificationStatus.UNVERIFIED
    if not simulation and rule.classification != "mention":
        verification_status = CompanySignal.VerificationStatus.VERIFIED
    retention_expires_at = None
    if not simulation:
        policy = get_approved_policy(
            source_key_for_record(record.source.source_type),
            ("signals",),
        )
        retention_expires_at = retention_expiry(
            policy,
            ("signals",),
            start=record.retrieved_at,
        )
        if (
            record.retention_expires_at is not None
            and record.retention_expires_at < retention_expires_at
        ):
            retention_expires_at = record.retention_expires_at
    defaults = {
        "description": (
            f"Observed {rule.category} on an authorized company page using "
            f"rule {rule.id}."
        ),
        "evidence_excerpt": excerpt,
        "rule_id": rule.id,
        "confidence": rule.confidence,
        "verification_status": verification_status,
        "observed_at": record.retrieved_at,
        "published_at": published_at,
        "retention_expires_at": retention_expires_at,
    }

    with transaction.atomic():
        signal, created = CompanySignal.objects.get_or_create(
            **identity,
            defaults=defaults,
        )
        if created:
            return signal, "created"
        if signal.verification_status == CompanySignal.VerificationStatus.REJECTED:
            return signal, "rejected_preserved"

        changed_fields = [
            field
            for field, value in defaults.items()
            if getattr(signal, field) != value
        ]
        if not changed_fields:
            return signal, "unchanged"
        for field in changed_fields:
            setattr(signal, field, defaults[field])
        signal.save(update_fields=changed_fields)
        return signal, "updated"


def _parse_published_at(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    publication_date = parse_date(value)
    if publication_date is not None:
        return datetime.combine(publication_date, time.min, tzinfo=UTC)
    result = parse_datetime(value)
    if result is None:
        return None
    if timezone.is_naive(result):
        result = timezone.make_aware(result, timezone.get_default_timezone())
    return result


def _same_site(source_url: str, company_url: str) -> bool:
    try:
        source = urlsplit(source_url)
        company = urlsplit(company_url)
        if source.scheme.casefold() != "https" or company.scheme.casefold() not in {
            "http",
            "https",
        }:
            return False
        source_host = _normalized_host(source.hostname or "")
        company_host = _normalized_host(company.hostname or "")
        source_port = source.port or 443
        company_port = company.port or (
            443 if company.scheme.casefold() == "https" else 80
        )
        if company.scheme.casefold() == "http" and company_port == 80:
            company_port = 443
        return source_host == company_host and source_port == company_port
    except ValueError:
        return False


def _normalized_host(host: str) -> str:
    normalized = host.casefold().rstrip(".")
    return normalized[4:] if normalized.startswith("www.") else normalized
