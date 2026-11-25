import hashlib
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, time
from urllib.parse import urlsplit

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.candidates import (
    _extract_enterprise_number,
    _extract_location,
    _propose_match,
)
from apps.discovery.models import (
    DiscoveryCandidate,
    DiscoveryPilotUsage,
    SourceRecord,
)
from apps.discovery.opportunities import OpportunityAssessment, OpportunityDetection
from apps.discovery.pilot_limits import (
    BudgetedSearchProvider,
    PilotLimitReached,
    lock_brave_pilot_budget,
    lock_website_pilot_budget,
    reserve_enrichment_http_request,
    reserve_enrichment_page,
)
from apps.discovery.pilot_queries import (
    BRAVE_PILOT_MAX_QUERIES,
    BRAVE_PILOT_MAX_REQUESTS,
    BRAVE_PILOT_MAX_RESULTS,
    BRAVE_PILOT_PAGE_SIZE,
)
from apps.discovery.retention import (
    WEBSITE_CANDIDATE_RETENTION_CATEGORIES,
    WEBSITE_RETENTION_CATEGORIES,
    WEBSITE_SOURCE_RECORD_CATEGORIES,
    SourceRetentionError,
    get_approved_policy,
    retention_expiry,
)
from apps.discovery.safe_http import WebsiteFetchError
from apps.discovery.schemas import DiscoveryRegion, SearchOrigin, SearchQuery
from apps.discovery.services import normalize_domain
from apps.discovery.web_search import WebSearchReport, WebSearchService
from apps.discovery.website_enrichment import (
    DiscoveredPageEnrichment,
    DiscoveredPageInspection,
    SimulatedDiscoveredWebsiteClient,
    _bce_declared_company_for_domain,
    _normalize_link,
    get_website_data_source,
)

_FOREIGN_LOCATION_RE = re.compile(
    r"\b(?:France|Paris|Nederland|Netherlands|Deutschland|Germany|"
    r"Luxembourg|Luxemburg)\b",
    re.IGNORECASE,
)
_WALLOON_CITY_RE = re.compile(
    r"\b(?:Li[eè]ge|Namur|Charleroi|Mons|Wavre|Arlon)\b",
    re.IGNORECASE,
)
_COMPANY_NAME_SPLIT_RE = re.compile(r"\s+(?:\||—|–|-)\s+")
_GENERIC_COMPANY_NAMES = {
    "about",
    "company",
    "home",
    "news",
    "search",
    "welcome",
}


@dataclass(frozen=True)
class SearchDiscoveryItem:
    url: str
    origins: tuple[SearchOrigin, ...]


@dataclass(frozen=True)
class SearchDiscoveryReport:
    items: tuple[SearchDiscoveryItem, ...]
    stats: dict[str, object]
    provider_name: str


@dataclass(frozen=True)
class CompanyIdentity:
    name: str
    enterprise_number: str | None
    region: str
    domain: str
    matched_company: Company | None
    review_status: str
    match_reason: str
    bce_conflict: bool
    failure_reason: str = ""


@dataclass(frozen=True)
class DiscoveryPipelineReport:
    stats: dict[str, object]
    errors: tuple[dict[str, object], ...]


