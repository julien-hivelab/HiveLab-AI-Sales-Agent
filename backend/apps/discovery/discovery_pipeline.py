import hashlib
import re
from collections import deque
from dataclasses import asdict, dataclass, replace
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
    WebsitePilotBudget,
)
from apps.discovery.opportunities import (
    OpportunityAssessment,
    OpportunityDetection,
    assess_commercial_potential,
    is_logistics_nace_code,
)
from apps.discovery.pilot_limits import (
    BudgetedSearchProvider,
    PilotLimitReached,
    lock_brave_pilot_budget,
    lock_website_pilot_budget,
    reserve_enrichment_http_request,
    reserve_enrichment_page,
    website_pilot_global_limits,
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
from apps.discovery.safe_http import (
    RobotsPolicy,
    SafeWebsiteHttpClient,
    WebsiteFetchError,
)
from apps.discovery.schemas import (
    CandidateCompany,
    DiscoveryRegion,
    SearchOrigin,
    SearchQuery,
)
from apps.discovery.services import normalize_domain
from apps.discovery.web_search import WebSearchReport, WebSearchService
from apps.discovery.website_enrichment import (
    DiscoveredPageEnrichment,
    DiscoveredPageInspection,
    EnrichmentFact,
    SimulatedDiscoveredWebsiteClient,
    _bce_declared_company_for_domain,
    _is_skipped_path,
    _normalize_link,
    _page_priority,
    get_website_data_source,
)
from apps.signals.models import CompanySignal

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
    company_diagnostics: tuple[dict[str, object], ...] = ()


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
        local_prototype: bool,
        search_provider: str,
        retention_policy,
        website_budget_key: str,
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
        prototype_score, prototype_score_reason = (
            _prototype_qualification_score(opportunity)
            if local_prototype
            else (None, "")
        )

        with transaction.atomic():
            pilot_budget = (
                lock_brave_pilot_budget() if search_provider == "brave" else None
            )
            website_pilot_budget = (
                None if simulation else lock_website_pilot_budget(website_budget_key)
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
                    and website_pilot_budget.candidates_retained
                    >= website_pilot_global_limits(website_budget_key)[2]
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
                        local_prototype=local_prototype,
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
                    local_prototype=local_prototype,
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
                    "local_prototype": local_prototype,
                    **(
                        {
                            "qualification_score": prototype_score,
                            "qualification_score_version": "local-prototype-v1",
                            "qualification_score_reason": prototype_score_reason,
                        }
                        if local_prototype
                        else {}
                    ),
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
            if local_prototype and identity.matched_company is not None:
                evidence_excerpt = opportunity.observed_fact.strip()[:4000]
                evidence_hash = hashlib.sha256(evidence_excerpt.encode()).hexdigest()
                signal = CompanySignal(
                    company=identity.matched_company,
                    campaign=campaign,
                    source_record=source_record,
                    signal_type=opportunity.opportunity_type,
                    description=opportunity.observed_fact,
                    evidence_excerpt=evidence_excerpt,
                    evidence_hash=evidence_hash,
                    rule_id=f"local-prototype-v1:{opportunity.opportunity_type}",
                    confidence=prototype_score / 100,
                    verification_status=CompanySignal.VerificationStatus.UNVERIFIED,
                    observed_at=page.retrieved_at,
                    published_at=_parse_published_at(page.published_at),
                    retention_expires_at=retention_expiry(
                        retention_policy,
                        ("signals",),
                        start=page.retrieved_at,
                    ),
                )
                signal.full_clean()
                signal.save(force_insert=True)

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


def _prototype_qualification_score(
    opportunity: OpportunityAssessment,
) -> tuple[int, str]:
    if opportunity.expressed_need:
        return 85, "A need is explicitly expressed on the original page."
    if opportunity.opportunity_type == "odoo_hiring":
        return 70, "Odoo recruitment is observed; purchase intent is not established."
    return 60, "A relevant project or event is observed; need remains hypothetical."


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
        local_prototype: bool = False,
        query_plan: list[SearchQuery] | None = None,
        selected_companies: list[CandidateCompany] | None = None,
        website_budget_key: str = WebsitePilotBudget.Key.S2_P06,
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

        selected_by_domain: dict[str, CandidateCompany] = {}
        diagnostics: dict[str, dict[str, object]] = {}
        facts_by_company: dict[str, list[EnrichmentFact]] = {}
        visited_by_company: dict[str, set[str]] = {}
        for selected in selected_companies or []:
            domain = normalize_domain(urlsplit(str(selected.website)).hostname or "")
            if not domain:
                continue
            company_key = f"bce:{selected.enterprise_number or domain}"
            selected_by_domain[domain] = selected
            diagnostics[company_key] = _company_diagnostic(selected, domain)
            facts_by_company[company_key] = []
            visited_by_company[company_key] = set()

        pages_by_company: dict[str, int] = {}
        company_limit = min(settings.DISCOVERY_PILOT_MAX_COMPANIES, 10)
        pages_per_company_limit = min(
            settings.DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY,
            3,
        )
        total_page_limit = min(settings.DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES, 30)
        if website_client is None:
            website_client = SafeWebsiteHttpClient(
                connect_timeout=settings.WEBSITE_ENRICHMENT_CONNECT_TIMEOUT,
                read_timeout=settings.WEBSITE_ENRICHMENT_READ_TIMEOUT,
                max_response_bytes=settings.WEBSITE_ENRICHMENT_MAX_RESPONSE_BYTES,
                max_decompressed_bytes=settings.WEBSITE_ENRICHMENT_MAX_DECOMPRESSED_BYTES,
                max_redirects=settings.WEBSITE_ENRICHMENT_MAX_REDIRECTS,
                user_agent=settings.WEBSITE_ENRICHMENT_USER_AGENT,
            )
        request_budget_callback = (
            None
            if simulation
            else lambda: reserve_enrichment_http_request(
                agent_run,
                global_pilot=True,
                budget_key=website_budget_key,
            )
        )
        robots_policy = RobotsPolicy(
            website_client,
            request_budget_callback=request_budget_callback,
        )
        processed_companies: set[str] = set()

        for item in search_report.items:
            domain = normalize_domain(urlsplit(item.url).hostname or "")
            selected = selected_by_domain.get(domain)
            company = None if simulation else _bce_declared_company_for_domain(domain)
            company_key = (
                f"bce:{selected.enterprise_number or domain}"
                if selected is not None
                else (
                    f"company:{company.pk}"
                    if company is not None
                    else f"domain:{domain}"
                )
            )
            if selected_companies is not None and company_key not in diagnostics:
                continue
            if company_key not in diagnostics:
                if company_key not in processed_companies and (
                    len(processed_companies) >= company_limit
                ):
                    stats["company_limit_reached"] = 1
                    break
                diagnostics[company_key] = _company_diagnostic(
                    None,
                    domain,
                    company=company,
                )
                facts_by_company[company_key] = []
                visited_by_company[company_key] = set()
            if company_key not in processed_companies:
                processed_companies.add(company_key)
                stats["companies_selected"] = int(stats["companies_selected"]) + 1

            queue = deque([item.url])
            queued_urls = {item.url}
            while (
                queue and pages_by_company.get(company_key, 0) < pages_per_company_limit
            ):
                page_url = queue.popleft()
                if page_url in visited_by_company[company_key]:
                    continue
                visited_by_company[company_key].add(page_url)
                if _is_skipped_path(page_url):
                    diagnostics[company_key]["rejection_reasons"].append(
                        f"Skipped disallowed page path: {page_url}"
                    )
                    continue
                if int(stats["pages_attempted"]) >= total_page_limit:
                    stats["page_limit_reached"] = True
                    break

                pages_by_company[company_key] = pages_by_company.get(company_key, 0) + 1
                stats["pages_attempted"] = int(stats["pages_attempted"]) + 1
                page_diagnostic: dict[str, object] = {
                    "url": page_url,
                    "http_status": None,
                    "requests_consumed": 0,
                    "redirects": 0,
                    "related_http_responses": [],
                    "facts_detected": [],
                    "rules_evaluated": [],
                    "opportunity_decisions": [],
                    "rejection_reasons": [],
                }
                requests_before = int(getattr(website_client, "requests_made", 0))
                robots_before = len(robots_policy.responses)
                page_budget_company_key = (
                    f"bce:{company.enterprise_number}"
                    if company is not None
                    else company_key
                )
                try:

                    def reserve_page(
                        company_key=page_budget_company_key,
                    ) -> None:
                        reserve_enrichment_page(
                            agent_run,
                            company_key=company_key,
                            global_pilot=not simulation,
                            budget_key=website_budget_key,
                        )

                    page = self.page_enrichment.inspect(
                        page_url,
                        client=website_client,
                        simulation=simulation,
                        local_prototype=local_prototype,
                        page_budget_callback=reserve_page,
                        request_budget_callback=request_budget_callback,
                        robots_policy=robots_policy,
                    )
                except PilotLimitReached as exc:
                    stats["pages_rejected"] = int(stats["pages_rejected"]) + 1
                    stats["page_limit_reached"] = True
                    page_diagnostic["http_status"] = "budget_blocked"
                    page_diagnostic["rejection_reasons"].append(str(exc))
                    page_diagnostic["requests_consumed"] = (
                        int(getattr(website_client, "requests_made", 0))
                        - requests_before
                    )
                    page_diagnostic["related_http_responses"] = robots_policy.responses[
                        robots_before:
                    ]
                    diagnostics[company_key]["requests_consumed"] = int(
                        diagnostics[company_key]["requests_consumed"]
                    ) + int(page_diagnostic["requests_consumed"])
                    diagnostics[company_key]["pages"].append(page_diagnostic)
                    errors.append(
                        {
                            "stage": "website",
                            "url": page_url,
                            "retryable": False,
                            "error": str(exc),
                        }
                    )
                    break
                except (SourceRetentionError, ValueError) as exc:
                    stats["pages_rejected"] = int(stats["pages_rejected"]) + 1
                    page_diagnostic["http_status"] = "rejected"
                    page_diagnostic["rejection_reasons"].append(str(exc))
                    page_diagnostic["requests_consumed"] = (
                        int(getattr(website_client, "requests_made", 0))
                        - requests_before
                    )
                    page_diagnostic["related_http_responses"] = robots_policy.responses[
                        robots_before:
                    ]
                    diagnostics[company_key]["pages"].append(page_diagnostic)
                    diagnostics[company_key]["requests_consumed"] = int(
                        diagnostics[company_key]["requests_consumed"]
                    ) + int(page_diagnostic["requests_consumed"])
                    diagnostics[company_key]["rejection_reasons"].append(str(exc))
                    errors.append(
                        {
                            "stage": "website",
                            "url": page_url,
                            "retryable": False,
                            "error": str(exc),
                        }
                    )
                    continue
                except WebsiteFetchError as exc:
                    stats["pages_failed"] = int(stats["pages_failed"]) + 1
                    page_diagnostic["http_status"] = (
                        exc.status_code
                        if exc.status_code is not None
                        else "fetch_error"
                    )
                    page_diagnostic["rejection_reasons"].append(str(exc))
                    page_diagnostic["requests_consumed"] = (
                        int(getattr(website_client, "requests_made", 0))
                        - requests_before
                    )
                    page_diagnostic["related_http_responses"] = robots_policy.responses[
                        robots_before:
                    ]
                    diagnostics[company_key]["pages"].append(page_diagnostic)
                    diagnostics[company_key]["requests_consumed"] = int(
                        diagnostics[company_key]["requests_consumed"]
                    ) + int(page_diagnostic["requests_consumed"])
                    diagnostics[company_key]["rejection_reasons"].append(str(exc))
                    errors.append(
                        {
                            "stage": "website",
                            "url": page_url,
                            "status_code": exc.status_code,
                            "retryable": exc.retryable,
                        }
                    )
                    continue

                stats["pages_fetched"] = int(stats["pages_fetched"]) + 1
                visited_by_company[company_key].add(page.url)
                page_diagnostic["http_status"] = page.http_status
                page_diagnostic["retrieved_at"] = page.retrieved_at.isoformat()
                page_diagnostic["redirects"] = page.redirect_count
                page_diagnostic["final_url"] = page.url
                page_diagnostic["related_http_responses"] = robots_policy.responses[
                    robots_before:
                ]
                page_diagnostic["requests_consumed"] = (
                    int(getattr(website_client, "requests_made", 0)) - requests_before
                )
                page_diagnostic["facts_detected"] = [
                    {
                        "category": fact.category,
                        "value": fact.value,
                        "excerpt": fact.excerpt,
                        "source_url": fact.source_url,
                        "verification_status": fact.verification_status,
                    }
                    for fact in page.facts
                ]
                diagnostics[company_key]["pages"].append(page_diagnostic)
                diagnostics[company_key]["requests_consumed"] = int(
                    diagnostics[company_key]["requests_consumed"]
                ) + int(page_diagnostic["requests_consumed"])
                facts_by_company[company_key].extend(page.facts)

                identity = self.company_matching.identify(page)
                if (
                    selected is not None
                    and selected.enterprise_number
                    and identity.enterprise_number
                    and identity.enterprise_number != selected.enterprise_number
                ):
                    identity = replace(
                        identity,
                        matched_company=None,
                        review_status=DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
                        match_reason=(
                            "Page BCE number conflicts with the selected company."
                        ),
                        bce_conflict=True,
                        failure_reason="bce_identity_conflict",
                    )
                if identity.name:
                    diagnostics[company_key]["name"] = identity.name
                if identity.region:
                    diagnostics[company_key]["region"] = identity.region
                if identity.enterprise_number and selected is None:
                    diagnostics[company_key]["enterprise_number"] = (
                        identity.enterprise_number
                    )
                if (
                    not diagnostics[company_key]["nace_codes"]
                    and identity.matched_company is not None
                ):
                    codes = identity.matched_company.nace_codes
                    diagnostics[company_key]["nace_codes"] = (
                        codes if isinstance(codes, list) else []
                    )
                    diagnostics[company_key]["sector"] = _nace_sector_labels(
                        diagnostics[company_key]["nace_codes"]
                    )
                page_diagnostic["identity"] = {
                    "status": identity.review_status,
                    "reason": identity.match_reason,
                    "failure_reason": identity.failure_reason,
                    "bce_conflict": identity.bce_conflict,
                    "page_enterprise_number": identity.enterprise_number,
                }
                if identity.failure_reason:
                    stats["candidates_skipped_no_identity"] = (
                        int(stats["candidates_skipped_no_identity"]) + 1
                    )
                    page_diagnostic["rejection_reasons"].append(identity.match_reason)

                for origin in item.origins:
                    opportunity, competitor, evaluated_rules = (
                        self.opportunity_detection.explain(origin.campaign, page.facts)
                    )
                    page_diagnostic["rules_evaluated"].append(
                        {
                            "campaign": origin.campaign,
                            "rules": evaluated_rules,
                            "competitor_excluded": competitor,
                        }
                    )
                    if competitor:
                        stats["competitors_excluded"] = (
                            int(stats["competitors_excluded"]) + 1
                        )
                        page_diagnostic["rejection_reasons"].append(
                            "Excluded as a service provider or implementation "
                            "competitor."
                        )
                        continue
                    if opportunity is None:
                        stats["candidates_skipped_no_opportunity"] = (
                            int(stats["candidates_skipped_no_opportunity"]) + 1
                        )
                        page_diagnostic["rejection_reasons"].extend(
                            rule["reason"]
                            for rule in evaluated_rules
                            if not rule["matched"]
                        )
                        continue
                    if identity.failure_reason:
                        page_diagnostic["opportunity_decisions"].append(
                            {
                                "campaign": origin.campaign,
                                "opportunity_type": opportunity.opportunity_type,
                                "status": "identity_rejected",
                                "source_url": page.url,
                                "observed_fact": opportunity.observed_fact,
                                "expressed_need": bool(opportunity.expressed_need),
                            }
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
                        local_prototype=local_prototype,
                        search_provider=search_report.provider_name,
                        retention_policy=retention_policy,
                        website_budget_key=website_budget_key,
                    )
                    page_diagnostic["opportunity_decisions"].append(
                        {
                            "campaign": origin.campaign,
                            "opportunity_type": opportunity.opportunity_type,
                            "status": result,
                            "source_url": page.url,
                            "observed_fact": opportunity.observed_fact,
                            "expressed_need": bool(opportunity.expressed_need),
                            "commercial_hypothesis": opportunity.commercial_hypothesis,
                        }
                    )
                    if result == "created":
                        stats["candidates_created"] = (
                            int(stats["candidates_created"]) + 1
                        )
                    elif result == "duplicate":
                        stats["candidate_duplicates"] = (
                            int(stats["candidate_duplicates"]) + 1
                        )
                    else:
                        stats["candidate_limit_reached"] = 1
                        break

                if (
                    settings.WEBSITE_RECURSIVE_CRAWL_ENABLED
                    and pages_by_company[company_key] < pages_per_company_limit
                ):
                    for link in sorted(page.links, key=_page_priority):
                        if (
                            link not in queued_urls
                            and link not in visited_by_company[company_key]
                            and not _is_skipped_path(link)
                        ):
                            queue.append(link)
                            queued_urls.add(link)
                if stats["candidate_limit_reached"]:
                    break
            if (
                queue
                and pages_by_company.get(company_key, 0) >= pages_per_company_limit
            ):
                stats["company_page_limit_reached"] = (
                    int(stats["company_page_limit_reached"]) + 1
                )
            if stats.get("page_limit_reached") or stats["candidate_limit_reached"]:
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
        if local_prototype:
            report_signal_count = (
                CompanySignal.objects.filter(
                    source_record__discovery_candidates__agent_run=agent_run,
                    rule_id__startswith="local-prototype-v1:",
                )
                .distinct()
                .count()
            )
            stats["signals_created"] = report_signal_count
        company_diagnostics: list[dict[str, object]] = []
        for company_key, diagnostic in diagnostics.items():
            assessment = assess_commercial_potential(
                diagnostic["nace_codes"],
                tuple(facts_by_company.get(company_key, [])),
            )
            diagnostic["commercial_potential"] = {
                "score": assessment.score,
                "band": assessment.band,
                "campaign_scores": assessment.campaign_scores,
                "components": assessment.components,
                "reasons": assessment.reasons,
                "purchase_intent_confirmed": False,
            }
            diagnostic["pages_attempted"] = len(diagnostic["pages"])
            diagnostic["pages_consulted"] = sum(
                1 for page in diagnostic["pages"] if page["http_status"] == 200
            )
            diagnostic["opportunity_signals"] = [
                opportunity
                for page in diagnostic["pages"]
                for opportunity in page["opportunity_decisions"]
                if opportunity["status"]
                in {"created", "duplicate", "identity_rejected"}
            ]
            diagnostic["next_action"] = (
                "Human-review the cited page and verify current relevance; "
                "no outreach was sent."
                if diagnostic["opportunity_signals"]
                else (
                    "Manually review current projects, hiring, or locations "
                    "before considering outreach."
                    if assessment.score >= 40
                    else (
                        "Deprioritize until a stronger public opportunity "
                        "signal appears."
                    )
                )
            )
            company_diagnostics.append(diagnostic)
        stats["http_requests_consumed"] = sum(
            int(company["requests_consumed"]) for company in company_diagnostics
        )
        stats["selected_companies"] = (
            len(selected_companies)
            if selected_companies is not None
            else int(stats["companies_selected"])
        )
        stats["human_review_required"] = sum(
            1
            for company in company_diagnostics
            if company["opportunity_signals"]
            or company["commercial_potential"]["score"] >= 40
        )
        stats["false_positives_identified"] = None
        company_diagnostics.sort(
            key=lambda company: (
                str(company.get("region", "")),
                str(company.get("name", "")).casefold(),
            )
        )
        stats["candidate_limit_reached"] = int(bool(stats["candidate_limit_reached"]))
        return DiscoveryPipelineReport(
            stats=stats,
            errors=tuple(errors),
            company_diagnostics=tuple(company_diagnostics),
        )


def _company_diagnostic(
    selected: CandidateCompany | None,
    domain: str,
    *,
    company: Company | None = None,
) -> dict[str, object]:
    nace_codes = (
        selected.nace_codes
        if selected is not None
        else company.nace_codes
        if company is not None and isinstance(company.nace_codes, list)
        else []
    )
    enterprise_number = (
        selected.enterprise_number
        if selected is not None
        else company.enterprise_number
        if company is not None
        else None
    )
    provenance_url = str(selected.provenance.url) if selected is not None else ""
    region = (
        selected.region.value
        if selected is not None
        else company.region
        if company is not None
        else "unknown"
    )
    return {
        "name": selected.name if selected is not None else getattr(company, "name", ""),
        "enterprise_number": enterprise_number or "",
        "region": region,
        "address": selected.address
        if selected is not None
        else getattr(company, "address", ""),
        "postal_code": (
            selected.postal_code
            if selected is not None
            else getattr(company, "postal_code", "")
        ),
        "sector": _nace_sector_labels(nace_codes),
        "nace_codes": list(nace_codes),
        "employee_count": None,
        "size_status": "Unknown; no employee-count evidence is available.",
        "website": (
            str(selected.website)
            if selected is not None and selected.website is not None
            else getattr(company, "website", "") or f"https://{domain}/"
        ),
        "website_identity_status": (
            "BCE-declared domain; identity remains unverified until reviewed."
        ),
        "bce_provenance": provenance_url,
        "verification_status": "unverified",
        "pages": [],
        "pages_attempted": 0,
        "pages_consulted": 0,
        "requests_consumed": 0,
        "rejection_reasons": [],
        "opportunity_signals": [],
    }


def _nace_sector_labels(nace_codes: list[str] | tuple[str, ...]) -> list[str]:
    prefixes = {
        re.sub(r"\D", "", str(code))[:2]
        for code in nace_codes
        if re.sub(r"\D", "", str(code))
    }
    labels = []
    if "47" in prefixes:
        labels.append("Retail")
    if "46" in prefixes:
        labels.append("Wholesale/distribution")
    if prefixes & {f"{value:02d}" for value in range(10, 34)}:
        labels.append("Manufacturing")
    if any(is_logistics_nace_code(code) for code in nace_codes):
        labels.append("Transport/logistics")
    if prefixes & {"62", "63"}:
        labels.append("IT/software")
    return labels or ["Sector not classified from supplied NACE codes"]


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
    local_prototype: bool = False,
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
        "crawl_authorization": (
            "simulation"
            if simulation
            else "local_prototype"
            if local_prototype
            else "approved_policy"
        ),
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
