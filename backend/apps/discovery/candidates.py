import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.enterprise_number import normalize_enterprise_number
from apps.companies.models import Company
from apps.companies.services import CompanyService
from apps.discovery.models import DiscoveryCandidate, DiscoveryPilotUsage
from apps.discovery.pilot_limits import lock_brave_pilot_budget
from apps.discovery.retention import (
    CANDIDATE_RETENTION_CATEGORIES,
    SIMULATED_SOURCE_KEYS,
    get_approved_policy,
    require_brave_storage_approval,
    retention_expiry,
)
from apps.discovery.schemas import SearchOrigin, SearchResult
from apps.discovery.services import normalize_domain, normalize_text

CONTACT_DETAILS_RE = re.compile(
    r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"
    r"|\+?\d[\d ()./-]{7,}\d"
)
BCE_NUMBER_RE = re.compile(
    r"(?i)(?:\b(?:BCE|KBO|TVA|VAT)\b\s*[:#-]?\s*|\bBE\s*)"
    r"((?:\d[ .-]?){9}\d)"
)
NAME_SEPARATOR_RE = re.compile(r"\s+(?:\||—|–|-)\s+")
LOCATION_PATTERNS = (
    (re.compile(r"\b(?:wallonia|wallonie|wallon)\b", re.I), "wallonia"),
    (re.compile(r"\b(?:brussels|bruxelles|brussel)\b", re.I), "brussels"),
    (re.compile(r"\b(?:flanders|flandre|vlaanderen)\b", re.I), "flanders"),
)
SENSITIVE_QUERY_KEYS = frozenset(
    {
        "accesstoken",
        "apikey",
        "auth",
        "authorization",
        "password",
        "secret",
        "session",
        "sessionid",
        "token",
        "user",
        "userid",
        "username",
    }
)


class CandidateReviewError(ValueError):
    pass


def persist_search_candidates(
    *,
    agent_run: AgentRun,
    results: tuple[SearchResult, ...],
) -> dict[str, int]:
    external_results = [
        result
        for result in results
        if result.provenance.source_key not in SIMULATED_SOURCE_KEYS
    ]
    if external_results:
        if any(result.provenance.source_key == "brave" for result in external_results):
            require_brave_storage_approval()
        raise CandidateReviewError(
            "Search-provider results cannot be persisted; inspect the original "
            "website page and retain only authorized source evidence."
        )

    created_count = 0
    duplicate_count = 0
    limit_reached = False
    for result in results:
        origins_by_campaign: dict[str, list[SearchOrigin]] = {}
        for origin in result.origins:
            origins_by_campaign.setdefault(origin.campaign, []).append(origin)
        for campaign_segment, origins in origins_by_campaign.items():
            campaign = Campaign.objects.get(segment=campaign_segment)
            origin = origins[0]
            fingerprint = candidate_fingerprint(
                campaign_segment=campaign_segment,
                source_url=str(result.url),
                source_key=result.provenance.source_key,
            )
            data = _candidate_data(
                agent_run=agent_run,
                campaign=campaign,
                result=result,
                origin=origin,
                origins=origins,
                fingerprint=fingerprint,
            )
            with transaction.atomic():
                pilot_budget = (
                    lock_brave_pilot_budget()
                    if result.provenance.source_key == "brave"
                    else None
                )
                DiscoveryPilotUsage.objects.get_or_create(agent_run=agent_run)
                usage = DiscoveryPilotUsage.objects.select_for_update().get(
                    agent_run=agent_run
                )
                existing = DiscoveryCandidate.objects.filter(
                    fingerprint=fingerprint
                ).first()
                if (
                    existing is not None
                    and existing.retention_expires_at is not None
                    and existing.retention_expires_at <= timezone.now()
                ):
                    existing.delete()
                    existing = None
                if existing is not None:
                    duplicate_count += 1
                    continue
                candidate_limit = min(settings.DISCOVERY_PILOT_MAX_CANDIDATES, 15)
                if usage.candidates_retained >= candidate_limit or (
                    pilot_budget is not None
                    and pilot_budget.candidates_retained >= candidate_limit
                ):
                    limit_reached = True
                    break
                try:
                    with transaction.atomic():
                        DiscoveryCandidate.objects.create(**data)
                except IntegrityError:
                    if DiscoveryCandidate.objects.filter(
                        fingerprint=fingerprint
                    ).exists():
                        duplicate_count += 1
                        continue
                    raise
                usage.candidates_retained += 1
                usage.save(update_fields=["candidates_retained", "updated_at"])
                if pilot_budget is not None:
                    pilot_budget.candidates_retained += 1
                    pilot_budget.save(
                        update_fields=["candidates_retained", "updated_at"]
                    )
                created_count += 1
            if limit_reached:
                break
        if limit_reached:
            break

    return {
        "created": created_count,
        "duplicates": duplicate_count,
        "limit_reached": int(limit_reached),
    }