class SearchDiscovery:
    def discover(
        self,
        *,
        campaigns: list[str],
        regions: list[DiscoveryRegion],
        provider,
        agent_run: AgentRun,
        query_plan: list[SearchQuery] | None = None,
        reserve_budget: bool = True,
    ) -> SearchDiscoveryReport:
        provider_name = getattr(provider, "provider_name", type(provider).__name__)
        request_limit = min(
            settings.WEB_SEARCH_MAX_REQUESTS,
            settings.DISCOVERY_PILOT_MAX_BRAVE_REQUESTS,
            BRAVE_PILOT_MAX_REQUESTS,
        )
        query_limit = min(
            settings.WEB_SEARCH_MAX_QUERIES,
            settings.DISCOVERY_PILOT_MAX_BRAVE_REQUESTS,
            BRAVE_PILOT_MAX_QUERIES,
        )
        result_limit = min(
            settings.WEB_SEARCH_MAX_RESULTS,
            BRAVE_PILOT_MAX_RESULTS,
        )
        if provider_name != "brave" and reserve_budget:
            provider = BudgetedSearchProvider(
                provider,
                agent_run,
                max_requests=request_limit,
            )

        report: WebSearchReport = WebSearchService().search(
            campaign_segments=campaigns,
            regions=regions,
            provider=provider,
            max_queries=query_limit,
            max_requests=request_limit,
            max_results=result_limit,
            page_size=min(settings.WEB_SEARCH_PAGE_SIZE, BRAVE_PILOT_PAGE_SIZE),
            pagination_enabled=False,
            query_plan=query_plan,
            agent_run=agent_run,
        )

        by_url: dict[str, list[SearchOrigin]] = {}
        invalid_urls = 0
        for result in report.results:
            try:
                canonical_url = _normalize_link(str(result.url), str(result.url))
            except ValueError:
                invalid_urls += 1
                continue
            origins = by_url.setdefault(canonical_url, [])
            for origin in result.origins:
                if origin not in origins:
                    origins.append(origin)

        items = tuple(
            SearchDiscoveryItem(url=url, origins=tuple(origins))
            for url, origins in by_url.items()
        )
        stats = dict(report.stats)
        stats["unsafe_urls"] = invalid_urls
        stats["search_urls_discovered"] = len(items)
        return SearchDiscoveryReport(
            items=items,
            stats=stats,
            provider_name=provider_name,
        )


class CompanyMatching:
    def identify(self, page: DiscoveredPageInspection) -> CompanyIdentity:
        page_text = " ".join(
            text
            for text in (page.title, page.site_name, page.description, page.page_text)
            if text
        )
        enterprise_number, bce_conflict = _extract_enterprise_number(page_text)
        source_name = (
            _source_company_name(page.site_name)
            if page.site_name
            else _company_name_from_page_title(page.title)
        )
        region = _extract_location(page_text)
        if not region and _WALLOON_CITY_RE.search(page_text):
            region = "wallonia"
        domain = normalize_domain(urlsplit(page.url).hostname or "")

        matched_by_bce = (
            Company.objects.filter(enterprise_number=enterprise_number).first()
            if enterprise_number
            else None
        )
        matched_by_domain = _bce_declared_company_for_domain(domain)
        if (
            not region
            and matched_by_bce
            and matched_by_bce.region.casefold()
            in {
                "wallonia",
                "brussels",
            }
        ):
            region = matched_by_bce.region.casefold()
        if (
            not region
            and matched_by_domain
            and matched_by_domain.region.casefold() in {"wallonia", "brussels"}
        ):
            region = matched_by_domain.region.casefold()
        if region not in {"wallonia", "brussels"}:
            reason = (
                "The page identifies a location outside the pilot area."
                if region or _FOREIGN_LOCATION_RE.search(page_text)
                else "The page does not establish a Wallonia or Brussels location."
            )
            return CompanyIdentity(
                name=source_name,
                enterprise_number=enterprise_number,
                region=region,
                domain=domain,
                matched_company=None,
                review_status=DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
                match_reason=reason,
                bce_conflict=bce_conflict,
                failure_reason="outside_target_area",
            )

        matched_company, review_status, match_reason = _propose_match(
            enterprise_number=enterprise_number,
            source_domain=domain,
            proposed_name=source_name,
            proposed_location=region,
            bce_conflict=bce_conflict,
        )
        if matched_company is not None and matched_company.region:
            company_region = matched_company.region.casefold()
            if company_region in {"wallonia", "brussels"} and company_region != region:
                matched_company = None
                review_status = DiscoveryCandidate.ReviewStatus.AMBIGUOUS
                match_reason = "The page location conflicts with the matched company."
        name = source_name or (
            matched_company.name if matched_company is not None else ""
        )
        if not name:
            return CompanyIdentity(
                name="",
                enterprise_number=enterprise_number,
                region=region,
                domain=domain,
                matched_company=None,
                review_status=DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
                match_reason="The original page does not identify a company.",
                bce_conflict=bce_conflict,
                failure_reason="company_unidentified",
            )
        return CompanyIdentity(
            name=name,
            enterprise_number=enterprise_number,
            region=region,
            domain=domain,
            matched_company=matched_company,
            review_status=review_status,
            match_reason=match_reason,
            bce_conflict=bce_conflict,
        )


