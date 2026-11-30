from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from apps.companies.models import Company
from apps.discovery.bce_csv import BCE_OPEN_DATA_FORMAT
from apps.discovery.models import (
    BravePilotBudget,
    SourceRecord,
    SourceRetentionPolicy,
    WebsitePilotBudget,
)
from apps.discovery.pilot_limits import (
    website_pilot_global_limits,
    website_pilot_http_limit,
)
from apps.discovery.pilot_queries import (
    BRAVE_PILOT_MAX_QUERIES,
    BRAVE_PILOT_MAX_REQUESTS,
    BRAVE_PILOT_MAX_RESULTS,
    BRAVE_PILOT_PAGE_SIZE,
    BRAVE_PILOT_QUERY_PLAN,
)
from apps.discovery.retention import (
    CANDIDATE_RETENTION_CATEGORIES,
    WEBSITE_RETENTION_CATEGORIES,
    SourceRetentionError,
    get_approved_policy,
    require_bce_open_data_reuse_approval,
    require_brave_storage_approval,
)
from apps.discovery.retention_purge import run_retention_purge


def s2p06_website_pilot_preflight(
    *,
    enterprise_numbers: list[str] | None = None,
    local_prototype: bool = False,
    website_budget_key: str = WebsitePilotBudget.Key.S2_P06,
    allow_recursive_crawl: bool = False,
    required_http_requests: int | None = None,
) -> dict[str, object]:
    checks = []

    def add(name: str, ok: bool, detail: str, *, skipped: bool = False) -> None:
        check = {"name": name, "ok": ok, "detail": detail}
        if skipped:
            check["skipped"] = True
        checks.append(check)

    company_filters = {}
    if enterprise_numbers is not None:
        company_filters["enterprise_number__in"] = enterprise_numbers
    company_candidates = list(
        Company.objects.filter(
            enterprise_number__isnull=False,
            is_active=True,
            region__in=("wallonia", "brussels"),
            source_records__source__source_type="bce_csv",
            source_records__retention_expires_at__gt=timezone.now(),
            source_records__metadata__format=BCE_OPEN_DATA_FORMAT,
            source_records__metadata__enterprise_active=True,
            source_records__metadata__enterprise_region__in=(
                "wallonia",
                "brussels",
            ),
            **company_filters,
        )
        .exclude(domain="")
        .distinct()
        .order_by("enterprise_number")[:11]
    )
    company_by_id = {company.pk: company for company in company_candidates}
    provenance_records = SourceRecord.objects.filter(
        company_id__in=company_by_id,
        source__source_type="bce_csv",
        retention_expires_at__gt=timezone.now(),
        metadata__format=BCE_OPEN_DATA_FORMAT,
        metadata__enterprise_active=True,
        metadata__enterprise_region__in=("wallonia", "brussels"),
    ).values_list("company_id", "metadata")
    matching_company_ids = {
        company_id
        for company_id, metadata in provenance_records
        if isinstance(metadata, dict)
        and metadata.get("enterprise_domain") == company_by_id[company_id].domain
    }
    companies = [
        company for company in company_candidates if company.pk in matching_company_ids
    ]
    selected = companies[:10]
    required_company_count = (
        len(enterprise_numbers) if enterprise_numbers is not None else len(selected)
    )
    company_selection_matches = enterprise_numbers is None or len(selected) == len(
        enterprise_numbers
    )
    add(
        "Official BCE companies",
        bool(selected) and len(companies) <= 10 and company_selection_matches,
        (
            f"{len(selected)} of {required_company_count} requested active regional "
            "company(ies) with unexpired official BCE provenance; maximum=10"
            if selected and company_selection_matches
            else (
                f"only {len(selected)} of {required_company_count} requested "
                "companies have eligible official BCE provenance"
                if selected
                else "no eligible official BCE companies are imported"
            )
        ),
    )
    if local_prototype:
        add(
            "BCE Open Data license acceptance",
            False,
            "not asserted or recorded; local prototype only",
            skipped=True,
        )
    else:
        try:
            require_bce_open_data_reuse_approval()
        except SourceRetentionError as exc:
            add("BCE Open Data license acceptance", False, str(exc))
        else:
            add(
                "BCE Open Data license acceptance",
                True,
                "explicit license-acceptance reference configured",
            )
    domains = sorted({company.domain for company in selected if company.domain})
    ambiguous_domains = sorted(
        domain
        for domain in domains
        if Company.objects.filter(
            enterprise_number__isnull=False,
            domain=domain,
            is_active=True,
            region__in=("wallonia", "brussels"),
            source_records__source__source_type="bce_csv",
            source_records__retention_expires_at__gt=timezone.now(),
            source_records__metadata__format=BCE_OPEN_DATA_FORMAT,
            source_records__metadata__enterprise_active=True,
            source_records__metadata__enterprise_region__in=(
                "wallonia",
                "brussels",
            ),
            source_records__metadata__enterprise_domain=domain,
        )
        .distinct()
        .count()
        != 1
    )
    terms_missing = sorted(
        domain
        for domain in domains
        if not settings.WEBSITE_TERMS_APPROVAL_REFERENCES.get(domain)
    )
    add(
        "Domain identity",
        bool(domains) and not ambiguous_domains,
        (
            "BCE-declared domains map unambiguously to active regional legal entities"
            if domains and not ambiguous_domains
            else (
                "ambiguous BCE domains: " + ", ".join(ambiguous_domains)
                if ambiguous_domains
                else "no BCE-declared domains are available"
            )
        ),
    )
    add(
        "External terms references",
        bool(domains) and not terms_missing,
        (
            "a domain-specific external terms approval reference is configured "
            "for every candidate"
            if domains and not terms_missing
            else (
                "missing approval reference for: " + ", ".join(terms_missing)
                if terms_missing
                else "no candidate domains to verify"
            )
        ),
        skipped=local_prototype and bool(terms_missing),
    )
    add(
        "Internal domain-admission policy",
        settings.WEBSITE_AUTO_DOMAIN_ADMISSION_POLICY_REFERENCE
        == "HIVELAB-WEB-ACCESS-POLICY-001",
        (
            "approved internal policy reference configured"
            if settings.WEBSITE_AUTO_DOMAIN_ADMISSION_POLICY_REFERENCE
            == "HIVELAB-WEB-ACCESS-POLICY-001"
            else "approved internal policy reference is missing or mismatched"
        ),
    )
    add(
        "Brave Search disabled",
        not settings.WEB_SEARCH_ENABLED,
        "disabled for the selected pilot profile"
        if not settings.WEB_SEARCH_ENABLED
        else "must be disabled",
    )
    add(
        "Direct original-page fetch enabled",
        settings.DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED,
        (
            "enabled; command itself remains network-inactive"
            if settings.DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED
            else "disabled pending explicit authorization"
        ),
    )
    add(
        "Website enrichment enabled",
        settings.WEBSITE_ENRICHMENT_ENABLED,
        (
            "enabled for explicitly admitted original pages"
            if settings.WEBSITE_ENRICHMENT_ENABLED
            else "disabled pending explicit authorization"
        ),
    )
    add(
        (
            "Bounded website crawler"
            if allow_recursive_crawl
            else "Recursive website crawler disabled"
        ),
        settings.WEBSITE_RECURSIVE_CRAWL_ENABLED == allow_recursive_crawl,
        (
            "enabled with the three-page per-company cap"
            if allow_recursive_crawl and settings.WEBSITE_RECURSIVE_CRAWL_ENABLED
            else (
                "disabled; only selected original pages may be fetched"
                if not settings.WEBSITE_RECURSIVE_CRAWL_ENABLED
                else "crawler setting does not match the selected pilot profile"
            )
        ),
    )
    add(
        "Website retention",
        _policy_is_approved("website", WEBSITE_RETENTION_CATEGORIES),
        "approved and audited website retention policy is configured",
    )
    pilot_http_limit = website_pilot_http_limit(website_budget_key)
    add(
        "Website limits",
        (
            1 <= settings.DISCOVERY_PILOT_MAX_COMPANIES <= 10
            and 1 <= settings.DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY <= 3
            and 1 <= settings.DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES <= 30
            and 1 <= settings.DISCOVERY_PILOT_MAX_HTTP_REQUESTS <= pilot_http_limit
            and 1 <= settings.DISCOVERY_PILOT_MAX_CANDIDATES <= 15
        ),
        (
            f"companies={min(settings.DISCOVERY_PILOT_MAX_COMPANIES, 10)}; "
            f"pages/company={min(settings.DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY, 3)}; "
            f"pages={min(settings.DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES, 30)}; "
            "HTTP requests="
            f"{min(settings.DISCOVERY_PILOT_MAX_HTTP_REQUESTS, pilot_http_limit)} "
            f"(profile maximum={pilot_http_limit}); "
            f"candidates={min(settings.DISCOVERY_PILOT_MAX_CANDIDATES, 15)}"
        ),
    )
    usage = WebsitePilotBudget.objects.filter(pk=website_budget_key).first()
    used = {
        "companies": usage.companies_attempted if usage else 0,
        "pages": usage.pages_attempted if usage else 0,
        "http_requests": usage.http_requests_attempted if usage else 0,
        "candidates": usage.candidates_retained if usage else 0,
    }
    company_limit, page_limit, candidate_limit = website_pilot_global_limits(
        website_budget_key
    )
    http_limit = (
        pilot_http_limit
        if website_budget_key == WebsitePilotBudget.Key.S2_P18
        else min(settings.DISCOVERY_PILOT_MAX_HTTP_REQUESTS, pilot_http_limit)
    )
    remaining = {
        "companies": max(0, company_limit - used["companies"]),
        "pages": max(0, page_limit - used["pages"]),
        "http_requests": max(
            0,
            http_limit - used["http_requests"],
        ),
        "candidates": max(0, candidate_limit - used["candidates"]),
    }
    required_company_count = max(1, required_company_count)
    required_http_requests = (
        required_company_count * 2
        if required_http_requests is None
        else required_http_requests
    )
    add(
        "Persistent pilot quota",
        (
            remaining["companies"] >= required_company_count
            and remaining["pages"] >= required_company_count
            and remaining["http_requests"] >= required_http_requests
            and remaining["candidates"] > 0
        ),
        (
            f"remaining companies={remaining['companies']}; "
            f"pages={remaining['pages']}; HTTP requests={remaining['http_requests']}; "
            f"candidates={remaining['candidates']}; "
            f"required companies/pages={required_company_count}; "
            f"baseline HTTP requests={required_http_requests}"
        ),
    )
    required_queues = {"discovery", "research"}
    configured_queues = set(settings.DISCOVERY_WORKER_QUEUES)
    add(
        "Outreach isolation",
        configured_queues == required_queues,
        (
            "worker queues are discovery,research only"
            if configured_queues == required_queues
            else "worker queues must be exactly discovery,research"
        ),
    )
    try:
        purge_run = run_retention_purge(dry_run=True)
    except Exception as exc:
        add("Retention purge", False, f"dry-run failed: {type(exc).__name__}")
    else:
        purge_ok = purge_run.status == "succeeded"
        add(
            "Retention purge",
            purge_ok,
            (
                "dry-run completed; no records were deleted"
                if purge_ok
                else f"dry-run status={purge_run.status}"
            ),
        )

    return {
        "ready": all(item["ok"] or item.get("skipped", False) for item in checks),
        "checks": checks,
        "domains": [
            {
                "name": company.name,
                "enterprise_number": company.enterprise_number,
                "region": company.region,
                "domain": company.domain,
                "bce_declared_not_site_verified": True,
                "terms_reference_configured": bool(
                    settings.WEBSITE_TERMS_APPROVAL_REFERENCES.get(company.domain)
                ),
            }
            for company in selected
        ],
        "usage": {"used": used, "remaining": remaining},
    }


