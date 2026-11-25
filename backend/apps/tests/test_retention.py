from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Event
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db import connections
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.models import (
    BraveRequestAttempt,
    DataSource,
    DiscoveryCandidate,
    DiscoveryPilotUsage,
    EstablishmentUnit,
    RetentionPurgeRun,
    SourceRecord,
    SourceRetentionPolicy,
)
from apps.discovery.pilot_preflight import brave_pilot_preflight
from apps.discovery.retention import (
    CANDIDATE_RETENTION_CATEGORIES,
    WEBSITE_CANDIDATE_RETENTION_CATEGORIES,
    WEBSITE_SOURCE_RECORD_CATEGORIES,
    SourceRetentionError,
    get_approved_policy,
    retention_expiry,
)
from apps.discovery.retention_purge import RetentionPurgeBlocked, run_retention_purge
from apps.signals.models import CompanySignal

pytestmark = pytest.mark.django_db(transaction=True)


def _approved_policy(source_key, periods):
    approver = get_user_model().objects.create_user(username=f"approved-{source_key}")
    return SourceRetentionPolicy.objects.create(
        source_key=source_key,
        approved=True,
        approval_reference="test-only",
        approved_at=timezone.now(),
        approved_by=approver,
        **periods,
    )


def _candidate(*, expires_at):
    call_command("seed_campaigns", verbosity=0)
    campaign = Campaign.objects.get(segment="odoo")
    run = AgentRun.objects.create(
        workflow_type="discovery_orchestration",
        status=AgentRun.Status.COMPLETED,
        input_data={},
        result_data={},
    )
    return DiscoveryCandidate.objects.create(
        agent_run=run,
        campaign=campaign,
        source_key="brave",
        source_url="https://example.test/story",
        source_domain="example.test",
        title="Example result",
        excerpt="Fictional test data",
        query="example query",
        discovered_at=timezone.now() - timedelta(days=2),
        retention_expires_at=expires_at,
        fingerprint="a" * 64,
    )


def _source_record(*, source_type, company, expires_at, external_id):
    source, _ = DataSource.objects.get_or_create(
        source_type=source_type,
        defaults={"name": source_type},
    )
    return SourceRecord.objects.create(
        source=source,
        company=company,
        external_id=external_id,
        url=f"https://{source_type}.example.test/{external_id}",
        title="Fictional test record",
        content_hash="b" * 64,
        retrieved_at=timezone.now() - timedelta(days=2),
        retention_expires_at=expires_at,
        metadata={},
    )


def _website_policy():
    _approved_policy(
        "website",
        {
            "source_records_retention_days": 1,
            "result_urls_retention_days": 1,
            "result_titles_retention_days": 1,
            "result_excerpts_retention_days": 1,
            "fingerprints_retention_days": 1,
            "page_content_retention_days": 1,
            "facts_retention_days": 1,
            "signals_retention_days": 1,
            "signal_evidence_retention_days": 1,
            "technical_metadata_retention_days": 1,
            "audit_metadata_retention_days": 1,
        },
    )


def test_missing_or_incomplete_policy_fails_closed():
    with pytest.raises(SourceRetentionError, match="No approved retention policy"):
        get_approved_policy("brave", CANDIDATE_RETENTION_CATEGORIES)