class CandidateReview:
    def create_from_original_page(
        self,
        *,
        agent_run: AgentRun,
        campaign_segment: str,
        origin: SearchOrigin,
        page: DiscoveredPageInspection,
        identity: CompanyIdentity,
        opportunity: OpportunityAssessment,
        simulation: bool,
        search_provider: str,
        retention_policy,
    ) -> str:
        campaign = Campaign.objects.get(segment=campaign_segment)
        source_key = "simulated_website" if simulation else "website"
        source_id = hashlib.sha256(page.url.encode()).hexdigest()
        fingerprint = _original_candidate_fingerprint(
            campaign_segment=campaign_segment,
            identity=identity,
            opportunity=opportunity,
        )
        source = get_website_data_source(simulation=simulation)
        candidate_expiry = (
            None
            if retention_policy is None
            else retention_expiry(
                retention_policy,
                WEBSITE_CANDIDATE_RETENTION_CATEGORIES,
                start=page.retrieved_at,
            )
        )
        source_record_expiry = (
            None
            if retention_policy is None
            else retention_expiry(
                retention_policy,
                WEBSITE_SOURCE_RECORD_CATEGORIES,
                start=page.retrieved_at,
            )
        )

        with transaction.atomic():
            pilot_budget = (
                lock_brave_pilot_budget() if search_provider == "brave" else None
            )
            website_pilot_budget = None if simulation else lock_website_pilot_budget()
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
                return "duplicate"

            candidate_limit = min(
                settings.DISCOVERY_PILOT_MAX_CANDIDATES,
                15,
            )
            if (
                usage.candidates_retained >= candidate_limit
                or (
                    pilot_budget is not None
                    and pilot_budget.candidates_retained >= candidate_limit
                )
                or (
                    website_pilot_budget is not None
                    and website_pilot_budget.candidates_retained >= candidate_limit
                )
            ):
                return "limit"

            source_record, created = SourceRecord.objects.get_or_create(
                source=source,
                external_id=source_id,
                defaults={
                    "company": identity.matched_company,
                    "url": page.url,
                    "title": page.title,
                    "content_hash": page.content_hash,
                    "retrieved_at": page.retrieved_at,
                    "retention_expires_at": source_record_expiry,
                    "metadata": _source_record_metadata(
                        page=page,
                        campaign=campaign_segment,
                        company_id=(
                            str(identity.matched_company.pk)
                            if identity.matched_company is not None
                            else ""
                        ),
                        simulation=simulation,
                    ),
                },
            )
            if not created:
                source_record = SourceRecord.objects.select_for_update().get(
                    pk=source_record.pk
                )
                if source_record.company_id not in {
                    None,
                    getattr(identity.matched_company, "pk", None),
                }:
                    identity = CompanyIdentity(
                        name=identity.name,
                        enterprise_number=identity.enterprise_number,
                        region=identity.region,
                        domain=identity.domain,
                        matched_company=None,
                        review_status=DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
                        match_reason=(
                            "The original page was previously associated with "
                            "a different company."
                        ),
                        bce_conflict=identity.bce_conflict,
                    )
                source_record.url = page.url
                source_record.title = page.title
                source_record.content_hash = page.content_hash
                source_record.retrieved_at = page.retrieved_at
                source_record.retention_expires_at = source_record_expiry
                source_record.metadata = _source_record_metadata(
                    page=page,
                    campaign=campaign_segment,
                    company_id=(
                        str(identity.matched_company.pk)
                        if identity.matched_company is not None
                        else ""
                    ),
                    simulation=simulation,
                )
                if source_record.company_id is None:
                    source_record.company = identity.matched_company
                source_record.save(
                    update_fields=[
                        "company",
                        "url",
                        "title",
                        "content_hash",
                        "retrieved_at",
                        "retention_expires_at",
                        "metadata",
                    ]
                )

            candidate = DiscoveryCandidate(
                agent_run=agent_run,
                campaign=campaign,
                source_key=source_key,
                source_external_id=source_id,
                source_url=page.url,
                source_domain=identity.domain,
                source_record=source_record,
                title=page.title or identity.name,
                excerpt="",
                opportunity_type=opportunity.opportunity_type,
                observed_fact=opportunity.observed_fact,
                expressed_need=opportunity.expressed_need,
                commercial_hypothesis=opportunity.commercial_hypothesis,
                published_at=_parse_published_at(page.published_at),
                proposed_name=identity.name,
                proposed_enterprise_number=identity.enterprise_number or "",
                proposed_location=identity.region,
                proposed_company_domain=identity.domain,
                query="",
                region=identity.region,
                language=origin.language.value,
                discovered_at=page.retrieved_at,
                retention_expires_at=candidate_expiry,
                review_status=identity.review_status,
                relevance_status=DiscoveryCandidate.RelevanceStatus.UNREVIEWED,
                matched_company=identity.matched_company,
                match_reason=identity.match_reason,
                provenance_metadata={
                    "source_record_id": str(source_record.pk),
                    "source": "original_website",
                    "source_url": page.url,
                    "content_hash": page.content_hash,
                    "consulted_at": page.retrieved_at.isoformat(),
                    "published_at": page.published_at,
                    "opportunity_type": opportunity.opportunity_type,
                },
                fingerprint=fingerprint,
            )
            candidate.full_clean()
            try:
                candidate.save(force_insert=True)
            except IntegrityError:
                if DiscoveryCandidate.objects.filter(fingerprint=fingerprint).exists():
                    return "duplicate"
                raise

            usage.candidates_retained += 1
            usage.save(update_fields=["candidates_retained", "updated_at"])
            if pilot_budget is not None:
                pilot_budget.candidates_retained += 1
                pilot_budget.save(update_fields=["candidates_retained", "updated_at"])
            if website_pilot_budget is not None:
                website_pilot_budget.candidates_retained += 1
                website_pilot_budget.save(
                    update_fields=["candidates_retained", "updated_at"]
                )
        return "created"