def candidate_fingerprint(
    *,
    campaign_segment: str,
    source_url: str,
    source_key: str = "",
) -> str:
    canonical_url = _canonical_source_url(source_url)
    return hashlib.sha256(
        f"{campaign_segment}|{source_key}|{canonical_url}".encode()
    ).hexdigest()


def _candidate_data(
    *,
    agent_run: AgentRun,
    campaign: Campaign,
    result: SearchResult,
    origin: SearchOrigin,
    origins: list[SearchOrigin],
    fingerprint: str,
) -> dict[str, object]:
    source_key = result.provenance.source_key
    expires_at = None
    if source_key not in SIMULATED_SOURCE_KEYS:
        policy = get_approved_policy(source_key, CANDIDATE_RETENTION_CATEGORIES)
        expires_at = retention_expiry(
            policy,
            CANDIDATE_RETENTION_CATEGORIES,
            start=result.provenance.retrieved_at,
        )

    text = f"{result.title} {result.excerpt}"
    proposed_number, bce_conflict = _extract_enterprise_number(text)
    source_domain = normalize_domain(str(result.url))
    proposed_name = _extract_company_name(result.title)
    proposed_location = _extract_location(text)
    matched_company, status, match_reason = _propose_match(
        enterprise_number=proposed_number,
        source_domain=source_domain,
        proposed_name=proposed_name,
        proposed_location=proposed_location,
        bce_conflict=bce_conflict,
    )
    source_metadata = {
        "external_id": result.provenance.external_id,
        "retrieved_at": result.provenance.retrieved_at.isoformat(),
        "relevance_score": result.relevance_score,
        "queries": list(dict.fromkeys(item.query for item in origins)),
    }
    return {
        "agent_run": agent_run,
        "campaign": campaign,
        "source_key": source_key,
        "source_external_id": result.provenance.external_id,
        "source_url": _canonical_source_url(str(result.url)),
        "source_domain": source_domain,
        "title": _redact_contact_details(result.title),
        "excerpt": _redact_contact_details(result.excerpt),
        "proposed_name": proposed_name,
        "proposed_enterprise_number": proposed_number or "",
        "proposed_location": proposed_location,
        "query": origin.query,
        "region": origin.region.value,
        "language": origin.language.value,
        "discovered_at": result.provenance.retrieved_at,
        "retention_expires_at": expires_at,
        "review_status": status,
        "matched_company": matched_company,
        "match_reason": match_reason,
        "provenance_metadata": source_metadata,
        "fingerprint": fingerprint,
    }


def _propose_match(
    *,
    enterprise_number: str | None,
    source_domain: str,
    proposed_name: str,
    proposed_location: str,
    bce_conflict: bool,
) -> tuple[Company | None, str, str]:
    domain_matches = _companies_for_domain(source_domain)
    if bce_conflict:
        return (
            None,
            DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
            "More than one valid enterprise number was found in the result.",
        )

    bce_match = CompanyService.find_existing_company(enterprise_number)
    if bce_match is not None:
        if domain_matches and all(item.pk != bce_match.pk for item in domain_matches):
            return (
                None,
                DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
                (
                    "The explicit BCE number and result domain point to "
                    "different companies."
                ),
            )
        return (
            bce_match,
            DiscoveryCandidate.ReviewStatus.PENDING,
            "Exact valid BCE number matches an existing company.",
        )
    if enterprise_number and domain_matches:
        return (
            None,
            DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
            "The explicit BCE number conflicts with a company using this domain.",
        )
    if enterprise_number:
        exact_matches = list(
            Company.objects.filter(
                name__iexact=proposed_name,
                region__iexact=proposed_location,
            )[:2]
        )
        if exact_matches:
            return (
                None,
                DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
                "The explicit BCE number conflicts with an exact "
                "name and region match.",
            )
        return (
            None,
            DiscoveryCandidate.ReviewStatus.PENDING,
            "Valid BCE number was not found in the company registry; "
            "human review required.",
        )
    if len(domain_matches) == 1:
        return (
            domain_matches[0],
            DiscoveryCandidate.ReviewStatus.PENDING,
            "Result domain exactly matches one existing company domain.",
        )
    if len(domain_matches) > 1:
        return (
            None,
            DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
            "Result domain is associated with multiple existing companies.",
        )

    if proposed_name and proposed_location:
        exact_matches = list(
            Company.objects.filter(
                name__iexact=proposed_name,
                region__iexact=proposed_location,
            )[:2]
        )
        if len(exact_matches) == 1:
            return (
                exact_matches[0],
                DiscoveryCandidate.ReviewStatus.PENDING,
                "Exact company name and region match; human confirmation required.",
            )
        if len(exact_matches) > 1:
            return (
                None,
                DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
                "Exact name and region match more than one company.",
            )

    return (
        None,
        DiscoveryCandidate.ReviewStatus.PENDING,
        "No sufficiently reliable existing-company match was found.",
    )