def test_s2p06_retention_windows_are_independent_and_purged_separately():
    policy = _approved_policy(
        "website",
        {
            "source_records_retention_days": 365,
            "page_content_retention_days": 1,
            "facts_retention_days": 365,
            "signals_retention_days": 183,
            "signal_evidence_retention_days": 365,
            "technical_metadata_retention_days": 30,
            "audit_metadata_retention_days": 30,
        },
    )
    now = timezone.now()
    assert retention_expiry(
        policy,
        WEBSITE_SOURCE_RECORD_CATEGORIES,
        start=now,
    ) == now + timedelta(days=365)
    assert retention_expiry(
        policy,
        WEBSITE_CANDIDATE_RETENTION_CATEGORIES,
        start=now,
    ) == now + timedelta(days=183)

    company = Company.objects.create(name="Synthetic Retention Co")
    source = DataSource.objects.create(
        name="Website retention test",
        source_type="website",
    )
    record = SourceRecord.objects.create(
        company=company,
        source=source,
        url="https://retention.example.test/news",
        title="Synthetic source",
        content_hash="d" * 64,
        retrieved_at=now - timedelta(days=31),
        retention_expires_at=now + timedelta(days=334),
        metadata={
            "page_type": "news",
            "crawl_authorization": "test",
            "redirect_count": 1,
            "facts": [{"fact_type": "store_opening", "excerpt": "Synthetic fact"}],
            "excerpt": "Synthetic proof",
        },
    )
    call_command("seed_campaigns", verbosity=0)
    campaign = Campaign.objects.get(segment="odoo")
    signal = CompanySignal.objects.create(
        company=company,
        campaign=campaign,
        source_record=record,
        signal_type="test",
        description="Synthetic hypothesis",
        evidence_excerpt="Synthetic proof",
        evidence_hash="e" * 64,
        rule_id="test-rule",
        confidence=0.5,
        verification_status=CompanySignal.VerificationStatus.UNVERIFIED,
        observed_at=now - timedelta(days=184),
        retention_expires_at=now - timedelta(seconds=1),
    )
    run = AgentRun.objects.create(
        workflow_type="discovery_orchestration",
        status=AgentRun.Status.COMPLETED,
        finished_at=now - timedelta(days=31),
        input_data={"technical": "synthetic"},
        result_data={"technical": "synthetic"},
        error_message="synthetic error",
    )

    preview = run_retention_purge(dry_run=True)
    assert preview.counts["signals"] == 1
    assert preview.counts["source_records"] == 0
    assert preview.counts["technical_metadata_records"] == 1
    assert preview.counts["technical_logs"] == 1

    completed = run_retention_purge(dry_run=False)
    assert completed.status == RetentionPurgeRun.Status.SUCCEEDED
    assert not CompanySignal.objects.filter(pk=signal.pk).exists()
    record.refresh_from_db()
    assert "facts" in record.metadata
    assert "excerpt" in record.metadata
    assert "page_type" not in record.metadata
    assert "redirect_count" not in record.metadata
    assert record.metadata["crawl_authorization"] == "test"
    run.refresh_from_db()
    assert run.input_data == {}
    assert run.result_data == {}
    assert run.error_message == ""


def test_s2p06_policy_command_records_approved_periods_with_staff_audit():
    approver = get_user_model().objects.create_user(
        username="s2p06-staff-approver",
        is_staff=True,
    )

    call_command(
        "apply_s2p06_retention_policy",
        approver_username=approver.username,
    )

    website = SourceRetentionPolicy.objects.get(source_key="website")
    bce = SourceRetentionPolicy.objects.get(source_key="bce-csv")
    assert website.approved is True
    assert website.approval_reference == "HIVELAB-WEB-ACCESS-POLICY-001"
    assert website.approved_by == approver
    assert website.source_records_retention_days == 365
    assert website.page_content_retention_days == 1
    assert website.facts_retention_days == 365
    assert website.signals_retention_days == 183
    assert website.signal_evidence_retention_days == 365
    assert website.technical_metadata_retention_days == 30
    assert bce.company_data_retention_days == 730
    assert bce.source_records_retention_days == 730
    assert bce.technical_metadata_retention_days == 30

    _approved_policy(
        "brave",
        {
            "search_results_retention_days": 2,
            "technical_metadata_retention_days": 2,
        },
    )
    with pytest.raises(SourceRetentionError, match="audit_metadata"):
        get_approved_policy("brave", CANDIDATE_RETENTION_CATEGORIES)