class DiscoveryPipelineService:
    def __init__(
        self,
        *,
        search_discovery: SearchDiscovery | None = None,
        page_enrichment: DiscoveredPageEnrichment | None = None,
        company_matching: CompanyMatching | None = None,
        opportunity_detection: OpportunityDetection | None = None,
        candidate_review: CandidateReview | None = None,
    ) -> None:
        self.search_discovery = search_discovery or SearchDiscovery()
        self.page_enrichment = page_enrichment or DiscoveredPageEnrichment()
        self.company_matching = company_matching or CompanyMatching()
        self.opportunity_detection = opportunity_detection or OpportunityDetection()
        self.candidate_review = candidate_review or CandidateReview()

    def run(
        self,
        *,
        agent_run: AgentRun,
        campaigns: list[str],
        regions: list[DiscoveryRegion],
        provider,
        website_client=None,
        simulation: bool = False,
        dry_run: bool = False,
        query_plan: list[SearchQuery] | None = None,
    ) -> DiscoveryPipelineReport:
        retention_policy = None
        if not simulation:
            if not settings.DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED:
                raise SourceRetentionError(
                    "Original-page discovery is disabled; enable it explicitly."
                )
            retention_policy = get_approved_policy(
                "website",
                WEBSITE_RETENTION_CATEGORIES,
            )
        if simulation and website_client is None:
            website_client = SimulatedDiscoveredWebsiteClient()
        search_report = self.search_discovery.discover(
            campaigns=campaigns,
            regions=regions,
            provider=provider,
            agent_run=agent_run,
            query_plan=query_plan,
            reserve_budget=not dry_run,
        )
        stats: dict[str, object] = {
            "provider": search_report.provider_name,
            "queries_selected": int(search_report.stats.get("queries_selected", 0)),
            "search_requests": int(search_report.stats.get("requests", 0)),
            "raw_results": int(search_report.stats.get("raw_results", 0)),
            "search_urls_discovered": len(search_report.items),
            "pages_attempted": 0,
            "companies_selected": 0,
            "company_page_limit_reached": 0,
            "company_limit_reached": 0,
            "pages_fetched": 0,
            "pages_failed": 0,
            "pages_rejected": 0,
            "candidates_created": 0,
            "candidate_duplicates": 0,
            "candidate_limit_reached": 0,
            "candidates_skipped_no_identity": 0,
            "candidates_skipped_no_opportunity": 0,
            "competitors_excluded": 0,
            "unsafe_urls": int(search_report.stats.get("unsafe_urls", 0)),
            "request_limit_reached": bool(
                search_report.stats.get("request_limit_reached", False)
            ),
            "result_limit_reached": bool(
                search_report.stats.get("result_limit_reached", False)
            ),
            "pagination_disabled": not bool(
                search_report.stats.get("pagination_enabled", True)
            ),
        }
        errors: list[dict[str, object]] = []
        if dry_run:
            return DiscoveryPipelineReport(stats=stats, errors=())

        pages_by_url: dict[str, DiscoveredPageInspection | None] = {}
        pages_by_company: dict[str, int] = {}
        company_limit = min(settings.DISCOVERY_PILOT_MAX_COMPANIES, 10)
        pages_per_company_limit = min(
            settings.DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY,
            3,
        )
        for item in search_report.items:
            page = pages_by_url.get(item.url)
            if item.url not in pages_by_url:
                domain = normalize_domain(str(item.url))
                company = (
                    None if simulation else _bce_declared_company_for_domain(domain)
                )
                company_key = (
                    f"company:{company.pk}"
                    if company is not None
                    else f"domain:{domain}"
                )
                if (
                    company_key not in pages_by_company
                    and len(pages_by_company) >= company_limit
                ):
                    stats["company_limit_reached"] = 1
                    break
                if pages_by_company.get(company_key, 0) >= pages_per_company_limit:
                    stats["company_page_limit_reached"] = (
                        int(stats["company_page_limit_reached"]) + 1
                    )
                    pages_by_url[item.url] = None
                    continue
                if company_key not in pages_by_company:
                    stats["companies_selected"] = int(stats["companies_selected"]) + 1
                pages_by_company[company_key] = pages_by_company.get(company_key, 0) + 1
                stats["pages_attempted"] = int(stats["pages_attempted"]) + 1
                try:
                    company_key = (
                        f"bce:{company.enterprise_number}"
                        if company is not None
                        else f"domain:{hashlib.sha256(domain.encode()).hexdigest()}"
                    )
                    page = self.page_enrichment.inspect(
                        item.url,
                        client=website_client,
                        simulation=simulation,
                        page_budget_callback=lambda company_key=company_key: (
                            reserve_enrichment_page(
                                agent_run,
                                company_key=company_key,
                                global_pilot=not simulation,
                            )
                        ),
                        request_budget_callback=(
                            None
                            if simulation
                            else lambda: reserve_enrichment_http_request(
                                agent_run,
                                global_pilot=True,
                            )
                        ),
                    )
                except PilotLimitReached as exc:
                    stats["pages_rejected"] = int(stats["pages_rejected"]) + 1
                    stats["page_limit_reached"] = True
                    errors.append(
                        {
                            "stage": "website",
                            "retryable": False,
                            "error": str(exc),
                        }
                    )
                    break
                except (SourceRetentionError, ValueError) as exc:
                    stats["pages_rejected"] = int(stats["pages_rejected"]) + 1
                    errors.append(
                        {"stage": "website", "retryable": False, "error": str(exc)}
                    )
                    pages_by_url[item.url] = None
                    continue
                except WebsiteFetchError as exc:
                    stats["pages_failed"] = int(stats["pages_failed"]) + 1
                    if exc.retryable or (
                        exc.status_code is not None
                        and (exc.status_code == 429 or exc.status_code >= 500)
                    ):
                        errors.append(
                            {
                                "stage": "website",
                                "status_code": exc.status_code,
                                "retryable": exc.retryable,
                            }
                        )
                    pages_by_url[item.url] = None
                    continue
                pages_by_url[item.url] = page
                stats["pages_fetched"] = int(stats["pages_fetched"]) + 1
            if page is None:
                continue

            identity = self.company_matching.identify(page)
            if identity.failure_reason:
                stats["candidates_skipped_no_identity"] = (
                    int(stats["candidates_skipped_no_identity"]) + 1
                )
                continue
            for origin in item.origins:
                opportunity, competitor = self.opportunity_detection.detect(
                    origin.campaign,
                    page.facts,
                )
                if competitor:
                    stats["competitors_excluded"] = (
                        int(stats["competitors_excluded"]) + 1
                    )
                    continue
                if opportunity is None:
                    stats["candidates_skipped_no_opportunity"] = (
                        int(stats["candidates_skipped_no_opportunity"]) + 1
                    )
                    continue
                result = self.candidate_review.create_from_original_page(
                    agent_run=agent_run,
                    campaign_segment=origin.campaign,
                    origin=origin,
                    page=page,
                    identity=identity,
                    opportunity=opportunity,
                    simulation=simulation,
                    search_provider=search_report.provider_name,
                    retention_policy=retention_policy,
                )
                if result == "created":
                    stats["candidates_created"] = int(stats["candidates_created"]) + 1
                elif result == "duplicate":
                    stats["candidate_duplicates"] = (
                        int(stats["candidate_duplicates"]) + 1
                    )
                else:
                    stats["candidate_limit_reached"] = 1
                    break
            if stats["candidate_limit_reached"]:
                break

        for error in search_report.stats.get("errors", []):
            if isinstance(error, dict):
                errors.append(
                    {
                        "stage": "search",
                        "status_code": error.get("status_code"),
                        "retryable": error.get("retryable", False),
                    }
                )
        stats["candidate_limit_reached"] = int(bool(stats["candidate_limit_reached"]))
        return DiscoveryPipelineReport(stats=stats, errors=tuple(errors))