def _companies_for_domain(domain: str) -> list[Company]:
    if not domain:
        return []
    matches = []
    candidates = Company.objects.filter(
        Q(domain__iexact=domain)
        | Q(domain__iexact=f"www.{domain}")
        | Q(website__icontains=domain)
    ).only("id", "name", "domain", "website", "enterprise_number", "region")
    for company in candidates:
        company_domains = {
            normalize_domain(company.domain),
            normalize_domain(company.website),
        }
        if domain in company_domains:
            matches.append(company)
    return matches


def _extract_enterprise_number(text: str) -> tuple[str | None, bool]:
    valid_numbers = set()
    for match in BCE_NUMBER_RE.finditer(text):
        raw_number = re.sub(r"[ .-]", "", match.group(1))
        try:
            valid_numbers.add(normalize_enterprise_number(raw_number))
        except ValidationError:
            continue
    if len(valid_numbers) > 1:
        return None, True
    return (next(iter(valid_numbers)), False) if valid_numbers else (None, False)


def _extract_company_name(title: str) -> str:
    parts = NAME_SEPARATOR_RE.split(title.strip(), maxsplit=1)
    if len(parts) != 2:
        return ""
    name = parts[0].strip(" -|—–")
    if (
        not name
        or len(name) > 255
        or normalize_text(name)
        in {
            "home",
            "search",
            "results",
            "company",
        }
    ):
        return ""
    return name


def _extract_location(text: str) -> str:
    for pattern, location in LOCATION_PATTERNS:
        if pattern.search(text):
            return location
    return ""


def _redact_contact_details(value: str) -> str:
    return CONTACT_DETAILS_RE.sub("[contact redacted]", value)


def _canonical_source_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme.casefold() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise CandidateReviewError("Search result URL is not safe to retain.")
    host = (parsed.hostname or "").casefold().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    port = parsed.port
    netloc = host
    if port is not None and not (
        (parsed.scheme.casefold() == "https" and port == 443)
        or (parsed.scheme.casefold() == "http" and port == 80)
    ):
        netloc = f"{host}:{port}"
    query = urlencode(
        sorted(
            (key, item)
            for key, item in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_")
            and key.casefold() not in {"gclid", "fbclid"}
            and not _is_sensitive_query_key(key)
        )
    )
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.casefold(), netloc, path, query, ""))


def _is_sensitive_query_key(key: str) -> bool:
    normalized_key = re.sub(r"[^a-z0-9]", "", key.casefold())
    return normalized_key in SENSITIVE_QUERY_KEYS or normalized_key.startswith(
        ("email", "phone", "telephone", "mobile", "contact")
    )


def review_candidate(
    *,
    candidate_id: str,
    action: str,
    reviewer=None,
) -> tuple[DiscoveryCandidate, Company | None]:
    with transaction.atomic():
        candidate = DiscoveryCandidate.objects.select_for_update().get(pk=candidate_id)
        if action == DiscoveryCandidate.ReviewStatus.ACCEPTED:
            company = _accept_candidate(candidate)
        elif action in {
            DiscoveryCandidate.ReviewStatus.REJECTED,
            DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
        }:
            if candidate.review_status == DiscoveryCandidate.ReviewStatus.ACCEPTED:
                raise CandidateReviewError("An accepted candidate cannot be changed.")
            if candidate.review_status == DiscoveryCandidate.ReviewStatus.REJECTED:
                if action == DiscoveryCandidate.ReviewStatus.REJECTED:
                    return candidate, None
                raise CandidateReviewError("A rejected candidate cannot be reopened.")
            candidate.review_status = action
            company = candidate.matched_company
        else:
            raise CandidateReviewError(f"Unsupported review action: {action!r}.")

        candidate.reviewed_at = timezone.now()
        candidate.reviewed_by = (
            reviewer if getattr(reviewer, "is_authenticated", False) else None
        )
        candidate.save(
            update_fields=[
                "matched_company",
                "review_status",
                "reviewed_at",
                "reviewed_by",
                "updated_at",
            ]
        )
        return candidate, company