def test_expired_data_dry_run_effective_purge_and_repeat_preserve_other_sources():
    _website_policy()
    company = Company.objects.create(name="Fictional Test Co")
    expired = _source_record(
        source_type="website",
        company=company,
        expires_at=timezone.now() - timedelta(seconds=1),
        external_id="expired",
    )
    retained = _source_record(
        source_type="simulated_website",
        company=company,
        expires_at=None,
        external_id="retained",
    )
    unrelated = _source_record(
        source_type="unrelated_provider",
        company=company,
        expires_at=timezone.now() - timedelta(seconds=1),
        external_id="unrelated",
    )
    call_command("seed_campaigns", verbosity=0)
    campaign = Campaign.objects.get(segment="odoo")
    signal = CompanySignal.objects.create(
        company=company,
        campaign=campaign,
        source_record=expired,
        signal_type="test",
        description="Fictional test signal",
        evidence_excerpt="Fictional excerpt",
        evidence_hash="c" * 64,
        rule_id="test-rule",
        confidence=0.5,
        verification_status=CompanySignal.VerificationStatus.UNVERIFIED,
        observed_at=timezone.now() - timedelta(days=2),
    )

    preview = run_retention_purge(dry_run=True)
    assert preview.counts["source_records"] == 1
    assert preview.counts["signals"] == 1
    assert SourceRecord.objects.filter(pk=expired.pk).exists()
    assert CompanySignal.objects.filter(pk=signal.pk).exists()

    completed = run_retention_purge(dry_run=False)
    assert completed.status == RetentionPurgeRun.Status.SUCCEEDED
    assert completed.counts["source_records"] == 1
    assert completed.counts["signals"] == 1
    assert not SourceRecord.objects.filter(pk=expired.pk).exists()
    assert not CompanySignal.objects.filter(pk=signal.pk).exists()
    assert SourceRecord.objects.filter(pk=retained.pk).exists()
    assert SourceRecord.objects.filter(pk=unrelated.pk).exists()

    repeated = run_retention_purge(dry_run=False)
    assert repeated.status == RetentionPurgeRun.Status.SUCCEEDED
    assert repeated.counts["source_records"] == 0
    assert SourceRecord.objects.filter(pk=retained.pk).exists()
    assert SourceRecord.objects.filter(pk=unrelated.pk).exists()


def test_bce_purge_restores_prior_values_without_deleting_other_source():
    _approved_policy(
        "bce-csv",
        {
            "source_records_retention_days": 1,
            "fingerprints_retention_days": 1,
            "company_data_retention_days": 1,
            "technical_metadata_retention_days": 1,
            "audit_metadata_retention_days": 1,
        },
    )
    company = Company.objects.create(
        name="Original Name",
        enterprise_number="0123456749",
        address="Original address",
        postal_code="1000",
        region="brussels",
        is_active=True,
        nace_codes=["A"],
    )
    unit = EstablishmentUnit.objects.create(
        establishment_number="0123456789",
        company=company,
        address="Original unit address",
        postal_code="1000",
        region="brussels",
        is_active=True,
        nace_codes=["A"],
    )
    before_company = {
        "name": "Original Name",
        "enterprise_number": "0123456749",
        "address": "Original address",
        "postal_code": "1000",
        "region": "brussels",
        "is_active": True,
        "nace_codes": ["A"],
    }
    after_company = {
        **before_company,
        "name": "Updated Name",
        "address": "Updated address",
    }
    before_unit = {
        "company_id": str(company.pk),
        "address": "Original unit address",
        "postal_code": "1000",
        "region": "brussels",
        "is_active": True,
        "nace_codes": ["A"],
    }
    after_unit = {**before_unit, "address": "Updated unit address"}
    company.name = after_company["name"]
    company.address = after_company["address"]
    company.save(update_fields=["name", "address"])
    unit.address = after_unit["address"]
    unit.save(update_fields=["address"])

    bce_record = _source_record(
        source_type="bce_csv",
        company=company,
        expires_at=timezone.now() - timedelta(seconds=1),
        external_id="bce",
    )
    bce_record.metadata = {
        "retention_provenance": {
            "company_created": False,
            "company_before": before_company,
            "company_after": after_company,
            "units": [
                {
                    "establishment_number": unit.establishment_number,
                    "created": False,
                    "before": before_unit,
                    "after": after_unit,
                }
            ],
        }
    }
    bce_record.save(update_fields=["metadata"])
    website_record = _source_record(
        source_type="simulated_website",
        company=company,
        expires_at=None,
        external_id="other-source",
    )

    run_retention_purge(dry_run=False)

    company.refresh_from_db()
    unit.refresh_from_db()
    assert company.name == before_company["name"]
    assert company.address == before_company["address"]
    assert unit.address == before_unit["address"]
    assert unit.company_id == company.pk
    assert not SourceRecord.objects.filter(pk=bce_record.pk).exists()
    assert SourceRecord.objects.filter(pk=website_record.pk).exists()


