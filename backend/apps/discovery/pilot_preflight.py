from django.conf import settings

from apps.discovery.models import SourceRetentionPolicy
from apps.discovery.retention import (
    CANDIDATE_RETENTION_CATEGORIES,
    WEBSITE_RETENTION_CATEGORIES,
    SourceRetentionError,
    get_approved_policy,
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

    limits = {
        "Brave requests": (
            settings.DISCOVERY_PILOT_MAX_BRAVE_REQUESTS,
            36,
        ),
        "Candidates": (settings.DISCOVERY_PILOT_MAX_CANDIDATES, 30),
        "Enrichment pages": (
            settings.DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES,
            30,
        ),
    }
    for name, (value, maximum) in limits.items():
        okay = 1 <= value <= maximum
        add(
            f"{name} cap",
            okay,
            f"configured cap={value}; maximum allowed={maximum}",
        )

    _add_policy_check(
        add,
        "Brave retention",
        "brave",
        CANDIDATE_RETENTION_CATEGORIES,
    )
    _add_policy_check(
        add,
        "Website retention",
        "website",
        WEBSITE_RETENTION_CATEGORIES,
    )
    domains_configured = settings.WEBSITE_ENRICHMENT_ENABLED and bool(
        settings.WEBSITE_ENRICHMENT_ALLOWED_DOMAINS
    )
    add(
        "Website domain allowlist",
        domains_configured,
        (
            f"{len(settings.WEBSITE_ENRICHMENT_ALLOWED_DOMAINS)} authorized domain(s)"
            if domains_configured
            else "website enrichment is disabled or no domains are allow-listed"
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