def _source_company_name(value: str) -> str:
    name = value.strip()
    if not name or len(name) > 255 or name.casefold() in _GENERIC_COMPANY_NAMES:
        return ""
    return name


def _company_name_from_page_title(value: str) -> str:
    parts = _COMPANY_NAME_SPLIT_RE.split(value.strip(), maxsplit=1)
    if len(parts) != 2:
        return ""
    return _source_company_name(parts[0].strip(" -|—–"))


def _original_candidate_fingerprint(
    *,
    campaign_segment: str,
    identity: CompanyIdentity,
    opportunity: OpportunityAssessment,
) -> str:
    company_key = identity.enterprise_number or (
        str(identity.matched_company.pk)
        if identity.matched_company is not None
        else identity.domain
    )
    fact_key = " ".join(opportunity.observed_fact.casefold().split())
    return hashlib.sha256(
        (
            f"{campaign_segment}|{company_key}|{opportunity.opportunity_type}|"
            f"{fact_key}"
        ).encode()
    ).hexdigest()


def _source_record_metadata(
    *,
    page: DiscoveredPageInspection,
    campaign: str,
    company_id: str,
    simulation: bool,
) -> dict[str, object]:
    facts = []
    for fact in page.facts:
        fact_data = asdict(fact)
        fact_data["company_id"] = company_id
        fact_data["campaign"] = campaign
        fact_data["consulted_at"] = page.retrieved_at.isoformat()
        fact_data["published_at"] = page.published_at
        facts.append(fact_data)
    return {
        "page_type": "discovery",
        "crawl_authorization": ("simulation" if simulation else "approved_policy"),
        "site_terms_approval_reference": (
            ""
            if simulation
            else settings.WEBSITE_TERMS_APPROVAL_REFERENCES.get(
                normalize_domain(urlsplit(page.url).hostname or ""),
                "",
            )
        ),
        "verification_status": "unverified",
        "retrieved_at": page.retrieved_at.isoformat(),
        "published_at": page.published_at,
        "facts": facts,
    }


def _parse_published_at(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed_date = date.fromisoformat(value[:10])
        except ValueError:
            return None
        parsed = datetime.combine(parsed_date, time.min)
    if timezone.is_naive(parsed):
        return timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed
