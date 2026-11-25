from types import SimpleNamespace

import pytest

from apps.discovery import pilot_preflight
from apps.discovery.safe_http import SafeWebsiteHttpClient

pytestmark = pytest.mark.django_db


def test_s2p06_preflight_is_network_inactive_and_blocks_missing_approvals(
    monkeypatch,
    settings,
):
    monkeypatch.setattr(
        pilot_preflight,
        "run_retention_purge",
        lambda *, dry_run: SimpleNamespace(status="succeeded"),
    )
    monkeypatch.setattr(
        SafeWebsiteHttpClient,
        "get",
        lambda *args, **kwargs: pytest.fail("Preflight attempted HTTP"),
    )
    settings.WEB_SEARCH_ENABLED = False
    settings.WEBSITE_ENRICHMENT_ENABLED = True
    settings.WEBSITE_RECURSIVE_CRAWL_ENABLED = False
    settings.DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED = True
    settings.WEBSITE_ENRICHMENT_ALLOWED_DOMAINS = ()
    settings.WEBSITE_TERMS_APPROVAL_REFERENCES = {}
    settings.WEBSITE_AUTO_DOMAIN_ADMISSION_POLICY_REFERENCE = ""
    settings.DISCOVERY_WORKER_QUEUES = ("discovery", "research")

    report = pilot_preflight.s2p06_website_pilot_preflight()

    assert not report["ready"]
    assert report["domains"] == []
    checks = {check["name"]: check["ok"] for check in report["checks"]}
    assert checks["External terms references"] is False
    assert checks["BCE Open Data license acceptance"] is False
    assert checks["Direct original-page fetch enabled"] is True
    assert checks["Website enrichment enabled"] is True
    assert checks["Recursive website crawler disabled"] is True