def test_bce_purge_preserves_company_with_accepted_candidate():
    _approved_policy(
        "bce-csv",
        {
            "source_records_retention_days": 1,
            "fingerprints_retention_days": 1,
            "company_data_retention_days": 1,
            "technical_metadata_retention_days": 1,
            "audit_metadata_retention_days": 1,
        },
    )
    call_command("seed_campaigns", verbosity=0)
    campaign = Campaign.objects.get(segment="odoo")
    company = Company.objects.create(
        name="BCE-created company",
        enterprise_number="0123456749",
    )
    candidate = DiscoveryCandidate.objects.create(
        campaign=campaign,
        source_key="brave",
        source_url="https://example.test/company",
        title="Company result",
        query="company query",
        discovered_at=timezone.now(),
        review_status=DiscoveryCandidate.ReviewStatus.ACCEPTED,
        matched_company=company,
        fingerprint="d" * 64,
    )
    record = _source_record(
        source_type="bce_csv",
        company=company,
        expires_at=timezone.now() - timedelta(seconds=1),
        external_id="bce-created",
    )
    record.metadata = {
        "retention_provenance": {
            "company_created": True,
            "company_before": None,
            "company_after": {
                "name": company.name,
                "enterprise_number": company.enterprise_number,
                "address": company.address,
                "postal_code": company.postal_code,
                "region": company.region,
                "is_active": company.is_active,
                "nace_codes": company.nace_codes,
            },
            "units": [],
        }
    }
    record.save(update_fields=["metadata"])

    with pytest.raises(RetentionPurgeBlocked, match="has unrelated data"):
        run_retention_purge(dry_run=False)

    assert Company.objects.filter(pk=company.pk).exists()
    assert SourceRecord.objects.filter(pk=record.pk).exists()
    assert DiscoveryCandidate.objects.filter(pk=candidate.pk).exists()


def test_bce_created_company_purge_restores_unit_previously_owned_elsewhere():
    _approved_policy(
        "bce-csv",
        {
            "source_records_retention_days": 1,
            "fingerprints_retention_days": 1,
            "company_data_retention_days": 1,
            "technical_metadata_retention_days": 1,
            "audit_metadata_retention_days": 1,
        },
    )
    previous_company = Company.objects.create(name="Previous owner")
    target_company = Company.objects.create(
        name="BCE-created company",
        enterprise_number="0123456749",
    )
    unit = EstablishmentUnit.objects.create(
        establishment_number="0123456789",
        company=previous_company,
        address="Previous address",
    )
    before_unit = {
        "company_id": str(previous_company.pk),
        "address": "Previous address",
        "postal_code": "",
        "region": "",
        "is_active": None,
        "nace_codes": [],
    }
    after_unit = {
        **before_unit,
        "company_id": str(target_company.pk),
        "address": "BCE address",
    }
    unit.company = target_company
    unit.address = after_unit["address"]
    unit.save(update_fields=["company", "address"])
    record = _source_record(
        source_type="bce_csv",
        company=target_company,
        expires_at=timezone.now() - timedelta(seconds=1),
        external_id="bce-moved-unit",
    )
    record.metadata = {
        "retention_provenance": {
            "company_created": True,
            "company_before": None,
            "company_after": {
                "name": target_company.name,
                "enterprise_number": target_company.enterprise_number,
                "address": target_company.address,
                "postal_code": target_company.postal_code,
                "region": target_company.region,
                "is_active": target_company.is_active,
                "nace_codes": target_company.nace_codes,
            },
            "units": [
                {
                    "establishment_number": unit.establishment_number,
                    "created": False,
                    "before": before_unit,
                    "after": after_unit,
                }
            ],
        }
    }
    record.save(update_fields=["metadata"])

    run_retention_purge(dry_run=False)

    unit.refresh_from_db()
    assert unit.company_id == previous_company.pk
    assert unit.address == "Previous address"
    assert not Company.objects.filter(pk=target_company.pk).exists()