def _accept_candidate(candidate: DiscoveryCandidate) -> Company:
    if candidate.review_status == DiscoveryCandidate.ReviewStatus.ACCEPTED:
        if candidate.matched_company is None:
            raise CandidateReviewError("Accepted candidate has no linked company.")
        return candidate.matched_company
    if candidate.review_status == DiscoveryCandidate.ReviewStatus.REJECTED:
        raise CandidateReviewError("A rejected candidate cannot be accepted.")
    if not candidate.proposed_name.strip():
        raise CandidateReviewError(
            "Add a proposed company name before accepting this candidate."
        )

    enterprise_number = None
    if candidate.proposed_enterprise_number:
        try:
            enterprise_number = normalize_enterprise_number(
                candidate.proposed_enterprise_number
            )
        except ValidationError as exc:
            raise CandidateReviewError("The proposed BCE number is invalid.") from exc

    domain = normalize_domain(candidate.proposed_company_domain)
    identities = [candidate.fingerprint]
    if domain:
        identities.append(f"domain:{domain}")
    if enterprise_number:
        identities.append(f"bce:{enterprise_number}")
    _lock_company_identity(*identities)
    if candidate.matched_company_id:
        company = candidate.matched_company
        if (
            enterprise_number
            and company.enterprise_number
            and company.enterprise_number != enterprise_number
        ):
            raise CandidateReviewError(
                "The proposed BCE number conflicts with the matched company."
            )
        if domain:
            domain_matches = _companies_for_domain(domain)
            if any(item.pk != company.pk for item in domain_matches):
                raise CandidateReviewError(
                    "The proposed company domain belongs to a different company."
                )
            current_domains = {
                normalize_domain(company.domain),
                normalize_domain(company.website),
            } - {""}
            if domain not in current_domains:
                if current_domains:
                    raise CandidateReviewError(
                        "The matched company already has a different domain."
                    )
                company.domain = domain
                try:
                    company.full_clean()
                except ValidationError as exc:
                    raise CandidateReviewError(
                        "The proposed company domain is invalid."
                    ) from exc
                company.save(update_fields=["domain", "updated_at"])
        return _mark_accepted(candidate, company)

    if enterprise_number:
        company = CompanyService.find_existing_company(enterprise_number)
        if company is not None:
            if (
                domain
                and _companies_for_domain(domain)
                and all(item.pk != company.pk for item in _companies_for_domain(domain))
            ):
                raise CandidateReviewError(
                    "The proposed BCE number and company domain conflict."
                )
            return _mark_accepted(candidate, company)

    domain_matches = _companies_for_domain(domain)
    if domain and len(domain_matches) > 1:
        raise CandidateReviewError(
            "The proposed company domain is shared; select a company manually."
        )
    if domain_matches:
        company = domain_matches[0]
        if (
            enterprise_number
            and company.enterprise_number
            and company.enterprise_number != enterprise_number
        ):
            raise CandidateReviewError(
                "The proposed BCE number conflicts with the domain match."
            )
        return _mark_accepted(candidate, company)

    attributes = (
        {"region": candidate.proposed_location} if candidate.proposed_location else {}
    )
    if domain:
        attributes["domain"] = domain
    try:
        company = CompanyService.create_or_update_company(
            name=candidate.proposed_name.strip(),
            enterprise_number=enterprise_number,
            **attributes,
        )
    except ValidationError as exc:
        raise CandidateReviewError("The proposed company data is invalid.") from exc
    return _mark_accepted(candidate, company)


def _mark_accepted(
    candidate: DiscoveryCandidate,
    company: Company,
) -> Company:
    candidate.matched_company = company
    candidate.review_status = DiscoveryCandidate.ReviewStatus.ACCEPTED
    return company


def _lock_company_identity(*identities: str) -> None:
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        for identity in sorted(set(identities)):
            key = int.from_bytes(
                hashlib.sha256(identity.casefold().encode()).digest()[:8],
                byteorder="big",
                signed=True,
            )
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])