def brave_pilot_preflight() -> dict[str, object]:
    checks = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    provider_ready = (
        settings.WEB_SEARCH_ENABLED and settings.WEB_SEARCH_PROVIDER == "brave"
    )
    add(
        "Brave provider",
        provider_ready,
        "enabled and selected" if provider_ready else "disabled or not selected",
    )
    key_present = bool(settings.BRAVE_SEARCH_API_KEY.strip())
    add(
        "Brave API key",
        key_present,
        "configured" if key_present else "missing",
    )

    request_cap = min(
        settings.DISCOVERY_PILOT_MAX_BRAVE_REQUESTS,
        settings.WEB_SEARCH_MAX_REQUESTS,
        BRAVE_PILOT_MAX_REQUESTS,
    )
    query_cap = min(settings.WEB_SEARCH_MAX_QUERIES, BRAVE_PILOT_MAX_QUERIES)
    result_cap = min(settings.WEB_SEARCH_MAX_RESULTS, BRAVE_PILOT_MAX_RESULTS)
    page_size = min(settings.WEB_SEARCH_PAGE_SIZE, BRAVE_PILOT_PAGE_SIZE)
    candidate_cap = min(settings.DISCOVERY_PILOT_MAX_CANDIDATES, 15)
    add(
        "Brave request cap",
        1 <= request_cap <= BRAVE_PILOT_MAX_REQUESTS,
        f"effective cap={request_cap}; maximum={BRAVE_PILOT_MAX_REQUESTS}",
    )
    add(
        "Query plan and cap",
        len(BRAVE_PILOT_QUERY_PLAN) == BRAVE_PILOT_MAX_QUERIES
        and 1 <= query_cap <= BRAVE_PILOT_MAX_QUERIES,
        f"prepared queries={len(BRAVE_PILOT_QUERY_PLAN)}; effective cap={query_cap}",
    )
    add(
        "Raw result and page caps",
        1 <= result_cap <= BRAVE_PILOT_MAX_RESULTS
        and 1 <= page_size <= BRAVE_PILOT_PAGE_SIZE,
        (
            f"effective results={result_cap}; page size={page_size}; "
            f"maximum={BRAVE_PILOT_MAX_RESULTS}/{BRAVE_PILOT_PAGE_SIZE}"
        ),
    )
    add(
        "Pagination",
        not settings.WEB_SEARCH_PAGINATION_ENABLED,
        (
            "disabled for calibration"
            if not settings.WEB_SEARCH_PAGINATION_ENABLED
            else "must be disabled for calibration"
        ),
    )
    add(
        "Candidate cap",
        1 <= candidate_cap <= 15,
        f"effective cap={candidate_cap}; maximum=15",
    )
    add(
        "Enrichment page cap",
        1 <= settings.DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES <= 30,
        f"configured cap={settings.DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES}; maximum=30",
    )

    try:
        require_brave_storage_approval()
    except SourceRetentionError as exc:
        add("Brave storage rights", False, str(exc))
    else:
        add(
            "Brave storage rights",
            True,
            "explicit contractual approval reference configured",
        )

    _add_policy_check(
        add,
        "Brave retention",
        "brave",
        CANDIDATE_RETENTION_CATEGORIES,
    )
    if settings.DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED:
        _add_policy_check(
            add,
            "Website retention",
            "website",
            WEBSITE_RETENTION_CATEGORIES,
        )
    else:
        add(
            "Website retention",
            False,
            (
                "direct original-page fetch is disabled; website retention "
                "approval is required"
            ),
        )
    add(
        "Direct original-page fetch",
        settings.DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED,
        (
            "enabled for one discovered page at a time"
            if settings.DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED
            else "disabled; enable only after source approvals"
        ),
    )
    domains_configured = settings.DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED and bool(
        settings.WEBSITE_ENRICHMENT_ALLOWED_DOMAINS
    )
    add(
        "Website domain allowlist",
        domains_configured,
        (
            f"{len(settings.WEBSITE_ENRICHMENT_ALLOWED_DOMAINS)} authorized domain(s)"
            if domains_configured
            else "direct page fetching requires an explicit domain allowlist"
        ),
    )
    approved_domains = set()
    for domain in settings.WEBSITE_ENRICHMENT_ALLOWED_DOMAINS:
        normalized_domain = domain.casefold().rstrip(".")
        if normalized_domain.startswith("www."):
            normalized_domain = normalized_domain[4:]
        approved_domains.add(normalized_domain)
    missing_terms_approvals = sorted(
        domain
        for domain in approved_domains
        if not settings.WEBSITE_TERMS_APPROVAL_REFERENCES.get(domain)
    )
    add(
        "Website terms approval",
        domains_configured and not missing_terms_approvals,
        (
            "documented approval reference exists for each allow-listed domain"
            if domains_configured and not missing_terms_approvals
            else (
                "missing approval reference for: " + ", ".join(missing_terms_approvals)
                if missing_terms_approvals
                else "no allow-listed domains to verify"
            )
        ),
    )
    add(
        "Automatic link crawling",
        not settings.WEBSITE_ENRICHMENT_ENABLED,
        (
            "disabled for calibration"
            if not settings.WEBSITE_ENRICHMENT_ENABLED
            else "must be disabled; discovery only fetches the exact original URL"
        ),
    )

    pilot_budget = BravePilotBudget.objects.filter(
        pk=BravePilotBudget.Key.INITIAL_CALIBRATION
    ).first()
    attempts_used = pilot_budget.request_attempts if pilot_budget else 0
    candidates_used = pilot_budget.candidates_retained if pilot_budget else 0
    price = settings.BRAVE_SEARCH_PRICE_PER_1000_USD
    max_budget = settings.BRAVE_PILOT_MAX_BUDGET_USD
    required_budget = (
        price * Decimal(request_cap) / Decimal(1000) if price is not None else None
    )
    price_snapshot_matches = attempts_used == 0 or (
        pilot_budget is not None
        and pilot_budget.price_per_1000_usd == price
        and pilot_budget.max_budget_usd == max_budget
        and pilot_budget.price_reference == settings.BRAVE_SEARCH_PRICE_REFERENCE
    )
    price_confirmed = (
        settings.BRAVE_SEARCH_PRICE_CONFIRMED
        and bool(settings.BRAVE_SEARCH_PRICE_REFERENCE)
        and price is not None
        and max_budget is not None
        and required_budget is not None
        and max_budget >= required_budget
        and price_snapshot_matches
    )
    add(
        "Confirmed price and budget",
        price_confirmed,
        (
            (
                f"confirmed unit price=${price}/1,000; "
                f"maximum budget=${max_budget}; "
                f"required for {request_cap} attempts=${required_budget}"
            )
            if price_confirmed
            else "selected plan price, evidence, and sufficient budget are required"
        ),
    )

    remaining_requests = max(0, request_cap - attempts_used)
    remaining_candidates = max(0, candidate_cap - candidates_used)
    usage_available = attempts_used == 0 and candidates_used == 0
    add(
        "Pilot budget unused",
        usage_available,
        (
            f"requests remaining={remaining_requests}/{request_cap}; "
            f"candidates remaining={remaining_candidates}/{candidate_cap}; "
            "this calibration is one-shot"
        ),
    )

    required_queues = {"discovery", "research"}
    configured_queues = set(settings.DISCOVERY_WORKER_QUEUES)
    no_outreach = configured_queues == required_queues
    add(
        "Outreach isolation",
        no_outreach,
        (
            "worker queues are discovery,research only"
            if no_outreach
            else "worker queues must be exactly discovery,research"
        ),
    )

    try:
        purge_run = run_retention_purge(dry_run=True)
    except Exception as exc:
        add("Retention purge", False, f"dry-run failed: {type(exc).__name__}")
    else:
        purge_ok = purge_run.status == "succeeded"
        add(
            "Retention purge",
            purge_ok,
            (
                "dry-run completed; no records were deleted"
                if purge_ok
                else f"dry-run status={purge_run.status}"
            ),
        )

    return {
        "ready": all(item["ok"] for item in checks),
        "checks": checks,
        "pilot_usage": {
            "request_attempts": attempts_used,
            "candidates_retained": candidates_used,
            "request_limit": request_cap,
            "candidate_limit": candidate_cap,
        },
        "source_policies_configured": SourceRetentionPolicy.objects.filter(
            approved=True
        ).count(),
    }


def _add_policy_check(add, label, source_key, categories) -> None:
    try:
        get_approved_policy(source_key, categories)
    except SourceRetentionError as exc:
        add(label, False, str(exc))
    else:
        add(label, True, "approved policy covers all required categories")


def _policy_is_approved(source_key, categories) -> bool:
    try:
        get_approved_policy(source_key, categories)
    except SourceRetentionError:
        return False
    return True