def test_partial_failure_is_recorded_and_safe_to_retry(monkeypatch):
    _candidate(expires_at=timezone.now() - timedelta(seconds=1))
    from apps.discovery import retention_purge

    original = retention_purge._purge_expired_source_records

    def fail_after_candidate_batch(*args, **kwargs):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(
        "apps.discovery.retention_purge._purge_expired_source_records",
        fail_after_candidate_batch,
    )
    with pytest.raises(RuntimeError, match="simulated failure"):
        run_retention_purge(dry_run=False)
    failed = RetentionPurgeRun.objects.get(status=RetentionPurgeRun.Status.FAILED)
    assert failed.counts["candidates"] == 1
    assert not DiscoveryCandidate.objects.exists()

    monkeypatch.setattr(
        "apps.discovery.retention_purge._purge_expired_source_records",
        original,
    )
    retry = run_retention_purge(dry_run=False)
    assert retry.status == RetentionPurgeRun.Status.SUCCEEDED
    assert retry.counts["candidates"] == 0


def test_next_run_marks_abandoned_purge_as_failed():
    abandoned = RetentionPurgeRun.objects.create(
        status=RetentionPurgeRun.Status.RUNNING,
        dry_run=False,
        counts={},
    )

    completed = run_retention_purge(dry_run=True)

    abandoned.refresh_from_db()
    assert abandoned.status == RetentionPurgeRun.Status.FAILED
    assert abandoned.finished_at is not None
    assert "ended before recording completion" in abandoned.failure_message
    assert completed.status == RetentionPurgeRun.Status.SUCCEEDED


def test_expired_brave_audit_is_purged_for_terminal_runs_only():
    approver = get_user_model().objects.create_user(username="brave-audit-approver")
    SourceRetentionPolicy.objects.create(
        source_key="brave",
        approved=True,
        approval_reference="test-only",
        approved_at=timezone.now(),
        approved_by=approver,
        audit_metadata_retention_days=1,
    )
    old_timestamp = timezone.now() - timedelta(days=2)
    usages = {}
    for status in (
        AgentRun.Status.COMPLETED,
        AgentRun.Status.FAILED,
        AgentRun.Status.RUNNING,
    ):
        run = AgentRun.objects.create(
            workflow_type="discovery_orchestration",
            status=status,
            input_data={},
            result_data={},
        )
        usage = DiscoveryPilotUsage.objects.create(agent_run=run)
        DiscoveryPilotUsage.objects.filter(pk=usage.pk).update(updated_at=old_timestamp)
        BraveRequestAttempt.objects.create(
            usage=usage,
            campaign_segment="odoo",
            query_fingerprint="e" * 64,
            status=BraveRequestAttempt.Status.COMPLETED,
        )
        usages[status] = usage

    preview = run_retention_purge(dry_run=True)
    assert preview.counts["pilot_usage_rows"] == 2
    assert preview.counts["brave_request_attempts"] == 2

    run_retention_purge(dry_run=False)
    for status, usage in usages.items():
        assert DiscoveryPilotUsage.objects.filter(pk=usage.pk).exists() is (
            status == AgentRun.Status.RUNNING
        )


