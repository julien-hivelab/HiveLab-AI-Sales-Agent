from decimal import Decimal

from django.conf import settings

from apps.discovery.models import BravePilotBudget, SourceRetentionPolicy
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
    require_brave_storage_approval,
)
from apps.discovery.retention_purge import run_retention_purge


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