def test_concurrent_purge_is_skipped_when_another_run_holds_lock(monkeypatch):
    entered = Event()
    release = Event()
    from apps.discovery import retention_purge

    original = retention_purge._purge_expired_candidates

    def hold_first_purge(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(
        "apps.discovery.retention_purge._purge_expired_candidates",
        hold_first_purge,
    )

    def run_in_thread():
        connections.close_all()
        try:
            return run_retention_purge(dry_run=False)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(run_in_thread)
        assert entered.wait(timeout=10)
        second = run_retention_purge(dry_run=False)
        release.set()
        assert first.result(timeout=10).status == RetentionPurgeRun.Status.SUCCEEDED
    assert second.status == RetentionPurgeRun.Status.SKIPPED


def test_preflight_reports_blockers_then_passes_without_provider_calls(
    monkeypatch,
):
    blocked = brave_pilot_preflight()
    assert not blocked["ready"]
    assert any(not item["ok"] for item in blocked["checks"])

    _approved_policy(
        "brave",
        {
            "search_results_retention_days": 2,
            "result_urls_retention_days": 2,
            "result_titles_retention_days": 2,
            "result_excerpts_retention_days": 2,
            "fingerprints_retention_days": 2,
            "technical_metadata_retention_days": 2,
            "audit_metadata_retention_days": 2,
        },
    )
    _website_policy()
    monkeypatch.setattr(
        "apps.discovery.web_search.WebSearchService.search",
        lambda *args, **kwargs: pytest.fail("Preflight attempted web search"),
    )
    from django.test import override_settings

    with override_settings(
        WEB_SEARCH_ENABLED=True,
        WEB_SEARCH_PROVIDER="brave",
        BRAVE_SEARCH_API_KEY="fake-test-key",
        WEB_SEARCH_MAX_QUERIES=6,
        WEB_SEARCH_MAX_REQUESTS=6,
        WEB_SEARCH_MAX_RESULTS=120,
        WEB_SEARCH_PAGE_SIZE=20,
        WEB_SEARCH_PAGINATION_ENABLED=False,
        DISCOVERY_PILOT_MAX_BRAVE_REQUESTS=6,
        DISCOVERY_PILOT_MAX_CANDIDATES=15,
        DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES=30,
        BRAVE_SEARCH_RESULT_STORAGE_APPROVED=True,
        BRAVE_SEARCH_RESULT_STORAGE_APPROVAL_REFERENCE="test-only contract fixture",
        BRAVE_SEARCH_PRICE_CONFIRMED=True,
        BRAVE_SEARCH_PRICE_REFERENCE="test-only tariff fixture",
        BRAVE_SEARCH_PRICE_PER_1000_USD=Decimal("5"),
        BRAVE_PILOT_MAX_BUDGET_USD=Decimal("0.03"),
        WEBSITE_ENRICHMENT_ENABLED=False,
        DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED=True,
        WEBSITE_ENRICHMENT_ALLOWED_DOMAINS=("retailer.example.test",),
        WEBSITE_TERMS_APPROVAL_REFERENCES={
            "retailer.example.test": "test-only terms reference"
        },
        DISCOVERY_WORKER_QUEUES=("discovery", "research"),
    ):
        ready = brave_pilot_preflight()

    assert ready["ready"]


def test_real_brave_command_requires_confirmation_and_a_passing_preflight():
    with patch(
        "apps.discovery.management.commands.run_brave_pilot.create_web_search_provider",
        side_effect=AssertionError("Brave provider must not be constructed."),
    ):
        with pytest.raises(CommandError, match="No requests were made"):
            call_command("run_brave_pilot")
        with pytest.raises(CommandError, match="preflight is blocked"):
            call_command("run_brave_pilot", confirm_real=True)

    assert not AgentRun.objects.filter(workflow_type="brave_search_pilot").exists()
